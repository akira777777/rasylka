"""Проверка: (1) живы ли ключи сессий на сервере, (2) состоит ли аккаунт в чатах config.json.

Запуск: python scripts/check_memberships.py [session...]
Без аргументов — все сессии из sessions/ (кроме damaged/).
"""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=ROOT / ".env")
except ImportError:
    pass

from telethon import TelegramClient, functions
from telethon.errors import (
    UnauthorizedError, UserNotParticipantError, FloodWaitError, RPCError,
)

_CONFIG = json.load(open(ROOT / "config.json", encoding="utf-8"))
MASTER_SESSION = _CONFIG.get("master_session", "tg_session")
CHAT_IDS = [c for c in _CONFIG.get("chat_ids", []) if c < 0]  # только группы/каналы (-100...)


async def probe_and_check(name: str, deep: bool):
    client = TelegramClient(str(ROOT / "sessions" / name), API_ID, API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            print(f"{name}: NO-AUTH (сессия не авторизована)")
            return
        try:
            await client(functions.messages.GetDialogsRequest(offset_date=None, offset_id=0,
                                                              offset_peer="me", limit=1,
                                                              hash=0))
        except UnauthorizedError:
            print(f"{name}: DEAD-KEY (ключ отозван сервером, членство недоступно)")
            return
        except FloodWaitError as e:
            print(f"{name}: FLOOD_WAIT_{e.seconds}")
            return
        me = await client.get_me()
        if not deep:
            print(f"{name}: ALIVE (id={getattr(me, 'id', '?')})")
            return
        # Глубокая проверка: членство в чатах config.json
        in_chat, not_in, err = [], [], []
        for cid in CHAT_IDS:
            try:
                entity = await client.get_entity(cid)
            except Exception:
                err.append((cid, "недоступен/не найден"))
                continue
            try:
                await client(functions.channels.GetParticipantRequest(
                    channel=entity, participant="me"))
                in_chat.append(cid)
            except UserNotParticipantError:
                not_in.append(cid)
            except RPCError as e:
                err.append((cid, type(e).__name__))
            await asyncio.sleep(1)
        print(f"{name}: ALIVE id={getattr(me, 'id', '?')} | в чатах config: {len(in_chat)}/{len(CHAT_IDS)}")
        print(f"  состоит: {in_chat}")
        print(f"  НЕ состоит: {not_in}")
        if err:
            print(f"  ошибки: {err}")
    finally:
        await client.disconnect()


API_ID = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
API_HASH = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""


async def main():
    if not API_ID or not API_HASH:
        print("API_ID/API_HASH не заданы")
        return
    names = sys.argv[1:] or [sf.stem for sf in sorted((ROOT / "sessions").glob("*.session"))]
    for name in names:
        deep = name in (MASTER_SESSION,) or (len(names) == 1)
        await probe_and_check(name, deep)


asyncio.run(main())