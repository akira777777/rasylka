"""
Read-only проверка выживаемости отправленных сообщений через мастер-сессию (наблюдатель).

Пример:
  python scripts/verify_posts.py                 # проверить последние task_sent из data/results.jsonl
  python scripts/verify_posts.py --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from telethon import TelegramClient


def load_sent_events(limit: int) -> list[dict]:
    results_path = ROOT / "data" / "results.jsonl"
    if not results_path.exists():
        return []
    events: list[dict] = []
    with results_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("event") == "task_sent" and ev.get("chat_id") and ev.get("message_id"):
                events.append(ev)
    return events[-limit:]


async def verify(session_name: str, events: list[dict]) -> int:
    api_id = int(os.getenv("TELETHON_API_ID", "0") or 0)
    api_hash = os.getenv("TELETHON_API_HASH", "")
    if not api_id or not api_hash:
        print("Ошибка: TELETHON_API_ID/TELETHON_API_HASH не заданы")
        return 1
    session_path = ROOT / "sessions" / session_name
    client = TelegramClient(str(session_path), api_id, api_hash)
    await client.connect()
    alive = 0
    deleted = 0
    errors = 0
    try:
        for ev in events:
            cid = int(ev["chat_id"])
            mid = int(ev["message_id"])
            acc = ev.get("account", "?")
            try:
                msg = await client.get_messages(cid, ids=mid)
                if msg is None:
                    deleted += 1
                    print(f"DELETED | chat={cid} mid={mid} account={acc}")
                else:
                    alive += 1
                    print(f"EXISTS  | chat={cid} mid={mid} account={acc} media={bool(msg.media)}")
            except Exception as e:
                errors += 1
                print(f"ERROR   | chat={cid} mid={mid} account={acc} {type(e).__name__}: {e}")
    finally:
        await client.disconnect()
    print(f"--- Итого: EXISTS={alive}, DELETED={deleted}, ERROR={errors} ---")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка выживаемости постов через мастер-наблюдатель")
    parser.add_argument("--session", default="tg_session", help="имя мастер-сессии в sessions/")
    parser.add_argument("--limit", type=int, default=20, help="сколько последних task_sent проверить")
    args = parser.parse_args()
    events = load_sent_events(args.limit)
    if not events:
        print("Нет записей task_sent с message_id в data/results.jsonl")
        return 0
    return asyncio.run(verify(args.session, events))


if __name__ == "__main__":
    raise SystemExit(main())
