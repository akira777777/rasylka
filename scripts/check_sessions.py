"""Разовая проверка: какие сессии в sessions/ ещё авторизованы (только статус, без секретов)."""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=ROOT / ".env")
except ImportError:
    pass

from telethon import TelegramClient

API_ID = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
API_HASH = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""


async def main():
    if not API_ID or not API_HASH:
        print("API_ID/API_HASH не заданы")
        return
    results = {}
    for sf in sorted((ROOT / "sessions").glob("*.session")):
        name = sf.stem
        try:
            client = TelegramClient(str(sf.with_suffix("")), API_ID, API_HASH)
            await client.connect()
            auth = await client.is_user_authorized()
            who = None
            if auth:
                me = await client.get_me()
                who = getattr(me, "username", None) or getattr(me, "id", None)
            await client.disconnect()
            results[name] = ("AUTH" if auth else "NO-AUTH", who)
        except Exception as e:
            results[name] = ("ERROR", type(e).__name__)
        print(f"{name}: {results[name][0]} {results[name][1] or ''}")


asyncio.run(main())