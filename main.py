#!/usr/bin/env python3
"""
Telegram Broadcast Bot — модульная система с режимом Stealth.
Отправляет сообщения (и медиа) в несколько чатов с защитой от банов.

Запуск: python main.py
"""

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path


def load_env_file(path=".env"):
    """Простая загрузка переменных из .env (если файл есть)."""
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())
    except Exception as e:
        logging.warning("Не удалось загрузить .env: %s", e)


# Загружаем .env до импорта остальных модулей, чтобы токены брались из окружения
load_env_file()

from config_loader import load_config, setup_logging  # noqa: E402
from token_manager import token_manager as tm  # noqa: E402
from broadcast_engine import BroadcastEngine  # noqa: E402

# Останавливаемся, если критичных зависимостей нет
try:
    from telegram import Bot  # noqa: F401
except ImportError as exc:
    print(f"Критическая ошибка: не установлен python-telegram-bot ({exc})")
    sys.exit(1)


setup_logging()
logger = logging.getLogger("broadcast_bot")

PID_FILE = "bot_running.pid"
STOP_EVENT = asyncio.Event()


def write_pid(pid):
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(pid))
    except Exception as e:
        logger.warning("Не удалось записать PID-файл: %s", e)


def remove_pid():
    try:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
    except Exception as e:
        logger.warning("Не удалось удалить PID-файл: %s", e)


def handle_signal():
    logger.info("Получен сигнал остановки, завершаем работу корректно...")
    STOP_EVENT.set()


async def main_async():
    logger.info("=" * 50)
    logger.info("Запуск Telegram Broadcast Bot v2.0 (Усиленная защита)")
    logger.info("=" * 50)

    pid = os.getpid()
    write_pid(pid)

    # Регистрация сигналов для корректного завершения
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_signal)
        except NotImplementedError:
            # Windows не всегда поддерживает add_signal_handler
            pass

    try:
        config = load_config()
        if not config:
            raise RuntimeError("Не удалось загрузить конфигурацию!")

        chat_ids = config.get("chat_ids", [])
        if not chat_ids:
            logger.warning("В конфигурации нет chat_ids — ничего не отправлять. Добавьте ID в config.json.")
            return

        message = config.get("main_message", "Привет!")
        media_path = config.get("media_path", "./content/")
        media_filename = config.get("media_filename", None)
        interval_hours = float(config.get("interval_hours", 3))

        # failure_states берём из token_manager (персистентное состояние)
        failure_states = dict(tm.failure_states)
        engine = BroadcastEngine(tm, config, chat_ids, failure_states)

        logger.info(
            "Конфигурация загружена: чаты=%d, интервал=%.1f ч, stealth=%s, медиа=%s",
            len(chat_ids), interval_hours, config.get("stealth_mode", False),
            media_filename or "нет",
        )

        while not STOP_EVENT.is_set():
            logger.info("Начинаем цикл рассылки (%d чатов)...", len(chat_ids))
            results = await engine.broadcast_all(
                message,
                media_path=media_path,
                media_filename=media_filename,
            )

            ok_count = sum(1 for v in results.values() if v)
            logger.info("Цикл завершён: успешно %d из %d.", ok_count, len(chat_ids))

            if STOP_EVENT.is_set():
                break

            # Ждём следующий цикл с учетом stealth-вариации
            wait_seconds = interval_hours * 3600
            if config.get("stealth_mode"):
                import random
                jitter = random.randint(-60, 300)  # ±1–5 минут
                wait_seconds = max(60, wait_seconds + jitter)

            logger.info("Следующая рассылка через %.1f минут...", wait_seconds / 60)

            # Спим небольшими порциями, чтобы корректно реагировать на SIGINT/SIGTERM
            slept = 0
            step = 5
            while slept < wait_seconds and not STOP_EVENT.is_set():
                await asyncio.sleep(min(step, wait_seconds - slept))
                slept += step

    except asyncio.CancelledError:
        logger.info("Основная задача отменена.")
    except Exception as e:
        logger.exception("Критическая ошибка при запуске бота: %s", e)
    finally:
        remove_pid()
        logger.info("PID-файл очищен. Бот остановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем.")
        remove_pid()
