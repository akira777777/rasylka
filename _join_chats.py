"""Целевое вступление owner_session в чаты (решение оператора 2026-12-30).

Запуск: python _join_chats.py
Чаты и паузы — ниже; FloodWait уважается, повтор не автоматический.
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
from telethon.errors import (
    FloodWaitError, UserAlreadyParticipantError, RPCError, UnauthorizedError,
)

# (username, чат) — только супергруппы/чаты, где участник может писать после согласования
TARGETS = [
    ("kuce_beograd", "Пёсики и котики в Белграде"),
    ("dogsns", "Собачники Нови-Сада"),
    ("KoshatnikiNoviSad", "Košatniki Novi Sad"),
    ("lostanimals_serbia", "Потерянные и найденные животные"),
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
    for username, title in TARGETS:
        handle = "@" + username
        try:
            entity = await client.get_entity(handle)
            await client(functions_channels_join(entity))
            results[handle] = "joined"
            print(f"OK  {title} ({handle}): вступил")
        except UserAlreadyParticipantError:
            results[handle] = "already"
            print(f"OK  {title} ({handle}): уже состоит")
        except FloodWaitError as e:
            results[handle] = f"flood_wait_{e.seconds}"
            print(f"!!  {title}: FLOOD_WAIT_{e.seconds} — пропуск, повтори позже вручную")
        except UnauthorizedError as e:
            results[handle] = f"unauthorized_{type(e).__name__}"
            print(f"XX  {title}: проблема сессии {type(e).__name__} — остановка")
            break
        except RPCError as e:
            results[handle] = f"rpc_{type(e).__name__}"
            print(f"XX  {title}: {type(e).__name__}: {str(e)[:100]}")
        await asyncio.sleep(random.uniform(8, 20))  # бережная пауза между вступлениями

    await client.disconnect()
    print("\nИтог:", results)


def functions_channels_join(entity):
    from telethon.tl.functions.channels import JoinChannelRequest
    return JoinChannelRequest(entity)


asyncio.run(main())