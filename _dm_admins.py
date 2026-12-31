"""Согласование рекламы с администраторами чатов (решение оператора 2026-12-30).

Отправляет от owner_session личные сообщения админам с флаером.
Запуск: python _dm_admins.py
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
from telethon.errors import RPCError, UnauthorizedError, FloodWaitError

MESSAGE = (
    "Здравствуйте! Я кинологом-инструктором, работаю в Белграде и Нови-Саде "
    "(авторская программа: дрессировка собак + разведение собак-спортсменов). "
    "Хочу разместить информацию о программе в чате и согласовать рекламу. "
    "Подскажите, пожалуйста, у кого согласовываются рекламные посты, "
    "какие условия и формат? Флаер прикрепляю."
)

ADMINS = [
    ("makedonskaja", "Пёсики и котики в Белграде"),
    ("krupieshka", "Пёсики и котики в Белграде"),
    ("StaffyLover", "Собачники Нови-Сада"),
]

MEDIA = Path("content") / "promo_dogsport.jpg"


async def main():
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    client = TelegramClient(str(Path("sessions") / "owner_session"), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print("owner_session не авторизован")
        return

    results = {}
    for username, chat_name in ADMINS:
        handle = "@" + username
        try:
            entity = await client.get_entity(handle)
            msg = await client.send_message(entity, MESSAGE, file=str(MEDIA) if MEDIA.exists() else None)
            results[handle] = f"sent (msg_id={getattr(msg, 'id', '?')})"
            print(f"OK  {handle} ({chat_name}): отправлено")
        except FloodWaitError as e:
            results[handle] = f"flood_wait_{e.seconds}"
            print(f"!!  {handle}: FLOOD_WAIT_{e.seconds} — повторить позже")
        except RPCError as e:
            results[handle] = f"rpc_{type(e).__name__}"
            print(f"XX  {handle}: {type(e).__name__}: {str(e)[:120]}")
        except UnauthorizedError as e:
            results[handle] = "unauthorized"
            print(f"XX  {handle}: проблема сессии — остановка")
            break
        await asyncio.sleep(random.uniform(15, 30))

    await client.disconnect()
    print("\nИтог:", results)


asyncio.run(main())