import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

from telethon import TelegramClient

from config_loader import load_config


class TelegramAccount:
    """Один клиентский аккаунт Telegram с сессией и отслеживанием состояния."""

    def __init__(self, session_name: str, session_file: str, name: str = "", daily_limit: int = 30):
        self.session_name = session_name
        self.session_file = session_file
        self.name = name or f"Acc {session_name}"
        self.daily_limit = daily_limit
        self.is_active = True
        self.failure_count = 0
        self.last_error_at: Optional[float] = None
        self.daily_sent = 0
        self.daily_reset_at = time.time()
        self.banned_in_chats: set = set()
        self.client: Optional[TelegramClient] = None
        self._connected = False

    def reset_daily_if_needed(self):
        now = time.time()
        if now - self.daily_reset_at > 86400:
            self.daily_sent = 0
            self.daily_reset_at = now

    def can_send(self) -> bool:
        self.reset_daily_if_needed()
        if not self.is_active:
            return False
        if self.daily_sent >= self.daily_limit:
            return False
        return True

    def mark_success(self):
        self.failure_count = 0
        self.daily_sent += 1

    def mark_failed(self, error_code: Optional[int] = None):
        self.failure_count += 1
        self.last_error_at = time.time()
        if self.failure_count >= 5:
            self.is_active = False
            logging.warning("Аккаунт %s деактивирован после %d подряд ошибок", self.name, self.failure_count)

    def ban_in_chat(self, chat_id: int):
        self.banned_in_chats.add(chat_id)

    def is_banned_in_chat(self, chat_id: int) -> bool:
        return chat_id in self.banned_in_chats

    async def connect(self):
        if self._connected and self.client:
            return
        api_id = int(os.getenv("TELETHON_API_ID", "0") or "0")
        api_hash = os.getenv("TELETHON_API_HASH", "") or ""
        self.client = TelegramClient(self.session_name, api_id, api_hash)
        await self.client.connect()
        self._connected = True

    async def disconnect(self):
        if self.client and self._connected:
            await self.client.disconnect()
            self._connected = False

    def __repr__(self):
        return f"TelegramAccount(name={self.name}, active={self.is_active}, sent={self.daily_sent}/{self.daily_limit})"


class AccountPool:
    """Пул клиентских аккаунтов Telethon с балансировкой нагрузки и ротацией."""

    def __init__(self, sessions_dir=".", state_file="account_state.json"):
        self.sessions_dir = sessions_dir
        self.state_file = state_file
        self.accounts: list[TelegramAccount] = []
        self.logger = logging.getLogger(__name__)
        self._load_state()

    def add_account(self, session_name: str, session_file: str, name: str = "", daily_limit: int = 30):
        for acc in self.accounts:
            if acc.session_name == session_name:
                return
        acc = TelegramAccount(
            session_name=session_name,
            session_file=session_file,
            name=name,
            daily_limit=daily_limit,
        )
        self.accounts.append(acc)
        self.logger.info("Добавлен аккаунт %s (сессия: %s)", name or session_name, session_file)

    def get_available_account(self, exclude_chat_id: Optional[int] = None) -> Optional[TelegramAccount]:
        candidates = [
            a for a in self.accounts
            if a.can_send() and (exclude_chat_id is None or not a.is_banned_in_chat(exclude_chat_id))
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda a: (a.failure_count, a.daily_sent))
        return candidates[0]

    def mark_success(self, session_name: str):
        for acc in self.accounts:
            if acc.session_name == session_name:
                acc.mark_success()
                self._persist_state()
                break

    def mark_failed(self, session_name: str, error_code: Optional[int] = None, chat_id: Optional[int] = None):
        for acc in self.accounts:
            if acc.session_name == session_name:
                acc.mark_failed(error_code)
                if chat_id is not None and error_code in (403,):
                    acc.ban_in_chat(chat_id)
                self._persist_state()
                break

    def ban_in_chat(self, session_name: str, chat_id: int):
        for acc in self.accounts:
            if acc.session_name == session_name:
                acc.ban_in_chat(chat_id)
                self._persist_state()
                break

    def reset_account(self, session_name: str):
        for acc in self.accounts:
            if acc.session_name == session_name:
                acc.is_active = True
                acc.failure_count = 0
                acc.banned_in_chats.clear()
                self._persist_state()
                break

    def get_stats(self) -> list[dict]:
        return [
            {
                "name": acc.name,
                "session": acc.session_name,
                "is_active": acc.is_active,
                "failure_count": acc.failure_count,
                "daily_sent": acc.daily_sent,
                "daily_limit": acc.daily_limit,
                "banned_chats_count": len(acc.banned_in_chats),
            }
            for acc in self.accounts
        ]

    def discover_sessions(self, pattern="*.session"):
        # Читаем дневной лимит из антибан-конфига
        try:
            config = load_config()
            daily_limit = int(config.get("anti_ban", {}).get("daily_limit_per_account", 30))
        except Exception:
            daily_limit = 30

        session_files = list(Path(self.sessions_dir).glob(pattern))
        for sf in session_files:
            session_name = sf.stem
            self.add_account(
                session_name=session_name,
                session_file=str(sf),
                name=session_name,
                daily_limit=daily_limit,
            )
        self.logger.info("Найдено сессий: %d (дневной лимит/аккаунт: %d)", len(session_files), daily_limit)

    def _load_state(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data:
                acc = TelegramAccount(
                    session_name=item.get("session_name", ""),
                    session_file=item.get("session_file", ""),
                    name=item.get("name", ""),
                    daily_limit=item.get("daily_limit", 30),
                )
                acc.is_active = item.get("is_active", True)
                acc.failure_count = item.get("failure_count", 0)
                acc.daily_sent = item.get("daily_sent", 0)
                acc.daily_reset_at = item.get("daily_reset_at", time.time())
                acc.banned_in_chats = set(item.get("banned_in_chats", []))
                self.accounts.append(acc)
            self.logger.info("Загружено аккаунтов из состояния: %d", len(self.accounts))
        except FileNotFoundError:
            pass
        except Exception as e:
            self.logger.warning("Не удалось загрузить состояние аккаунтов: %s", e)

    def _persist_state(self):
        try:
            data = []
            for acc in self.accounts:
                data.append({
                    "session_name": acc.session_name,
                    "session_file": acc.session_file,
                    "name": acc.name,
                    "daily_limit": acc.daily_limit,
                    "is_active": acc.is_active,
                    "failure_count": acc.failure_count,
                    "daily_sent": acc.daily_sent,
                    "daily_reset_at": acc.daily_reset_at,
                    "banned_in_chats": list(acc.banned_in_chats),
                })
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.logger.error("Не удалось сохранить состояние аккаунтов: %s", e)


account_pool = AccountPool()
