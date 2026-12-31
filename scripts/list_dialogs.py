"""Список диалогов сессии (только id/название, без содержимого): python scripts/list_dialogs.py <session>"""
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
    session = sys.argv[1] if len(sys.argv) > 1 else "owner_session"
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    client = TelegramClient(str(ROOT / "sessions" / session), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print("NO-AUTH")
        return
    n = 0
    async for d in client.iter_dialogs(limit=30):
        etype = type(d.entity).__name__
        print(f"{d.id} | {etype} | {(d.title or '')[:40]} | @{getattr(d.entity, 'username', None) or ''}")
        n += 1
    print(f"total: {n}")
    await client.disconnect()


asyncio.run(main())