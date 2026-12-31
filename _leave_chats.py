"""Выход owner_session из чатов, где публикация невозможна (решение оператора 2026-12-30).

Кошачий чат (только кошки) и волонтёрский чат поиска пропавших (реклама не allowed).
Запуск: python _leave_chats.py
"""
import asyncio
import os
import random
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from telethon import TelegramClient
from telethon.tl.functions.channels import LeaveChannelRequest
from telethon.errors import RPCError, UnauthorizedError, FloodWaitError

TARGETS = [
    ("KoshatnikiNoviSad", "Košatniki Novi Sad — только кошки, публикация не подходит"),
    ("lostanimals_serbia", "Потерянные и найденные животные — волонтёрский чат без рекламы"),
]


async def main():
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    client = TelegramClient(str(Path("sessions") / "owner_session"), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print("owner_session не авторизован")
        return

    results = {}
    for username, reason in TARGETS:
        handle = "@" + username
        try:
            entity = await client.get_entity(handle)
            await client(LeaveChannelRequest(entity))
            results[handle] = "left"
            print(f"OK  {handle}: вышел ({reason})")
        except RPCError as e:
            results[handle] = f"rpc_{type(e).__name__}"
            print(f"XX  {handle}: {type(e).__name__}: {str(e)[:100]}")
        except UnauthorizedError as e:
            results[handle] = f"unauthorized_{type(e).__name__}"
            print(f"XX  {handle}: проблема сессии {type(e).__name__} — остановка")
            break
        await asyncio.sleep(random.uniform(8, 20))

    await client.disconnect()
    print("\nИтог:", results)


asyncio.run(main())