import asyncio
import inspect
import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

from urllib.parse import urlparse
import hashlib
import time

from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError, UnauthorizedError, UserAlreadyParticipantError
from telethon.tl.functions.channels import JoinChannelRequest

from config_loader import load_config, save_config

logger = logging.getLogger(__name__)


def _get_telethon_api_id() -> int:
    raw = (os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0").strip()
    try:
        return int(raw)
    except ValueError:
        logger.error("Некорректное значение TELETHON_API_ID/API_ID: ожидается целое число")
        return 0


def _get_telethon_api_hash() -> str:
    return (os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or "").strip()


DEVICE_PROFILES = [
    {"device_model": "Samsung Galaxy S23", "system_version": "Android 14", "app_version": "10.14.5", "lang_code": "en", "system_lang_code": "en-US"},
    {"device_model": "iPhone 15 Pro", "system_version": "iOS 17.5", "app_version": "10.14.2", "lang_code": "en", "system_lang_code": "en-US"},
    {"device_model": "Google Pixel 8", "system_version": "Android 14", "app_version": "10.13.0", "lang_code": "en", "system_lang_code": "en-GB"},
    {"device_model": "Xiaomi 14", "system_version": "Android 14", "app_version": "10.14.1", "lang_code": "ru", "system_lang_code": "ru-RU"},
    {"device_model": "iPhone 14", "system_version": "iOS 17.4", "app_version": "10.12.0", "lang_code": "en", "system_lang_code": "en-US"},
    {"device_model": "MacBook Pro M2", "system_version": "macOS 14.5", "app_version": "10.14.0", "lang_code": "en", "system_lang_code": "en-US"},
    {"device_model": "OnePlus 12", "system_version": "Android 14", "app_version": "10.14.5", "lang_code": "en", "system_lang_code": "en-US"},
    {"device_model": "Desktop Windows", "system_version": "Windows 11", "app_version": "5.2.3 x64", "lang_code": "ru", "system_lang_code": "ru-RU"},
]


def get_device_profile(session_name: str, record=None) -> dict:
    """Возвращает профиль устройства из AccountRecord или детерминированно по имени сессии."""
    idx = int(hashlib.sha256(session_name.encode("utf-8")).hexdigest(), 16) % len(DEVICE_PROFILES)
    base = dict(DEVICE_PROFILES[idx])
    if record is not None:
        if getattr(record, "device_model", ""):
            base["device_model"] = record.device_model
        if getattr(record, "system_version", ""):
            base["system_version"] = record.system_version
        if getattr(record, "app_version", ""):
            base["app_version"] = record.app_version
        if getattr(record, "lang_code", ""):
            base["lang_code"] = record.lang_code
        if getattr(record, "system_lang_code", ""):
            base["system_lang_code"] = record.system_lang_code
    return base


def parse_proxy(proxy_str: Optional[str]) -> Optional[dict]:
    """Парсит строку прокси (socks5://user:pass@host:port) в dict для Telethon."""
    if not proxy_str or not str(proxy_str).strip():
        return None
    u = urlparse(str(proxy_str).strip())
    if not u.hostname or not u.port:
        return None
    scheme = (u.scheme or "socks5").lower()
    proxy_type = "http" if scheme.startswith("http") else "socks5"
    res = {
        "proxy_type": proxy_type,
        "addr": u.hostname,
        "port": int(u.port),
        "rdns": True,
    }
    if u.username:
        res["username"] = u.username
    if u.password:
        res["password"] = u.password
    return res


async def check_spambot(client, store, session_name: str) -> str:
    """Проверяет статус аккаунта через @SpamBot и обновляет AccountRecord."""
    status = "unchecked"
    note = ""
    try:
        await client.send_message("SpamBot", "/start")
        await asyncio.sleep(1.5)
        messages = await client.get_messages("SpamBot", limit=1)
        text = (getattr(messages[0], "message", "") or getattr(messages[0], "text", "") or "") if messages else ""
        low = text.lower()
        if any(k in low for k in ("no limits", "good news", "свободен", "ограничений нет", "нет ограничений")):
            status = "clean"
            note = "SpamBot: clean"
        elif text:
            status = "restricted"
            note = f"SpamBot: {text[:160]}"
    except Exception as e:
        note = f"SpamBot check error: {e}"
        logger.warning("Ошибка проверки @SpamBot для %s: %s", session_name, e)
        return status

    acc = store.get_account(session_name)
    if acc is not None:
        acc.spambot_status = status
        acc.spambot_checked_at = time.time()
        acc.spambot_note = note
        store.upsert_account(acc)
        store.log_event("spambot_check", note, account=session_name)
    return status


class TelegramAccount:
    """Один клиентский аккаунт Telegram с сессией и отслеживанием состояния."""

    def __init__(self, session_name: str, session_file: str, name: str = "", daily_limit: int = 30,
                 is_master: bool = False, proxy: Optional[str] = None, device_profile: Optional[dict] = None):
        self.session_name = session_name
        self.session_file = session_file
        self.name = name or f"Acc {session_name}"
        self.daily_limit = daily_limit
        self.is_master = is_master
        self.proxy = proxy
        self.device_profile = device_profile or get_device_profile(session_name)
        self.is_active = True
        self.failure_count = 0
        self.last_error_at: Optional[float] = None
        self.daily_sent = 0
        self.daily_reset_at = time.time()
        self.banned_in_chats: set = set()
        self.client: Optional[TelegramClient] = None
        self._connected = False
        self._client_loop: Optional[asyncio.AbstractEventLoop] = None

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

    def mark_failed(self, error_code: Optional[int] = None, max_failures: int = 5):
        self.failure_count += 1
        self.last_error_at = time.time()
        threshold = max(1, int(max_failures))
        if self.failure_count >= threshold:
            self.is_active = False
            logging.warning("Аккаунт %s деактивирован после %d подряд ошибок", self.name, self.failure_count)

    def ban_in_chat(self, chat_id: int):
        self.banned_in_chats.add(chat_id)

    def is_banned_in_chat(self, chat_id: int) -> bool:
        return chat_id in self.banned_in_chats

    async def connect(self):
        """Подключает Telethon-клиент. Возвращает client (для await acc.connect())."""
        loop = asyncio.get_running_loop()
        if self._client_loop is not None and self._client_loop is not loop:
            if not self._client_loop.is_closed():
                raise RuntimeError("Сессия уже используется другой операцией.")
            self.client = None
            self._connected = False
            self._client_loop = None
        if self._connected and self.client:
            is_conn_fn = getattr(self.client, "is_connected", None)
            if not callable(is_conn_fn) or inspect.iscoroutinefunction(is_conn_fn):
                return self.client
            conn_val = is_conn_fn()
            if inspect.iscoroutine(conn_val):
                conn_val.close()
                return self.client
            if conn_val:
                return self.client
            logger.warning("Сессия %s потеряла соединение — переподключаем", self.session_name)
            self._connected = False
        # Не открывать второй SQLite-хендл на тот же .session файл
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None
            self._connected = False
        api_id = _get_telethon_api_id()
        api_hash = _get_telethon_api_hash()
        if not api_id or not api_hash:
            raise RuntimeError(f"TELETHON_API_ID/API_HASH не заданы для аккаунта {self.session_name}")
        # Telethon ищет сессию по пути без расширения; если путь к .session
        # неизвестен — используем имя сессии (обратная совместимость).
        if self.session_file:
            session_id = str(Path(self.session_file).with_suffix(""))
        else:
            session_id = self.session_name
        proxy_cfg = parse_proxy(self.proxy)
        profile = self.device_profile or get_device_profile(self.session_name)
        client_kwargs = {
            "device_model": profile["device_model"],
            "system_version": profile["system_version"],
            "app_version": profile["app_version"],
            "lang_code": profile.get("lang_code", "en"),
            "system_lang_code": profile.get("system_lang_code", "en-US"),
        }
        if proxy_cfg:
            client_kwargs["proxy"] = proxy_cfg
        self.client = TelegramClient(session_id, api_id, api_hash, **client_kwargs)
        self._client_loop = loop
        try:
            await self.client.connect()
            is_auth_fn = getattr(self.client, "is_user_authorized", None)
            if callable(is_auth_fn) and not await is_auth_fn():
                raise UnauthorizedError(
                    request=None,
                    message=f"Сессия {self.session_name} не авторизована",
                )
        except (Exception, asyncio.CancelledError):
            try:
                await self.disconnect()
            except Exception:
                logger.exception("Не удалось закрыть соединение после ошибки подключения")
            raise
        self._connected = True
        logger.info("Аккаунт %s подключён (master=%s)", self.name, self.is_master)
        return self.client

    async def join_chat(self, chat_identifier) -> bool:
        """Вступить в чат/группу/канал по username, ссылке или числовому ID."""
        client = await self._get_client_for_join()
        try:
            entity = await client.get_entity(chat_identifier)
            await client(JoinChannelRequest(entity))
            logger.info("%s вступил в чат %s", self.name, chat_identifier)
            return True
        except UserAlreadyParticipantError:
            logger.info("%s уже является участником чата %s", self.name, chat_identifier)
            return True
        except FloodWaitError as e:
            wait = getattr(e, "seconds", 60)
            logger.warning("FloodWait при вступлении %s в %s: ждём %d сек", self.name, chat_identifier, wait)
            return False
        except RPCError as e:
            logger.warning("RPC ошибка при вступлении %s в %s: %s", self.name, chat_identifier, e)
            return False
        except Exception as e:
            logger.error("Ошибка вступления %s в чат %s: %s", self.name, chat_identifier, e)
            return False

    async def _get_client_for_join(self):
        await self.connect()
        return self.client

    async def disconnect(self):
        if self._client_loop is not None and self._client_loop is not asyncio.get_running_loop():
            return
        try:
            if self.client:
                await self.client.disconnect()
        finally:
            self.client = None
            self._connected = False
            self._client_loop = None

    def __repr__(self):
        return f"TelegramAccount(name={self.name}, active={self.is_active}, sent={self.daily_sent}/{self.daily_limit})"


class AccountPool:
    """Пул клиентских аккаунтов Telethon с балансировкой нагрузки и ротацией."""

    def __init__(self, sessions_dir="sessions", state_file="account_state.json"):
        self.sessions_dir = sessions_dir
        self.state_file = state_file
        self.accounts: list[TelegramAccount] = []
        self.logger = logging.getLogger(__name__)
        self._load_state()

    def add_account(self, session_name: str, session_file: str, name: str = "", daily_limit: int = 30,
                    is_master: bool = False, proxy: Optional[str] = None, device_profile: Optional[dict] = None):
        for acc in self.accounts:
            if acc.session_name == session_name:
                return
        acc = TelegramAccount(
            session_name=session_name,
            session_file=session_file,
            name=name,
            daily_limit=daily_limit,
            is_master=is_master,
            proxy=proxy,
            device_profile=device_profile,
        )
        self.accounts.append(acc)
        self.logger.info("Добавлен аккаунт %s (сессия: %s, master=%s)", name or session_name, session_file, is_master)

    def sync_with_store(self, store) -> None:
        """Синхронизирует прокси, device_profile и прогрессивный лимит каждого аккаунта со store."""
        from domain import AccountRecord
        from guards import effective_account_daily_limit

        for acc in self.accounts:
            rec = store.get_account(acc.session_name)
            prof = get_device_profile(acc.session_name, rec)
            if rec is None:
                rec = AccountRecord(
                    session_name=acc.session_name,
                    device_model=prof["device_model"],
                    system_version=prof["system_version"],
                    app_version=prof["app_version"],
                    lang_code=prof["lang_code"],
                    system_lang_code=prof["system_lang_code"],
                    warmup_started_at=time.time(),
                )
                store.upsert_account(rec)
            else:
                changed = False
                if not rec.device_model:
                    rec.device_model = prof["device_model"]
                    changed = True
                if not rec.system_version:
                    rec.system_version = prof["system_version"]
                    changed = True
                if not rec.app_version:
                    rec.app_version = prof["app_version"]
                    changed = True
                if not rec.lang_code:
                    rec.lang_code = prof["lang_code"]
                    changed = True
                if not rec.system_lang_code:
                    rec.system_lang_code = prof["system_lang_code"]
                    changed = True
                if rec.warmup_started_at is None:
                    rec.warmup_started_at = time.time()
                    changed = True
                if changed:
                    store.upsert_account(rec)
                if rec.proxy:
                    acc.proxy = rec.proxy
            acc.device_profile = prof
            acc.daily_limit = effective_account_daily_limit(rec, acc.daily_limit)

    def get_available_account(self, exclude_chat_id: Optional[int] = None) -> Optional[TelegramAccount]:
        candidates = [
            a for a in self.accounts
            if not a.is_master
            and a.can_send()
            and (exclude_chat_id is None or not a.is_banned_in_chat(exclude_chat_id))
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

    def mark_failed(self, session_name: str, error_code: Optional[int] = None, chat_id: Optional[int] = None, max_failures: Optional[int] = None):
        if max_failures is None:
            try:
                max_failures = int(load_config().get("anti_ban", {}).get("max_consecutive_failures", 5))
            except Exception:
                max_failures = 5
        for acc in self.accounts:
            if acc.session_name == session_name:
                acc.mark_failed(error_code, max_failures=max_failures)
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

    def remove_account(self, session_name: str) -> bool:
        for i, acc in enumerate(self.accounts):
            if acc.session_name == session_name:
                self.accounts.pop(i)
                self._persist_state()
                self.logger.info("Аккаунт %s удалён из пула", session_name)
                return True
        return False

    def get_stats(self) -> list[dict]:
        return [
            {
                "name": acc.name,
                "session": acc.session_name,
                "is_master": acc.is_master,
                "is_active": acc.is_active,
                "failure_count": acc.failure_count,
                "daily_sent": acc.daily_sent,
                "daily_limit": acc.daily_limit,
                "banned_chats_count": len(acc.banned_in_chats),
            }
            for acc in self.accounts
        ]

    def get_master_account(self) -> Optional[TelegramAccount]:
        """Возвращает главный (мастер) аккаунт, если он есть в пуле."""
        for acc in self.accounts:
            if acc.is_master:
                return acc
        return None

    async def join_all_chats(
        self,
        chat_identifiers: list,
        allowed_sessions: Optional[set[str]] = None,
    ) -> dict[str, bool]:
        """Заставляет активные (и допущенные по allowed_sessions) аккаунты вступить в список чатов."""
        results: dict[str, bool] = {}
        for acc in self.accounts:
            if not acc.is_active:
                continue
            if allowed_sessions is not None and acc.session_name not in allowed_sessions:
                continue
            for chat_id in chat_identifiers:
                ok = await acc.join_chat(chat_id)
                results[f"{acc.session_name}:{chat_id}"] = ok
                # Пауза между вступлениями, чтобы не триггерить FloodWait
                await asyncio.sleep(2)
        return results

    def discover_sessions(self, pattern="*.session"):
        # Читаем дневной лимит из антибан-конфига
        config = load_config()
        try:
            daily_limit = int(config.get("anti_ban", {}).get("daily_limit_per_account", 30))
        except Exception:
            daily_limit = 30

        master_session = config.get("master_session", "tg_session")
        # Сессии хранятся в отдельном каталоге sessions/ (вне Git, с ограниченным ACL).
        # Для обратной совместимости, если каталога нет, ищем в корне проекта.
        sessions_dir = config.get("sessions_dir", self.sessions_dir)
        search_dir = Path(sessions_dir)
        if not search_dir.is_dir():
            search_dir = Path(self.sessions_dir)
        if not search_dir.is_dir():
            search_dir = Path(".")
        session_files = [
            sf for sf in search_dir.glob(pattern)
            if "damaged" not in sf.parts  # повреждённые сессии не загружаем
        ]
        accounts_by_session = {account.session_name: account for account in self.accounts}
        for sf in session_files:
            session_name = sf.stem
            is_master = (session_name == master_session)
            existing = accounts_by_session.get(session_name)
            if existing is not None:
                existing.session_file = str(sf)
                existing.is_master = is_master
                existing.daily_limit = daily_limit
                continue
            self.add_account(
                session_name=session_name,
                session_file=str(sf),
                name=session_name,
                daily_limit=daily_limit,
                is_master=is_master,
            )
        self.logger.info("Найдено сессий: %d (дневной лимит/аккаунт: %d)", len(session_files), daily_limit)

    def _load_state(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and {"chat_to_account", "account_cooldowns"} & data.keys():
                return
            if not isinstance(data, list):
                raise ValueError("Состояние пула аккаунтов должно быть JSON-массивом")
            for item in data:
                acc = TelegramAccount(
                    session_name=item.get("session_name", ""),
                    session_file=item.get("session_file", ""),
                    name=item.get("name", ""),
                    daily_limit=item.get("daily_limit", 30),
                    is_master=item.get("is_master", False),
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
                    "is_master": acc.is_master,
                    "is_active": acc.is_active,
                    "failure_count": acc.failure_count,
                    "daily_sent": acc.daily_sent,
                    "daily_reset_at": acc.daily_reset_at,
                    "banned_in_chats": list(acc.banned_in_chats),
                })
            if not save_config(data, self.state_file):
                self.logger.error("Не удалось сохранить состояние аккаунтов в %s", self.state_file)
        except Exception as e:
            self.logger.error("Не удалось сохранить состояние аккаунтов: %s", e)


account_pool = AccountPool()
