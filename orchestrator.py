"""
🎼 Аккаунт-оркестратор для Telethon (.session файлы).

Координирует несколько аккаунтов в пуле:
• Распределение чатов между аккаунтами (без дублей отправки в один чат от разных аккаунов)
• Балансировка нагрузки — каждый аккаунт не превышает дневной лимит
• Ротация при FloodWait/бан — аккаунт временно выводится из ротации
• Отслеживание состояния в account_state.json (персистентно между запусками)
• Антибан: дневные лимиты, cooldown, ночной режим, stealth-паузы
"""

import asyncio
import json
import logging
import os
import random
import time
from pathlib import Path
from typing import Optional

from telethon import TelegramClient
from telethon.errors import FloodWaitError, ChatWriteForbiddenError, RPCError

from account_manager import account_pool, TelegramAccount
from config_loader import load_config

logger = logging.getLogger("orchestrator")


class AccountOrchestrator:
    """
    Оркестр аккаунтов: назначает каждому чату "ведущий" аккаунт,
    следит за лимитами и ротирует при ошибках.
    """

    def __init__(self, state_file: str = "account_state.json"):
        self.state_file = state_file
        self.chat_to_account: dict[int, str] = {}  # chat_id -> session_name
        self.account_cooldowns: dict[str, float] = {}  # session_name -> timestamp
        self.logger = logging.getLogger(__name__)

        # Антибан-настройки из config.json
        self._load_anti_ban_config()

        self._load_state()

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
            logger.info("Антибан-конфиг загружен: дневной лимит/аккаунт=%d, ночной режим=%s",
                        self.daily_limit_per_account, self.avoid_night)
        except Exception as e:
            logger.warning("Не удалось загрузить антибан-конфиг, используются дефолты: %s", e)
            self.daily_limit_per_account = 25
            self.max_daily_messages_total = 200
            self.flood_wait_backoff = 300
            self.max_consecutive_failures = 3
            self.account_cooldown_seconds = 600
            self.random_jitter = 30
            self.avoid_night = True
            self.stealth_start = 22
            self.stealth_end = 8

    def _is_night(self) -> bool:
        """Возвращает True, если сейчас ночные часы (запрет отправки)."""
        if not self.avoid_night:
            return False
        hour = time.localtime().tm_hour
        if self.stealth_start > self.stealth_end:
            return hour >= self.stealth_start or hour < self.stealth_end
        return self.stealth_start <= hour < self.stealth_end

    # ------------------------------------------------------------------
    # Состояние
    # ------------------------------------------------------------------
    def _load_state(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.chat_to_account = {
                int(k): v for k, v in data.get("chat_to_account", {}).items()
            }
            self.account_cooldowns = data.get("account_cooldowns", {})
            logger.info("Состояние оркестратора загружено: %d чатов на аккаунты",
                        len(self.chat_to_account))
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("Не удалось загрузить состояние оркестратора: %s", e)

    def _persist_state(self):
        try:
            data = {
                "chat_to_account": {str(k): v for k, v in self.chat_to_account.items()},
                "account_cooldowns": self.account_cooldowns,
            }
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error("Не удалось сохранить состояние оркестратора: %s", e)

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
        """Перераспределяет чаты между активными аккаунтами равномерно."""
        accounts = [a for a in account_pool.accounts if a.is_active]
        if not accounts:
            return
        self.chat_to_account.clear()
        for idx, chat_id in enumerate(list(self.chat_to_account.keys())):
            acc = accounts[idx % len(accounts)]
            self.chat_to_account[chat_id] = acc.session_name
        self._persist_state()
        logger.info("Чаты перераспределены между %d аккаунтами", len(accounts))

    # ------------------------------------------------------------------
    # Подбор доступного аккаунта
    # ------------------------------------------------------------------
    def pick_account(self, exclude_chat_id: Optional[int] = None) -> Optional[TelegramAccount]:
        """
        Выбирает лучший доступный аккаунт для отправки.
        Приоритет: аккаунт, закреплённый за чатом (если он свободен),
        затем — наименее загруженный активный аккаунт вне cooldown.
        """
        now = time.time()

        # Ночной режим — не слать
        if self._is_night():
            logger.debug("Ночной режим — отправка приостановлена")
            return None

        # Глобальный дневной лимит всех сообщений
        total_sent_today = sum(a.daily_sent for a in account_pool.accounts)
        if total_sent_today >= self.max_daily_messages_total:
            logger.warning("Достигнут глобальный дневной лимит (%d/%d)",
                           total_sent_today, self.max_daily_messages_total)
            return None

        # 1. Если для чата есть закреплённый аккаунт и он может слать — берём его
        if exclude_chat_id is not None:
            session = self.get_account_for_chat(exclude_chat_id)
            if session:
                acc = self._find_account_by_session(session)
                if acc and acc.can_send() and not self._is_on_cooldown(session, now):
                    return acc

        # 2. Иначе — наименее загруженный активный аккаунт вне cooldown
        candidates = []
        for acc in account_pool.accounts:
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
        total_sent = sum(a.daily_sent for a in account_pool.accounts)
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
        """
        if self._is_night():
            self.logger.info("Ночной режим — пропуск чата %s", chat_id)
            return False

        attempt = 0
        tried: set[str] = set()

        while attempt < max_retries:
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

                # Успех — закрепляем аккаунт за чатом
                self.assign_account_to_chat(chat_id, acc.session_name)
                acc.mark_success()
                self.logger.info("Сообщение в чат %s через %s", chat_id, acc.name)
                return True

            except ChatWriteForbiddenError as e:
                self.logger.warning("%s не может писать в чат %s (бан). Ротация.", acc.name, chat_id)
                acc.ban_in_chat(chat_id)
                acc.mark_failed(error_code=403)
                self.set_cooldown(acc.session_name, self.account_cooldown_seconds)
                continue

            except FloodWaitError as e:
                wait = getattr(e, "seconds", self.flood_wait_backoff)
                wait = min(wait, self.flood_wait_backoff)
                self.logger.warning("FloodWait для %s: %d сек (%d/%d)",
                                    acc.name, wait, attempt, max_retries)
                acc.mark_failed(error_code=429)
                self.set_cooldown(acc.session_name, wait)
                await asyncio.sleep(min(wait, 60))
                continue

            except RPCError as e:
                code = getattr(e, "code", None)
                if code in (403, 429):
                    acc.mark_failed(error_code=code)
                    if code == 403:
                        acc.ban_in_chat(chat_id)
                        self.set_cooldown(acc.session_name, self.account_cooldown_seconds)
                    continue
                self.logger.warning("RPC ошибка для %s в чате %s: %s", acc.name, chat_id, e)
                acc.mark_failed(error_code=code)
                return False

            except Exception as e:
                self.logger.error("Ошибка отправки в %s через %s: %s", chat_id, acc.name, e)
                acc.mark_failed()
                return False

        self.logger.error("Все попытки для чата %s исчерпаны", chat_id)
        return False

    async def _get_client(self, acc: TelegramAccount) -> TelegramClient:
        if acc.client is None or not acc._connected:
            await acc.connect()
        return acc.client

    @staticmethod
    async def _send(client: TelegramClient, chat_id: int, message: str,
                    media_path=None, media_filename=None):
        from pathlib import Path
        if media_path and media_filename:
            file_path = Path(media_path) / media_filename
            if file_path.exists():
                await client.send_file(chat_id, file_path, caption=message)
            else:
                await client.send_message(chat_id, message)
        else:
            await client.send_message(chat_id, message)

    async def disconnect_all(self):
        for acc in account_pool.accounts:
            await acc.disconnect()


# Глобальный экземпляр
orchestrator = AccountOrchestrator()
