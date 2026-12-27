import asyncio
import logging
import os
from pathlib import Path

from telegram import Bot
from telegram.error import RetryAfter, TelegramError


class BroadcastEngine:
    """Осуществляет отправки сообщений в Telegram с режимом Stealth и ротацией токенов."""

    def __init__(self, token_manager, config, chat_ids, initial_failure_states=None):
        self.tm = token_manager
        self.config = config
        self.chat_ids = list(chat_ids)
        self.failure_states = initial_failure_states if initial_failure_states is not None else {}
        self.bots = {}  # token -> Bot instance (кэш, чтобы не пересоздавать)
        self.logger = logging.getLogger(__name__)
        self.logger.info("Движок рассылки инициализирован для %d чатов.", len(self.chat_ids))

    def _get_bot(self, token):
        """Возвращает (создавая при необходимости) объект Bot для данного токена."""
        if token not in self.bots:
            self.bots[token] = Bot(token=token)
            self.logger.debug("Создан новый экземпляр Bot для токена %s...", token[:8])
        return self.bots[token]

    async def send_with_stealth(self, chat_id, message, media_path=None, media_filename=None):
        """
        Отправляет сообщение (или медиа + подпись) в чат с stealth-паузой и ротацией токена
        при получении блокировки (403) или лимита запросов (429).
        """
        max_retries = int(self.config.get("max_retries", 3))
        attempt = 0

        while attempt < max_retries:
            attempt += 1

            # 1. Получаем текущий активный токен и следующий индекс для этого чата
            current_token, next_index = self.tm.get_token_for_chat(chat_id, self.failure_states)

            if not current_token:
                self.logger.error("Невозможно отправить в %s: все токены исчерпаны.", chat_id)
                return False

            # 2. Получаем бота для этого токена
            try:
                bot = self._get_bot(current_token)
            except Exception as e:
                self.logger.error("Ошибка создания бота для чата %s: %s", chat_id, e)
                return False

            # 3. Stealth-пауза перед отправкой
            if self.config.get("stealth_mode"):
                pause = float(self.config.get("pause_between_messages", 1.0))
                self.logger.debug("Stealth-пауза %.1f сек перед отправкой в %s", pause, chat_id)
                await asyncio.sleep(pause)

            # 4. Пытаемся отправить
            try:
                if media_path and media_filename:
                    file_path = Path(media_path) / media_filename
                    if file_path.exists():
                        with open(file_path, "rb") as photo:
                            await bot.send_photo(chat_id=chat_id, photo=photo, caption=message)
                    else:
                        self.logger.warning("Медиафайл %s не найден, отправляю только текст.", file_path)
                        await bot.send_message(chat_id=chat_id, text=message)
                else:
                    await bot.send_message(chat_id=chat_id, text=message)

                self.logger.info("Сообщение успешно отправлено в чат %s", chat_id)
                # Успех — сохраняем текущий индекс (токен рабочий)
                self.tm.save_failure_state(chat_id, next_index - 1)
                return True

            except RetryAfter as e:
                # 429 FloodControl — нужно подождать e.retry_after секунд
                wait = getattr(e, "retry_after", 60)
                self.logger.warning(
                    "FloodLimit (429) для чата %s. Ждём %d сек перед повторной попыткой (%d/%d)...",
                    chat_id, wait, attempt, max_retries,
                )
                await asyncio.sleep(wait)
                # Rotate token after flood limit
                self.tm.save_failure_state(chat_id, next_index)
                continue

            except TelegramError as e:
                is_block = getattr(e, "error_code", None) in (403, 429)
                if is_block:
                    self.logger.warning(
                        "API-блокировка (%s) для чата %s. Ротация токена...", e.error_code, chat_id
                    )
                    self.tm.save_failure_state(chat_id, next_index)
                    continue
                else:
                    self.logger.warning(
                        "Временная ошибка Telegram (%s) для чата %s: %s. Токен не меняем.",
                        type(e).__name__, chat_id, e,
                    )
                    return False

            except Exception as e:
                self.logger.error("Неожиданная ошибка при отправке в %s: %s", chat_id, e)
                return False

        self.logger.error("Все %d попыток отправки в %s исчерпаны.", max_retries, chat_id)
        return False

    async def broadcast_all(self, message, media_path=None, media_filename=None):
        """Последовательная рассылка во все чаты с stealth-задержками между ними."""
        results = {}
        for chat_id in self.chat_ids:
            success = await self.send_with_stealth(
                chat_id, message, media_path=media_path, media_filename=media_filename
            )
            results[chat_id] = success
            # Небольшая пауза между чатами (stealth)
            if self.config.get("stealth_mode"):
                pause = float(self.config.get("pause_between_messages", 1.0))
                await asyncio.sleep(pause)
        return results
