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
        from dotenv import load_dotenv
        load_dotenv(dotenv_path=path, override=False)
        return
    except ImportError:
        pass
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                key, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                os.environ.setdefault(key.strip(), value)
    except Exception as e:
        logging.warning("Не удалось загрузить .env: %s", e)


load_env_file()

from config_loader import load_config, setup_logging  # noqa: E402
from account_manager import account_pool  # noqa: E402
from orchestrator import orchestrator  # noqa: E402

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


async def _pipeline_mode(live: bool):
    """Режим конвейера: воркер очереди с dry-run по умолчанию.

    Реальная отправка — только при BROADCAST_LIVE=1 (отдельная команда оператора).
    """
    from store import PipelineStore
    from sender import run_queue

    store = PipelineStore()
    logger.info("Режим конвейера. Отправка: %s", "LIVE (BROADCAST_LIVE=1)" if live else "DRY-RUN")

    async def client_provider(session_name: str):
        if not live:
            return None
        if not account_pool.accounts:
            load_sessions_into_pool(load_config())
        acc = next((a for a in account_pool.accounts if a.session_name == session_name), None)
        if acc is None:
            # Пул мог загрузиться из старого состояния — перечитываем sessions/
            account_pool.discover_sessions()
            acc = next((a for a in account_pool.accounts if a.session_name == session_name), None)
        if acc is None:
            logger.error("Аккаунт %s не найден в пуле — задание останется в очереди", session_name)
            return None
        await acc.connect()
        return acc.client

    try:
        while not STOP_EVENT.is_set():
            if store.is_halted():
                logger.warning("Аварийная остановка (HALT) — цикл приостановлен")
                await asyncio.sleep(30)
                continue
            try:
                config = load_config(strict=live)
            except Exception as e:
                logger.error("Ошибка загрузки config.json (%s) — live-цикл приостановлен (fail-closed)", e)
                await asyncio.sleep(30)
                continue
            if live and not config:
                logger.error("config.json пуст или отсутствует — live-цикл приостановлен (fail-closed)")
                await asyncio.sleep(30)
                continue
            anti_ban = config.get("anti_ban", {}) if isinstance(config, dict) else {}
            if live and not anti_ban:
                logger.error("В config.json отсутствует секция anti_ban — live-цикл приостановлен (fail-closed)")
                await asyncio.sleep(30)
                continue
            stealth_mode = bool(config.get("stealth_mode", False)) if isinstance(config, dict) else False
            pause = float(config.get("pause_between_messages", 60)) if live and isinstance(config, dict) else 0.0
            jitter = float(anti_ban.get("random_jitter_seconds", 45)) if (live and stealth_mode) else 0.0
            processed = await run_queue(
                store,
                client_provider,
                live=live,
                poll_seconds=5,
                inter_task_delay=pause,
                jitter_seconds=jitter,
                anti_ban=anti_ban,
                max_tasks=1000,
                stop_check=STOP_EVENT.is_set,
            )
            if processed:
                logger.info("За цикл обработано заданий: %d", processed)
            # Пауза между проходами очереди
            slept = 0
            while slept < 60 and not STOP_EVENT.is_set():
                await asyncio.sleep(5)
                slept += 5
    finally:
        if live:
            try:
                await orchestrator.disconnect_all()
            except Exception:
                pass


async def main_async():
    live = os.getenv("BROADCAST_LIVE", "").strip() == "1"
    legacy = ("--legacy" in sys.argv) or (os.getenv("BROADCAST_LEGACY", "").strip() == "1")
    logger.info("=" * 50)
    logger.info("Запуск Telegram Broadcast Bot v4.0 (Multi-Account Telethon)")
    mode_label = (
        "LIVE LEGACY (orchestrator)" if (live and legacy)
        else "LIVE (конвейер, BROADCAST_LIVE=1)" if live
        else "DRY-RUN (реальная отправка выключена)"
    )
    logger.info("Режим: %s", mode_label)
    logger.info("=" * 50)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_signal)
        except NotImplementedError:
            pass

    if not legacy:
        # Единый безопасный путь конвейера для dry-run и live (BROADCAST_LIVE=1).
        # Пишем PID, чтобы watchdog_enhanced.py не плодил дубликаты процессов.
        write_pid(os.getpid())
        try:
            await _pipeline_mode(live=live)
        finally:
            remove_pid()
            logger.info("PID-файл очищен. Бот остановлен.")
        return

    if not live:
        logger.warning("Флаг --legacy без BROADCAST_LIVE=1 игнорируется; запуск в DRY-RUN.")
        write_pid(os.getpid())
        try:
            await _pipeline_mode(live=False)
        finally:
            remove_pid()
            logger.info("PID-файл очищен. Бот остановлен.")
        return

    pid = os.getpid()
    write_pid(pid)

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

        logger.info(
            "Конфигурация: чаты=%d, интервал=%.1f ч, stealth=%s, аккаунты=%d, медиа=%s",
            len(chat_ids), interval_hours, config.get("stealth_mode", False),
            len(account_pool.accounts), media_filename or "нет",
        )

        while not STOP_EVENT.is_set():
            logger.info("Начинаем цикл рассылки (%d чатов, %d аккаунтов)...",
                        len(chat_ids), len(account_pool.accounts))
            ok_count = 0
            anti_ban = config.get("anti_ban", {})
            base_pause = float(config.get("pause_between_messages", 60))
            jitter_s = int(anti_ban.get("random_jitter_seconds", 45))
            stealth_mode = bool(config.get("stealth_mode", False))

            for idx, chat_id in enumerate(chat_ids):
                if STOP_EVENT.is_set():
                    break
                success = await orchestrator.send_to_chat(
                    chat_id, message,
                    media_path=media_path,
                    media_filename=media_filename,
                    max_retries=int(config.get("max_retries", 2)),
                )
                if success:
                    ok_count += 1

                # Пауза между сообщениями (кроме последнего чата в цикле)
                if idx + 1 < len(chat_ids) and not STOP_EVENT.is_set():
                    if base_pause > 0:
                        delay = (
                            max(1.0, base_pause + random.uniform(-jitter_s, jitter_s))
                            if stealth_mode
                            else base_pause
                        )
                        slept_msg = 0.0
                        while slept_msg < delay and not STOP_EVENT.is_set():
                            chunk = min(5.0, delay - slept_msg)
                            await asyncio.sleep(chunk)
                            slept_msg += chunk

            logger.info("Цикл завершён: успешно %d из %d.", ok_count, len(chat_ids))

            for s in account_pool.get_stats():
                master_mark = " [МАСТЕР]" if s.get("is_master") else ""
                logger.debug(
                    "Аккаунт %s%s: активен=%s, отправлено=%d/%d, ошибок=%d",
                    s["name"], master_mark, s["is_active"], s["daily_sent"],
                    s["daily_limit"], s["failure_count"],
                )

            if STOP_EVENT.is_set():
                break

            wait_seconds = interval_hours * 3600
            if stealth_mode:
                cycle_jitter = max(60, jitter_s)
                wait_seconds = max(60, wait_seconds + random.randint(-cycle_jitter, cycle_jitter * 2))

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
            await orchestrator.disconnect_all()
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
