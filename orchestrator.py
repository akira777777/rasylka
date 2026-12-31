"""
🎼 Аккаунт-оркестратор для Telethon (.session файлы).

Координирует несколько аккаунтов в пуле:
• Распределение чатов между аккаунтами (без дублей отправки в один чат от разных аккаунов)
• Балансировка нагрузки — каждый аккаунт не превышает дневной лимит
• Ротация при FloodWait/бан — аккаунт временно выводится из ротации
• Отслеживание состояния в orchestrator_state.json (персистентно между запусками)
• Антибан: дневные лимиты, cooldown, ночной режим, stealth-паузы
"""

import asyncio
import json
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Optional

from telethon import TelegramClient
from telethon.errors import UnauthorizedError
from telethon.errors import FloodWaitError, ChatWriteForbiddenError, RPCError, UserPrivacyRestrictedError, UserNotMutualContactError, UserAlreadyParticipantError
from telethon.tl.functions.channels import InviteToChannelRequest, JoinChannelRequest
from telethon.tl.functions.messages import AddChatUserRequest
from telethon.tl.types import Channel, Chat, InputPeerChannel, InputPeerChat

from account_manager import account_pool, TelegramAccount
from config_loader import DEFAULT_TIMEZONE, get_current_hour, load_config, save_config

logger = logging.getLogger("orchestrator")


