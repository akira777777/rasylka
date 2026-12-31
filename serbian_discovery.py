"""
🔍 Поиск сербских (Белград / Нови-Сад) локализованных групп и каналов.

Использует Telethon для поиска по ключевым словам на сербском языке,
фильтрует супергруппы и каналы, сохраняет найденные чаты как кандидатов в data/candidates.json.
"""

import asyncio
import json
import logging
import os
import random
from pathlib import Path
from typing import Optional

from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError
from telethon.tl.types import Chat, Channel

from config_loader import load_config, resolve_session_path
from account_manager import account_pool

logger = logging.getLogger("serbian_discovery")
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Ключевые слова для поиска белградских и новисадских групп (кириллица + латиница)
SERBIAN_KEYWORDS = [
    # Белград
    "Београд", "Beograd", "Белград", "Belgrade",
    "Београдска група", "Београд купипродај", "Београд огласи",
    # Нови-Сад
    "Нови Сад", "Novi Sad", "Нови Сад", "Novisad",
    "Новисадска група", "Нови Сад купипродај",
    # Общее Сербия
    "Србија", "Srbija", "Сербия", "Serbia",
    "Србија огласи", "Србија група",
]

# Города для гео-фильтра (ищем в описании/имени)
CITY_KEYWORDS = ["Београд", "Beograd", "Нови Сад", "Novi Sad", "Новисад"]


