#!/usr/bin/env python3
"""
Проверка .session файлов: показывает, какие аккаунты живы и с какими username/telephone.
Требует TELETHON_API_ID и TELETHON_API_HASH в .env
"""

import asyncio
import logging
import os
from pathlib import Path

from telethon import TelegramClient

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("check_sessions")


def load_env_file(path=".env"):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


async def check_session(session_path: Path, api_id: int, api_hash: str):
    session_name = session_path.stem
    client = TelegramClient(session_name, api_id, api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            logger.warning("%s — не авторизован (нужен код входа)", session_name)
            return False
        me = await client.get_me()
        logger.info(
            "%s — OK | %s | @%s | телефон: %s",
            session_name,
            me.id,
            me.username or "—",
            me.phone or "—",
        )
        return True
    except Exception as e:
        logger.error("%s — ошибка: %s", session_name, e)
        return False
    finally:
        await client.disconnect()


async def main():
    load_env_file()
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID", "0") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH", "") or ""

    if not api_id or not api_hash:
        logger.error("Укажи TELETHON_API_ID/TELETHON_API_HASH или API_ID/API_HASH в .env!")
        return

    sessions = list(Path(".").glob("*.session"))
    if not sessions:
        logger.warning(".session файлы не найдены в папке.")
        return

    logger.info("Найдено сессий: %d\n", len(sessions))
    for sf in sessions:
        await check_session(sf, api_id, api_hash)


if __name__ == "__main__":
    asyncio.run(main())
