"""Проверка: (1) живы ли ключи сессий на сервере, (2) состоит ли аккаунт в чатах config.json.

Использует прокси и device_profile из AccountRecord / account_manager и сохраняет
матрицу membership в PipelineStore (и опционально в Supabase).

Запуск:
  python scripts/check_memberships.py [session...]
  python scripts/check_memberships.py --all-deep --push-supabase
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=ROOT / ".env")
except ImportError:
    pass

from telethon import TelegramClient, functions
from telethon.errors import FloodWaitError, UnauthorizedError

from account_manager import get_device_profile, parse_proxy
from membership_manager import check_membership
from store import PipelineStore
from supabase_sync import SupabaseAccountSync

_CONFIG = json.load(open(ROOT / "config.json", encoding="utf-8"))
MASTER_SESSION = _CONFIG.get("master_session", "tg_session")
CHAT_IDS = [c for c in _CONFIG.get("chat_ids", []) if c < 0]

API_ID = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
API_HASH = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""


async def probe_and_check(name: str, deep: bool, store: PipelineStore):
    rec = store.get_account(name)
    profile = get_device_profile(name, rec)
    proxy_cfg = parse_proxy(rec.proxy) if rec is not None else None
    kwargs = {
        "device_model": profile["device_model"],
        "system_version": profile["system_version"],
        "app_version": profile["app_version"],
        "lang_code": profile.get("lang_code", "en"),
        "system_lang_code": profile.get("system_lang_code", "en-US"),
    }
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg

    client = TelegramClient(str(ROOT / "sessions" / name), API_ID, API_HASH, **kwargs)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            print(f"{name}: NO-AUTH (сессия не авторизована)")
            return
        try:
            await client(functions.messages.GetDialogsRequest(
                offset_date=None, offset_id=0, offset_peer="me", limit=1, hash=0,
            ))
        except UnauthorizedError:
            print(f"{name}: DEAD-KEY (ключ отозван сервером, членство недоступно)")
            return
        except FloodWaitError as e:
            print(f"{name}: FLOOD_WAIT_{e.seconds}")
            return
        me = await client.get_me()
        if not deep:
            print(f"{name}: ALIVE (id={getattr(me, 'id', '?')}, device={profile['device_model']})")
            return

        in_chat, not_in, other = [], [], []
        for cid in CHAT_IDS:
            m = await check_membership(client, store, cid, name)
            if m.status == "member":
                in_chat.append(cid)
            elif m.status == "not_member":
                not_in.append(cid)
            else:
                other.append((cid, m.status, m.last_error))
            await asyncio.sleep(1)

        print(f"{name}: ALIVE id={getattr(me, 'id', '?')} | в чатах config: {len(in_chat)}/{len(CHAT_IDS)}")
        print(f"  состоит: {in_chat}")
        print(f"  НЕ состоит: {not_in}")
        if other:
            print(f"  прочее: {other}")
    finally:
        await client.disconnect()


async def main():
    parser = argparse.ArgumentParser(description="Проверка живости сессий и членства в чатах")
    parser.add_argument("sessions", nargs="*", help="Имена сессий (по умолчанию все из sessions/)")
    parser.add_argument("--all-deep", action="store_true", help="Глубоко проверять членство всех воркеров")
    parser.add_argument("--push-supabase", action="store_true", help="Выгрузить матрицу в Supabase")
    args = parser.parse_args()

    if not API_ID or not API_HASH:
        print("API_ID/API_HASH не заданы")
        return

    store = PipelineStore(data_dir=str(ROOT / "data"))
    names = args.sessions or [sf.stem for sf in sorted((ROOT / "sessions").glob("*.session"))]
    for name in names:
        deep = args.all_deep or (name == MASTER_SESSION) or (len(names) == 1)
        await probe_and_check(name, deep, store)

    if args.push_supabase:
        sb = SupabaseAccountSync()
        if sb.is_configured:
            pushed = sb.push_memberships(store)
            print(f"Выгружено записей membership в Supabase: {pushed}")
        else:
            print("Supabase не настроен — пропуск --push-supabase")


if __name__ == "__main__":
    asyncio.run(main())