class AccountOrchestrator:
    """
    Оркестр аккаунтов: назначает каждому чату "ведущий" аккаунт,
    следит за лимитами и ротирует при ошибках.
    """

    def __init__(self, state_file: str | Path | None = None):
        self.state_file = Path("orchestrator_state.json") if state_file is None else Path(state_file)
        self.chat_to_account: dict[int, str] = {}  # chat_id -> session_name
        self.account_cooldowns: dict[str, float] = {}  # session_name -> timestamp
        self.logger = logging.getLogger(__name__)

        # Антибан-настройки из config.json
        self._load_anti_ban_config()

        self._load_state(allow_legacy=state_file is None)

    # ------------------------------------------------------------------
    # Конфиг / антибан
    # ------------------------------------------------------------------
    def _load_anti_ban_config(self):
        try:
            config = load_config()
            ab = config.get("anti_ban", {})
            self.daily_limit_per_account = int(ab.get("daily_limit_per_account", 25))
            self.max_daily_messages_total = int(ab.get("max_daily_messages_total", 200))
            self.flood_wait_backoff = int(ab.get("flood_wait_backoff_seconds", 300))
            self.max_consecutive_failures = int(ab.get("max_consecutive_failures", 3))
            self.account_cooldown_seconds = int(ab.get("account_cooldown_seconds", 600))
            self.random_jitter = int(ab.get("random_jitter_seconds", 30))
            self.avoid_night = bool(ab.get("avoid_night_sending", True))
            self.stealth_start = int(ab.get("stealth_hours_start", 22))
            self.stealth_end = int(ab.get("stealth_hours_end", 8))
            self.timezone = str(ab.get("timezone") or DEFAULT_TIMEZONE)
            self.logger.info("Антибан-конфиг загружен: дневной лимит/аккаунт=%d, ночной режим=%s (%s)",
                        self.daily_limit_per_account, self.avoid_night, self.timezone)
        except Exception as e:
            self.logger.warning("Не удалось загрузить антибан-конфиг, используются дефолты: %s", e)
            self.daily_limit_per_account = 25
            self.max_daily_messages_total = 200
            self.flood_wait_backoff = 300
            self.max_consecutive_failures = 3
            self.account_cooldown_seconds = 600
            self.random_jitter = 30
            self.avoid_night = True
            self.stealth_start = 22
            self.stealth_end = 8
            self.timezone = DEFAULT_TIMEZONE

    def _is_night(self) -> bool:
        """Возвращает True, если сейчас ночные часы в целевой таймзоне (запрет отправки)."""
        if not self.avoid_night:
            return False
        hour = get_current_hour(self.timezone)
        if self.stealth_start > self.stealth_end:
            return hour >= self.stealth_start or hour < self.stealth_end
        return self.stealth_start <= hour < self.stealth_end

    # ------------------------------------------------------------------
    # Состояние
    # ------------------------------------------------------------------
    def _load_state(self, *, allow_legacy: bool):
        try:
            migrate_legacy = allow_legacy and not self.state_file.exists()
            source = self.state_file.with_name("account_state.json") if migrate_legacy else self.state_file
            data = json.loads(source.read_text(encoding="utf-8"))
            if migrate_legacy and isinstance(data, list):
                return
            if not isinstance(data, dict):
                raise ValueError("Состояние оркестратора должно быть JSON-объектом")
            assignments = data.get("chat_to_account", {})
            cooldowns = data.get("account_cooldowns", {})
            if not isinstance(assignments, dict) or not isinstance(cooldowns, dict):
                raise ValueError("Назначения и периоды ожидания должны быть JSON-объектами")
            self.chat_to_account = {int(chat_id): session for chat_id, session in assignments.items()}
            self.account_cooldowns = cooldowns
            if migrate_legacy:
                self._persist_state()
            logger.info("Состояние оркестратора загружено: %d чатов на аккаунты",
                        len(self.chat_to_account))
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("Не удалось загрузить состояние оркестратора: %s", e)

    def _persist_state(self):
        data = {
            "chat_to_account": self.chat_to_account,
            "account_cooldowns": self.account_cooldowns,
        }
        save_config(data, self.state_file)

    # ------------------------------------------------------------------
    # Назначение аккаунта на чат
    # ------------------------------------------------------------------
    def assign_account_to_chat(self, chat_id: int, session_name: str):
        """Закрепляет чат за аккаунтом (ведущий отправитель)."""
        self.chat_to_account[chat_id] = session_name
        self._persist_state()

    def get_account_for_chat(self, chat_id: int) -> Optional[str]:
        """Возвращает session_name аккаунта, закреплённого за чатом."""
        return self.chat_to_account.get(chat_id)

    def rebalance_chats(self):
        """Перераспределяет чаты между активными аккаунтами равномерно (кроме мастера), учитывая баны в чатах."""
        accounts = [a for a in account_pool.accounts if a.is_active and not a.is_master]
        if not accounts:
            logger.warning("Нет рабочих аккаунтов для перераспределения чатов")
            return
        chat_ids = list(self.chat_to_account.keys())
        self.chat_to_account.clear()
        assigned_count = {a.session_name: 0 for a in accounts}
        for chat_id in chat_ids:
            eligible = [a for a in accounts if not a.is_banned_in_chat(chat_id)]
            pool = eligible or accounts
            acc = min(pool, key=lambda a: (assigned_count[a.session_name], a.daily_sent))
            self.chat_to_account[chat_id] = acc.session_name
            assigned_count[acc.session_name] += 1
        self._persist_state()
        logger.info("Чаты перераспределены между %d рабочими аккаунтами", len(accounts))

    # ------------------------------------------------------------------
    # Мастер-аккаунт: управление членством
    # ------------------------------------------------------------------
    def _normalize_chat_identifier(self, chat_identifier) -> str:
        """Приводит идентификатор чата к строке для get_entity (поддерживает ID, username, t.me ссылки, invite links)."""
        if isinstance(chat_identifier, int):
            return str(chat_identifier)
        s = str(chat_identifier).strip()
        # Несколько @username / ID в одном поле — частая ошибка вставки из списка
        parts = [p for p in re.split(r"[\s,;]+", s) if p]
        if len(parts) > 1:
            raise ValueError(
                "Укажите один chat_id или @username за раз "
                f"(получено {len(parts)} значений). Пример: @kuce_beograd"
            )
        if parts:
            s = parts[0]
        # t.me ссылки и invite links — Telethon сам разберёт
        return s

    async def master_join_all_configured_chats(self, chat_identifiers: list) -> dict[str, bool]:
        """Мастер вступает в чаты по переданному списку идентификаторов.
        Если список пуст — использует chat_usernames и chat_ids из конфига.
        Поддерживает username (@username) — лучший способ для приватных групп.
        """
        master = account_pool.get_master_account()
        if not master:
            logger.error("Мастер-аккаунт не найден в пуле")
            return {}
        client = await self._get_client(master)
        results: dict[str, bool] = {}

        # Если список не передан — используем конфиг
        if not chat_identifiers:
            config = load_config()
            usernames = config.get("chat_usernames", [])
            chat_ids = config.get("chat_ids", [])
            all_identifiers = list(usernames) + [str(cid) for cid in chat_ids]
        else:
            all_identifiers = [str(cid) for cid in chat_identifiers]

        for chat_identifier in all_identifiers:
            try:
                norm = self._normalize_chat_identifier(chat_identifier)
            except ValueError as e:
                logger.warning("%s", e)
                results[str(chat_identifier)] = False
                continue
            try:
                digits = norm.removeprefix("-")
                lookup = int(norm) if digits.isascii() and digits.isdigit() else norm
                entity = await client.get_entity(lookup)
                await client(JoinChannelRequest(entity))
                results[norm] = True
                logger.info("Мастер вступил в чат %s", norm)
            except UserAlreadyParticipantError:
                results[norm] = True
                logger.info("Мастер уже в чате %s", norm)
            except UnauthorizedError:
                raise
            except FloodWaitError as e:
                # Никогда не урезаем реальное ожидание Telegram!
                wait_time = int(getattr(e, "seconds", 0) or 60)
                logger.warning("FloodWait для %s: ждём %d сек...", norm, wait_time)
                results[norm] = False
                await asyncio.sleep(wait_time)
                continue
            except Exception as e:
                if "InputPeerUser" in str(e):
                    results[norm] = False
                    logger.warning("%s — это бот/пользователь, пропускаем", norm)
                else:
                    results[norm] = False
                    logger.warning("Мастер не смог вступить в чат %s: %s", norm, e)
            await asyncio.sleep(2)
        return results

    async def master_invite_account_to_chat(self, chat_identifier, target_session: str) -> bool:
        """Мастер добавляет конкретный аккаунт в чат (по username, ID или ссылке на чат)."""
        master = account_pool.get_master_account()
        if not master:
            logger.error("Мастер-аккаунт не найден в пуле")
            return False
        target = self._find_account_by_session(target_session)
        if not target:
            logger.error("Целевой аккаунт %s не найден", target_session)
            return False

        try:
            norm = self._normalize_chat_identifier(chat_identifier)
        except ValueError as e:
            logger.warning("%s", e)
            return False

        master_client = await self._get_client(master)
        target_input_user = None
        try:
            # session_name ≠ Telegram username: берём User через сессию воркера, затем сразу
            # отключаем воркера, чтобы не держать SQLite .session открытым (database is locked).
            target_client = await target.connect()
            try:
                target_me = await target_client.get_me()
                if target_me is None:
                    logger.warning("Воркер %s не авторизован — пропускаем приглашение", target_session)
                    return False
                target_input_user = await master_client.get_input_entity(target_me)
            finally:
                try:
                    await target.disconnect()
                except Exception:
                    logger.exception("Не удалось отключить воркер %s после get_me", target_session)

            if target_input_user is None:
                return False

            digits = norm.removeprefix("-")
            lookup = int(norm) if digits.isascii() and digits.isdigit() else norm
            entity = await master_client.get_entity(lookup)
            # Для супергрупп и каналов — InviteToChannelRequest
            if isinstance(entity, (Channel, InputPeerChannel)):
                await master_client(InviteToChannelRequest(
                    channel=entity,
                    users=[target_input_user]
                ))
            # Для обычных чатов — AddChatUserRequest
            elif isinstance(entity, (Chat, InputPeerChat)):
                chat_target_id = entity.chat_id if isinstance(entity, InputPeerChat) else entity.id
                await master_client(AddChatUserRequest(
                    chat_id=chat_target_id,
                    user_id=target_input_user,
                    fwd_limit=0
                ))
            else:
                # Общий случай — пробуем InviteToChannelRequest
                await master_client(InviteToChannelRequest(
                    channel=entity,
                    users=[target_input_user]
                ))
            logger.info("Мастер добавил аккаунт %s в чат %s", target_session, norm)
            return True
        except UserPrivacyRestrictedError:
            logger.warning("Мастер не может добавить %s в чат %s: приватность пользователя", target_session, norm)
            return False
        except UserNotMutualContactError:
            logger.warning("Мастер не может добавить %s в чат %s: не взаимный контакт", target_session, norm)
            return False
        except UserAlreadyParticipantError:
            logger.info("Аккаунт %s уже в чате %s", target_session, norm)
            return True
        except Exception as e:
            logger.warning("Ошибка добавления мастера %s в чат %s: %s", target_session, norm, e)
            return False

    async def master_invite_all_workers_to_chat(self, chat_identifier) -> dict[str, bool]:
        """Мастер добавляет все рабочие аккаунты (кроме себя) в указанный чат."""
        master = account_pool.get_master_account()
        if not master:
            logger.error("Мастер-аккаунт не найден в пуле")
            return {}
        workers = [a for a in account_pool.accounts if a.is_active and not a.is_master]
        results: dict[str, bool] = {}
        for acc in workers:
            ok = await self.master_invite_account_to_chat(chat_identifier, acc.session_name)
            results[acc.session_name] = ok
            await asyncio.sleep(3)  # пауза между приглашениями, чтобы не триггерить FloodWait
        return results

    # ------------------------------------------------------------------
    # Подбор доступного аккаунта
    # ------------------------------------------------------------------
    def pick_account(self, exclude_chat_id: Optional[int] = None) -> Optional[TelegramAccount]:
        """
        Выбирает лучший доступный аккаунт для отправки.
        Мастер-аккаунт НЕ участвует в рассылке — он только состоит в группах
        и при необходимости добавляет другие аккаунты в чаты.
        Приоритет:
        1. Аккаунт, закреплённый за чатом (если он свободен)
        2. Наименее загруженный активный аккаунт вне cooldown
        """
        now = time.time()

        # Ночной режим — не слать
        if self._is_night():
            logger.debug("Ночной режим — отправка приостановлена")
            return None

        # Глобальный дневной лимит всех сообщений (не считаем мастер-аккаунт)
        total_sent_today = sum(a.daily_sent for a in account_pool.accounts if not a.is_master)
        if total_sent_today >= self.max_daily_messages_total:
            logger.warning("Достигнут глобальный дневной лимит (%d/%d)",
                           total_sent_today, self.max_daily_messages_total)
            return None

        # 1. Если для чата есть закреплённый аккаунт и он может слать — берём его
        if exclude_chat_id is not None:
            session = self.get_account_for_chat(exclude_chat_id)
            if session:
                acc = self._find_account_by_session(session)
                if (
                    acc
                    and not acc.is_master
                    and acc.can_send()
                    and not self._is_on_cooldown(session, now)
                    and not acc.is_banned_in_chat(exclude_chat_id)
                ):
                    return acc

        # 2. Иначе — наименее загруженный активный аккаунт вне cooldown (кроме мастера)
        candidates = []
        for acc in account_pool.accounts:
            if acc.is_master:
                continue  # мастер не рассылает
            if not acc.is_active:
                continue
            if not acc.can_send():
                continue
            if exclude_chat_id is not None and acc.is_banned_in_chat(exclude_chat_id):
                continue
            if self._is_on_cooldown(acc.session_name, now):
                continue
            candidates.append(acc)

        if not candidates:
            return None

        # Сортируем по количеству отправленных сегодня (меньше — лучше)
        candidates.sort(key=lambda a: a.daily_sent)
        return candidates[0]

    def _find_account_by_session(self, session_name: str) -> Optional[TelegramAccount]:
        for acc in account_pool.accounts:
            if acc.session_name == session_name:
                return acc
        return None

    def _is_on_cooldown(self, session_name: str, now: Optional[float] = None) -> bool:
        if now is None:
            now = time.time()
        cooldown_until = self.account_cooldowns.get(session_name, 0)
        return now < cooldown_until

    def set_cooldown(self, session_name: str, seconds: Optional[int] = None):
        """Ставит аккаунт на паузу (cooldown). Если seconds=None — берёт из конфига."""
        if seconds is None:
            seconds = self.account_cooldown_seconds
        until = time.time() + seconds
        self.account_cooldowns[session_name] = until
        self._persist_state()
        logger.info("Аккаунт %s на паузе %d сек (до %s)",
                    session_name, seconds, time.strftime("%H:%M:%S", time.localtime(until)))

    def clear_cooldown(self, session_name: str):
        self.account_cooldowns.pop(session_name, None)
        self._persist_state()

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------
    def get_stats(self) -> dict:
        total_chats = len(self.chat_to_account)
        accounts_stats = account_pool.get_stats()
        total_sent = sum(a.daily_sent for a in account_pool.accounts if not a.is_master)
        return {
            "total_chats_assigned": total_chats,
            "total_sent_today": total_sent,
            "max_daily_total": self.max_daily_messages_total,
            "night_mode_active": self._is_night(),
            "accounts": accounts_stats,
            "cooldowns": {
                s: max(0, int(t - time.time()))
                for s, t in self.account_cooldowns.items()
                if t > time.time()
            },
        }

    # ------------------------------------------------------------------
    # Отправка с оркестрацией
    # ------------------------------------------------------------------
    async def send_to_chat(self, chat_id: int, message: str,
                           media_path=None, media_filename=None,
                           max_retries: int = 3) -> bool:
        """
        Отправляет сообщение в один чат с учётом оркестрации.
        Старая точка входа: также проходит общие проверки конвейера (HALT).
        """
        # Аварийная остановка и глобальные проверки (единый путь с конвейером)
        try:
            from store import PipelineStore
            from guards import check_global
            guard = check_global(PipelineStore())
            if not guard.ok:
                self.logger.warning("Отправка в чат %s заблокирована: %s", chat_id, guard.reason)
                return False
        except Exception as e:
            self.logger.warning("Ошибка проверки check_global для чата %s: %s", chat_id, e)
            if Path("HALT").exists():
                self.logger.warning("Отправка в чат %s заблокирована: найден файл HALT", chat_id)
                return False

        if self._is_night():
            self.logger.info("Ночной режим — пропуск чата %s", chat_id)
            return False

        attempt = 0
        tried: set[str] = set()

        while attempt < max_retries:
            if Path("HALT").exists():
                self.logger.warning("Отправка в чат %s остановлена: найден файл HALT", chat_id)
                return False
            attempt += 1
            acc = self.pick_account(exclude_chat_id=chat_id)
            if not acc:
                self.logger.error("Нет доступных аккаунтов для чата %s", chat_id)
                return False

            if acc.session_name in tried:
                break
            tried.add(acc.session_name)

            try:
                client = await self._get_client(acc)
                await self._send(client, chat_id, message, media_path, media_filename)

                # Успех — закрепляем аккаунт за чатом и сохраняем состояние пула
                self.assign_account_to_chat(chat_id, acc.session_name)
                account_pool.mark_success(acc.session_name)
                self.logger.info("Сообщение в чат %s через %s", chat_id, acc.name)
                return True

            except ChatWriteForbiddenError:
                self.logger.warning("%s не может писать в чат %s (бан). Ротация.", acc.name, chat_id)
                account_pool.mark_failed(
                    acc.session_name,
                    error_code=403,
                    chat_id=chat_id,
                    max_failures=self.max_consecutive_failures,
                )
                self.set_cooldown(acc.session_name, self.account_cooldown_seconds)
                continue

            except FloodWaitError as e:
                # Никогда не урезаем реальное ожидание Telegram!
                # Временный 429 не должен навсегда деактивировать аккаунт глобально.
                raw_wait = int(getattr(e, "seconds", 0) or 0)
                wait = (raw_wait + 5) if raw_wait > 0 else self.flood_wait_backoff
                self.logger.warning("FloodWait для %s: %d сек (%d/%d) — ротация на другой аккаунт",
                                    acc.name, wait, attempt, max_retries)
                self.set_cooldown(acc.session_name, wait)
                continue

            except RPCError as e:
                code = getattr(e, "code", None)
                if code in (403, 429):
                    if code == 403:
                        account_pool.ban_in_chat(acc.session_name, chat_id)
                        self.set_cooldown(acc.session_name, self.account_cooldown_seconds)
                    else:
                        self.set_cooldown(acc.session_name, self.flood_wait_backoff)
                    continue
                self.logger.warning("RPC ошибка для %s в чате %s: %s", acc.name, chat_id, e)
                account_pool.mark_failed(
                    acc.session_name,
                    error_code=code,
                    max_failures=self.max_consecutive_failures,
                )
                return False

            except Exception as e:
                self.logger.error("Ошибка отправки в %s через %s: %s", chat_id, acc.name, e)
                account_pool.mark_failed(
                    acc.session_name,
                    max_failures=self.max_consecutive_failures,
                )
                return False

        self.logger.error("Все попытки для чата %s исчерпаны", chat_id)
        return False

    async def _get_client(self, acc: TelegramAccount) -> TelegramClient:
        await acc.connect()
        return acc.client

    async def run_protection_cycle(self, store, anti_ban: Optional[dict] = None, check_spambot_flag: bool = False) -> dict:
        """Синхронизирует защиту аккаунтов пула и запускает цикл прогрева/автоответов."""
        from supabase_sync import SupabaseAccountSync
        from warmup_worker import run_warmup_cycle

        sb = SupabaseAccountSync()
        if sb.is_configured:
            try:
                sb.pull_to_store(store)
            except Exception as e:
                logger.warning("Не удалось загрузить аккаунты из Supabase: %s", e)

        account_pool.sync_with_store(store)
        connected = []
        for acc in account_pool.accounts:
            if not acc.is_active:
                continue
            try:
                client = await self._get_client(acc)
                connected.append((acc.session_name, client))
            except Exception as e:
                logger.warning("Не удалось подключить %s для прогрева: %s", acc.session_name, e)
        if not connected:
            res = {"skipped": "no_connected_accounts"}
        else:
            res = await run_warmup_cycle(connected, store, anti_ban=anti_ban, check_spambot_flag=check_spambot_flag)

        if sb.is_configured:
            try:
                sb.push_store_accounts(store)
            except Exception as e:
                logger.warning("Не удалось выгрузить аккаунты в Supabase: %s", e)
        return res

    @staticmethod
    async def _send(client: TelegramClient, chat_id: int, message: str,
                    media_path=None, media_filename=None):
        if media_path and media_filename:
            name = str(media_filename).strip()
            if (
                not name
                or Path(name).name != name
                or "/" in name
                or "\\" in name
                or ".." in Path(name).parts
            ):
                raise ValueError(f"Недопустимое имя медиафайла: {media_filename!r}")
            base_dir = Path(media_path).resolve()
            file_path = (base_dir / name).resolve()
            if file_path.parent != base_dir:
                raise ValueError(f"Путь к медиафайлу выходит за пределы каталога: {media_filename!r}")
            if not file_path.is_file():
                raise FileNotFoundError(f"Медиафайл не найден: {file_path}")
            await client.send_file(chat_id, file_path, caption=message)
        else:
            await client.send_message(chat_id, message)

    async def disconnect_all(self):
        for acc in account_pool.accounts:
            await acc.disconnect()


# Глобальный экземпляр
orchestrator = AccountOrchestrator()
