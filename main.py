#!/usr/bin/env python3
"""
Telegram Broadcast Bot v4.0 — мультиаккаунтная система на Telethon (.session файлы).
Отправляет сообщения и медиа в несколько чатов с защитой от банов и ротацией аккаунтов.

Запуск: python main.py
"""

import asyncio
import logging
import os
import random
import signal
import sys
from pathlib import Path


def load_env_file(path=".env"):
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


load_env_file()

from config_loader import load_config, setup_logging  # noqa: E402
from account_manager import account_pool  # noqa: E402
from broadcast_engine import BroadcastEngine  # noqa: E402

try:
    from telethon import TelegramClient  # noqa: F401
except ImportError as exc:
    print(f"Критическая ошибка: не установлен telethon ({exc})")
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


def load_sessions_into_pool(config):
    """Загружает .session файлы в пул аккаунтов."""
    sessions_dir = config.get("sessions_dir", ".")
    session_pattern = config.get("session_pattern", "*.session")

    # Авто-поиск всех .session в папке
    account_pool.discover_sessions(pattern=session_pattern)

    # Явные аккаунты из конфига
    for acc in config.get("accounts", []):
        session_name = acc.get("session_name", "").strip()
        session_file = acc.get("session_file", "").strip()
        name = acc.get("name", session_name)
        daily_limit = int(acc.get("daily_limit", 30))
        if session_name and session_file:
            account_pool.add_account(session_name, session_file, name=name, daily_limit=daily_limit)

    logger.info("В пул загружено аккаунтов: %d", len(account_pool.accounts))


async def main_async():
    logger.info("=" * 50)
    logger.info("Запуск Telegram Broadcast Bot v4.0 (Multi-Account Telethon)")
    logger.info("=" * 50)

    pid = os.getpid()
    write_pid(pid)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_signal)
        except NotImplementedError:
            pass

    try:
        config = load_config()
        if not config:
            raise RuntimeError("Не удалось загрузить конфигурацию!")

        load_sessions_into_pool(config)
        if len(account_pool.accounts) == 0:
            logger.error("Нет ни одного аккаунта (.session) для рассылки!")
            return

        chat_ids = config.get("chat_ids", [])
        if not chat_ids:
            logger.warning("В конфигурации нет chat_ids — ничего не отправлять.")
            return

        message = config.get("main_message", "Привет!")
        media_path = config.get("media_path", "./content/")
        media_filename = config.get("media_filename", None)
        interval_hours = float(config.get("interval_hours", 3))

        engine = BroadcastEngine(config, chat_ids)

        logger.info(
            "Конфигурация: чаты=%d, интервал=%.1f ч, stealth=%s, аккаунты=%d, медиа=%s",
            len(chat_ids), interval_hours, config.get("stealth_mode", False),
            len(account_pool.accounts), media_filename or "нет",
        )

        while not STOP_EVENT.is_set():
            logger.info("Начинаем цикл рассылки (%d чатов, %d аккаунтов)...",
                        len(chat_ids), len(account_pool.accounts))
            results = await engine.broadcast_all(
                message,
                media_path=media_path,
                media_filename=media_filename,
            )

            ok_count = sum(1 for v in results.values() if v)
            logger.info("Цикл завершён: успешно %d из %d.", ok_count, len(chat_ids))

            for s in account_pool.get_stats():
                logger.debug(
                    "Аккаунт %s: активен=%s, отправлено=%d/%d, ошибок=%d",
                    s["name"], s["is_active"], s["daily_sent"], s["daily_limit"], s["failure_count"],
                )

            if STOP_EVENT.is_set():
                break

            wait_seconds = interval_hours * 3600
            if config.get("stealth_mode"):
                jitter = random.randint(-60, 300)
                wait_seconds = max(60, wait_seconds + jitter)

            logger.info("Следующая рассылка через %.1f минут...", wait_seconds / 60)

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
        try:
            await engine.disconnect_all()
        except Exception:
            pass
        remove_pid()
        logger.info("PID-файл очищен. Бот остановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем.")
        remove_pid()
