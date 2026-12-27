"""
🔍 Поиск сербских (Белград / Нови-Сад) локализованных групп и каналов.

Использует Telethon для поиска по ключевым словам на сербском языке,
фильтрует супергруппы и каналы, добавляет найденные chat_id в config.json.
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

from config_loader import load_config, save_config
from account_manager import account_pool

logger = logging.getLogger("serbian_discovery")
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Ключевые слова для поиска белградских и 노висадских групп (кириллица + латиница)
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
    def __init__(self, session_name: str = "tg_session"):
        self.session_name = session_name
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
        """Поиск по всем сербским ключевым словам."""
        found: dict[int, dict] = {}
        for keyword in SERBIAN_KEYWORDS:
            results = await self.search_chats(keyword, limit=limit_per_keyword)
            for r in results:
                found[r["chat_id"]] = r
            # Пауза между запросами, чтобы не триггерить FloodWait
            await asyncio.sleep(random.uniform(2, 5))
        return list(found.values())

    async def save_to_config(self, chats: list[dict], config_path: str = "config.json") -> int:
        """Добавляет найденные чаты в config.json (без дублей)."""
        config = load_config(config_path)
        existing = set(str(x) for x in config.get("chat_ids", []))
        added = 0

        for chat in chats:
            cid = chat["chat_id"]
            if str(cid) not in existing:
                config.setdefault("chat_ids", []).append(cid)
                existing.add(str(cid))
                added += 1
                logger.info("Добавлен чат: %s (ID %s)", chat["title"], cid)

        if added > 0:
            save_config(config, config_path)
            logger.info("✅ Добавлено %d новых сербских чатов в config.json", added)
        else:
            logger.info("Все найденные чаты уже есть в config.json")
        return added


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
