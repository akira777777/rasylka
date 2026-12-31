"""Импорт ссылок оператора («Собаки в Сербии · 58 ссылок», Telegram-часть).

Резолвит юзернеймы через указанную сессию (по умолчанию master_session / tg_session)
и сохраняет КАНДИДАТОВ с источником, гео, темой и известными правилами публикаций из PDF.
В очередь ничего не ставит.

Запуск: python scripts/import_operator_links.py [session_name]
"""
import asyncio
import json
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
from store import PipelineStore

SOURCE = "оператор: PDF «Собаки в Сербии · 58 ссылок» (2026-12-22)"

# (username, название, тема, гео, правила публикаций из PDF)
LINKS = [
    ("kuce_beograd", "Пёсики и котики в Белграде", "владельцы и передержка", "Белград",
     "Чат ~12.7 тыс. Рекламу согласуют @makedonskaja и @krupieshka; вопросы о кинологах/ситтерах — @slonski"),
    ("dogsns", "Собачники Нови-Сада", "владельцы и передержка", "Нови-Сад",
     "Чат взаимопомощи ~2 тыс. Согласование рекламы у @StaffyLover"),
    ("petsittingbelgrade", "Pet Sitting in Belgrade", "владельцы и передержка", "Белград",
     "Канал ~3.2 тыс. Владельцы и ситтеры, русский и английский"),
    ("petsittingnovisad", "Pet Sitting in Novi Sad", "владельцы и передержка", "Нови-Сад",
     "Канал ~670. Поиск передержки на русском и английском"),
    ("petsittinginbelgrade", "Chat · Pet Sitting in Belgrade", "владельцы и передержка", "Белград",
     "Малый чат ~13 участников; приоритет ниже канала"),
    ("KoshatnikiNoviSad", "Košatniki Novi Sad", "владельцы и передержка (кошки)", "Нови-Сад",
     "Чат ~1.65 тыс.; только направление по кошкам"),
    ("pawosaurr", "PAWOSAURR", "специалисты и сервисы", "Белград",
     "Канал специалиста по поведению; активность не подтверждена"),
    ("lapki_ns", "Передержка в Нови-Саде", "специалисты и сервисы", "Нови-Сад",
     "Тип и активность не подтверждены"),
    ("PetSittinginSerbia_bot", "Pet Sitting in Serbia", "специалисты и сервисы", "Сербия",
     "БОТ — не площадка для публикаций"),
    ("hotel4dogs", "Hotel4Dogs", "специалисты и сервисы", "Белград",
     "Контакт отеля; для изучения предложения конкурента"),
    ("lostanimals_serbia", "Потерянные и найденные животные", "помощь животным", "Сербия",
     "Чат поиска пропавших ~370 участников"),
    ("DajLapuBelgrad", "Дай лапу, Белград!", "помощь животным", "Белград",
     "Канал помощи вещами и кормом ~865 подписчиков"),
    ("mackapas", "MačkaPas", "помощь животным", "Сербия",
     "Канал анкет кошек и собак, которым ищут дом"),
    ("teremok_rs", "Теремок", "помощь животным", "Сербия",
     "Помощь приютам; активность не подтверждена"),
]


async def main():
    default_session = "tg_session"
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        default_session = cfg.get("master_session", default_session)
    except Exception:
        pass
    session_name = sys.argv[1] if len(sys.argv) > 1 else default_session
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    client = TelegramClient(str(ROOT / "sessions" / session_name), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print(f"{session_name} не авторизован")
        return

    store = PipelineStore()

    # Чистим предыдущий импорт из этого же источника (идемпотентный перезапуск)
    with store._locks["candidates"]:
        raw = [d for d in store._read("candidates") if d.get("source") != SOURCE]
        store._write("candidates", raw)

    resolved, failed = [], []
    for username, title, topic, geo, rules in LINKS:
        handle = username if username.startswith("@") else "@" + username
        try:
            entity = await client.get_entity(handle)
            cid = entity.id
            is_channel = bool(getattr(entity, "broadcast", False)) or bool(getattr(entity, "megagroup", False))
            # Каналы и супергруппы имеют полный ID вида -(10^12 + id)
            if is_channel and cid > 0:
                cid = -(1000000000000 + cid)
            members = getattr(entity, "participants_count", None) or getattr(entity, "members_count", None) or 0
            resolved.append({
                "chat_id": cid,
                "title": title,
                "username": username.lstrip("@"),
                "is_channel": getattr(entity, "broadcast", False),
                "members": int(members or 0),
                "relevance_basis": f"{topic}; гео: {geo}",
                "publication_rules": rules,
            })
            print(f"OK  {handle} -> {cid} ({'канал' if is_channel else 'чат/группа'}, {members})")
        except Exception as e:
            failed.append((handle, type(e).__name__))
            print(f"ERR {handle}: {type(e).__name__}")
        await asyncio.sleep(1.5)

    await client.disconnect()
    added = store.add_candidates(resolved, source=SOURCE)
    print(f"\nИтого: зарезолвлено {len(resolved)}/{len(LINKS)}, новых кандидатов: {len(added)}")
    if failed:
        print("Не зарезолвлено:", failed)


asyncio.run(main())