class SerbianDiscovery:
    def __init__(self, session_name: Optional[str] = None):
        self.session_name = resolve_session_path(session_name)
        self.client: Optional[TelegramClient] = None
        self.api_id = int(os.getenv("TELETHON_API_ID", "0") or "0")
        self.api_hash = os.getenv("TELETHON_API_HASH", "") or ""

    async def connect(self):
        if not self.api_id or not self.api_hash:
            raise RuntimeError("TELETHON_API_ID / TELETHON_API_HASH не заданы в окружении")
        self.client = TelegramClient(self.session_name, self.api_id, self.api_hash)
        await self.client.connect()
        if not await self.client.is_user_authorized():
            await self.client.start()
        logger.info("Telethon клиент подключён для поиска сербских чатов")

    async def disconnect(self):
        if self.client:
            await self.client.disconnect()

    async def search_chats(self, keyword: str, limit: int = 20) -> list[dict]:
        """Поиск диалогов/чатов по ключевому слову."""
        results = []
        try:
            async for dialog in self.client.iter_dialogs(limit=limit * 3):
                entity = dialog.entity
                name = getattr(entity, "title", "") or getattr(entity, "username", "") or ""
                # Проверяем ключевые слова в имени
                if keyword.lower() in name.lower():
                    # Берём только супергруппы и каналы (закрытые/открытые)
                    if isinstance(entity, (Chat, Channel)):
                        results.append({
                            "chat_id": dialog.id,
                            "title": name,
                            "username": getattr(entity, "username", None),
                            "is_channel": isinstance(entity, Channel),
                            "members": getattr(entity, "participants_count", 0),
                        })
                        if len(results) >= limit:
                            break
        except FloodWaitError as e:
            wait = getattr(e, "seconds", 60)
            logger.warning("FloodWait при поиске '%s': ждём %d сек", keyword, wait)
            await asyncio.sleep(min(wait, 120))
        except RPCError as e:
            logger.warning("RPC ошибка при поиске '%s': %s", keyword, e)
        except Exception as e:
            logger.error("Ошибка при поиске '%s': %s", keyword, e)
        return results

    async def discover_all(self, limit_per_keyword: int = 10) -> list[dict]:
        """Поиск по ключевым словам с учётом конфига discovery и исключений.

        Конфиг (секция "discovery" в config.json):
        • keywords — список ключевых слов (переопределяет SERBIAN_KEYWORDS);
        • exclusions — подстроки, исключающие площадки (название/юзернейм);
        • topic/geography/language — записываются в основание релевантности.
        """
        try:
            dcfg = load_config().get("discovery", {}) or {}
        except Exception:
            dcfg = {}
        keywords = dcfg.get("keywords") or SERBIAN_KEYWORDS
        exclusions = [str(x).lower() for x in (dcfg.get("exclusions") or [])]
        basis_parts = []
        if dcfg.get("topic"):
            basis_parts.append(f"тема: {dcfg['topic']}")
        if dcfg.get("geography"):
            basis_parts.append(f"гео: {dcfg['geography']}")
        if dcfg.get("language"):
            basis_parts.append(f"язык: {dcfg['language']}")

        found: dict[int, dict] = {}
        for keyword in keywords:
            results = await self.search_chats(keyword, limit=limit_per_keyword)
            for r in results:
                hay = f"{r.get('title','')} {r.get('username','')}".lower()
                if any(ex and ex in hay for ex in exclusions):
                    continue  # исключение оператора
                found[r["chat_id"]] = r
            # Пауза между запросами, чтобы не триггерить FloodWait
            await asyncio.sleep(random.uniform(2, 5))
        results_list = list(found.values())
        for r in results_list:
            r["relevance_basis"] = "; ".join(basis_parts) if basis_parts else "поиск по ключевым словам"
        return results_list

    async def save_as_candidates(self, chats: list[dict], source: str = "serbian-discovery",
                                 relevance_basis: str = "") -> int:
        """Сохраняет найденные чаты как КАНДИДАТОВ в data/candidates.json.

        Поиск НЕ добавляет чаты в config.json/chat_ids и НЕ ставит их в очередь:
        вступление, сбор участников и публикация требуют явного решения оператора
        (разрешение администратора + утверждение кампании).
        """
        from store import PipelineStore

        store = PipelineStore()
        basis = relevance_basis or f"поиск по ключевым словам: {', '.join(SERBIAN_KEYWORDS[:6])}..."
        added = store.add_candidates(chats, source=source, relevance_basis=basis)
        if added:
            logger.info("✅ Сохранено %d новых кандидатов (решение об отправке — за оператором)", len(added))
        else:
            logger.info("Все найденные чаты уже есть среди кандидатов")
        return len(added)

    async def save_to_config(self, chats: list[dict], config_path: str = "config.json") -> int:
        """УСТАРЕЛО: сохранение найденных чатов прямо в config.json запрещено.

        Теперь поиск только создаёт карточки-кандидаты. Метод оставлен для
        совместимости старых вызовов и делегирует save_as_candidates.
        """
        logger.warning("save_to_config устарел — найденные чаты сохраняются как кандидаты")
        return await self.save_as_candidates(chats)

    async def join_all_accounts_to_chats(
        self,
        chats: list[dict],
        allowed_sessions: Optional[set[str]] = None,
    ) -> dict[str, bool]:
        """Заставляет активные (и допущенные по allowed_sessions) аккаунты из пула вступить в найденные чаты."""
        from account_manager import account_pool

        identifiers = []
        for chat in chats:
            cid = chat["chat_id"]
            username = chat.get("username")
            if username:
                identifiers.append(username)
            else:
                identifiers.append(cid)

        if not identifiers:
            logger.warning("Нет чатов для вступления")
            return {}

        logger.info("Присоединяем аккаунты к %d чатам...", len(identifiers))
        results = await account_pool.join_all_chats(identifiers, allowed_sessions=allowed_sessions)
        return results


async def main():
    discovery = SerbianDiscovery()
    try:
        await discovery.connect()
        chats = await discovery.discover_all(limit_per_keyword=8)
        logger.info("Найдено уникальных чатов: %d", len(chats))
        for c in chats[:20]:
            logger.info("  • %s (ID: %s, участники: %s)", c["title"], c["chat_id"], c["members"])
        await discovery.save_to_config(chats)
    finally:
        await discovery.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
