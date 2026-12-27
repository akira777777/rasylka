import asyncio
import logging
import random
from pathlib import Path
from typing import Optional

from telethon import TelegramClient
from telethon.errors import FloodWaitError, ChatWriteForbiddenError, RPCError

from account_manager import account_pool, TelegramAccount


class BroadcastEngine:
    """Отправляет сообщения в Telegram через пул клиентских сессий (Telethon)."""

    def __init__(self, config, chat_ids):
        self.config = config
        self.chat_ids = list(chat_ids)
        self.clients: dict[str, TelegramClient] = {}
        self.logger = logging.getLogger(__name__)
        self.logger.info(
            "Движок рассылки инициализирован для %d чатов, пул аккаунтов: %d",
            len(self.chat_ids), len(account_pool.accounts),
        )

    async def _get_client(self, acc: TelegramAccount) -> TelegramClient:
        """Возвращает подключённый клиент Telethon для аккаунта."""
        if acc.client is None or not acc._connected:
            await acc.connect()
        return acc.client

    async def send_with_account_rotation(self, chat_id: int, message: str,
                                         media_path=None, media_filename=None) -> bool:
        """
        Отправляет сообщение в чат с ротацией аккаунтов при ошибках.
        """
        max_retries = int(self.config.get("max_retries", 3))
        attempt = 0
        tried_accounts: set[str] = set()

        while attempt < max_retries:
            attempt += 1

            acc: Optional[TelegramAccount] = account_pool.get_available_account(exclude_chat_id=chat_id)
            if not acc:
                self.logger.error("Нет доступных аккаунтов для отправки в чат %s", chat_id)
                return False

            if acc.session_name in tried_accounts:
                break
            tried_accounts.add(acc.session_name)

            if self.config.get("stealth_mode"):
                pause = float(self.config.get("pause_between_messages", 1.0))
                jitter = random.uniform(0, pause)
                await asyncio.sleep(pause + jitter)

            try:
                client = await self._get_client(acc)
                if media_path and media_filename:
                    file_path = Path(media_path) / media_filename
                    if file_path.exists():
                        await client.send_file(chat_id, file_path, caption=message)
                    else:
                        await client.send_message(chat_id, message)
                else:
                    await client.send_message(chat_id, message)

                self.logger.info("Сообщение отправлено в чат %s через %s", chat_id, acc.name)
                account_pool.mark_success(acc.session_name)
                return True

            except ChatWriteForbiddenError as e:
                self.logger.warning("Аккаунт %s не может писать в чат %s (бан). Ротация...", acc.name, chat_id)
                account_pool.mark_failed(acc.session_name, error_code=403, chat_id=chat_id)
                continue

            except FloodWaitError as e:
                wait = getattr(e, "seconds", 60)
                self.logger.warning("FloodWait для %s: ждём %d сек (%d/%d)...", acc.name, wait, attempt, max_retries)
                account_pool.mark_failed(acc.session_name, error_code=429)
                await asyncio.sleep(min(wait, 60))
                continue

            except RPCError as e:
                error_code = getattr(e, "code", None)
                if error_code in (403, 429):
                    self.logger.warning("RPC ошибка %d для %s в чате %s. Ротация...", error_code, acc.name, chat_id)
                    account_pool.mark_failed(acc.session_name, error_code=error_code, chat_id=chat_id)
                    continue
                self.logger.warning("Временная ошибка Telethon (%s) для чата %s через %s: %s",
                                    type(e).__name__, chat_id, acc.name, e)
                account_pool.mark_failed(acc.session_name, error_code=error_code)
                return False

            except Exception as e:
                self.logger.error("Неожиданная ошибка при отправке в %s через %s: %s", chat_id, acc.name, e)
                account_pool.mark_failed(acc.session_name)
                return False

        self.logger.error("Все попытки отправки в %s исчерпаны (попробовано аккаунтов: %d).",
                          chat_id, len(tried_accounts))
        return False

    async def broadcast_all(self, message: str, media_path=None, media_filename=None):
        results = {}
        max_concurrent = int(self.config.get("max_concurrent", 1))

        if max_concurrent > 1:
            semaphore = asyncio.Semaphore(max_concurrent)

            async def bounded_send(chat_id):
                async with semaphore:
                    success = await self.send_with_account_rotation(
                        chat_id, message, media_path=media_path, media_filename=media_filename
                    )
                    if self.config.get("stealth_mode"):
                        pause = float(self.config.get("pause_between_messages", 1.0))
                        await asyncio.sleep(pause)
                    return chat_id, success

            tasks = [bounded_send(cid) for cid in self.chat_ids]
            for coro in asyncio.as_completed(tasks):
                chat_id, success = await coro
                results[chat_id] = success
        else:
            for chat_id in self.chat_ids:
                success = await self.send_with_account_rotation(
                    chat_id, message, media_path=media_path, media_filename=media_filename
                )
                results[chat_id] = success
                if self.config.get("stealth_mode"):
                    pause = float(self.config.get("pause_between_messages", 1.0))
                    await asyncio.sleep(pause)

        ok_count = sum(1 for v in results.values() if v)
        self.logger.info("Цикл рассылки завершён: успешно %d из %d.", ok_count, len(self.chat_ids))
        return results

    async def disconnect_all(self):
        for acc in account_pool.accounts:
            await acc.disconnect()
