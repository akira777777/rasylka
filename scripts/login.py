"""Интерактивная авторизация новой сессии: python scripts/login.py <session_name> <phone>.

Код подтверждения вводится в терминале процесса. Сессия сохраняется в sessions/.
"""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=ROOT / ".env")
except ImportError:
    pass

from telethon import TelegramClient


async def main():
    session = sys.argv[1]
    phone = sys.argv[2]
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    if not api_id or not api_hash:
        print("LOGIN_FAIL: TELETHON_API_ID/API_HASH не заданы")
        return
    client = TelegramClient(str(ROOT / "sessions" / session), api_id, api_hash)
    await client.start(phone=lambda: phone)
    me = await client.get_me()
    print("LOGIN_OK", getattr(me, "id", None), getattr(me, "username", None) or "")
    await client.disconnect()


asyncio.run(main())