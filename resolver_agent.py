import asyncio
import json
import os
import logging

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from telethon import TelegramClient, utils
from config_loader import resolve_session_path

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("resolver_agent")

# API_ID и API_HASH берутся из переменных окружения (не коммитим в код!)
API_ID = int(os.getenv("API_ID") or os.getenv("TELETHON_API_ID") or "0")
API_HASH = os.getenv("API_HASH") or os.getenv("TELETHON_API_HASH") or ""

# Список юзернеймов для поиска (можно дополнить через переменную окружения TELETHON_USERNAMES)
_default_usernames = [
    "@petsittingbelgrade",
    "@petsittingnovisad",
    "@petsittinginbelgrade",
    "@KoshatnikiNoviSad",
    "@pawosaurr",
    "@lapki_ns",
    "@hotel4dogs",
    "@lostanimals_serbia",
    "@DajLapuBelgrad",
    "@mackapas",
    "@teremok_rs",
]
USERNAMES = [
    u.strip() for u in os.getenv("TELETHON_USERNAMES", ",".join(_default_usernames)).split(",") if u.strip()
]


async def resolve_usernames(usernames):
    """Резолвит список юзернеймов в числовые ID."""
    if not API_ID or not API_HASH:
        logger.error("TELETHON_API_ID и TELETHON_API_HASH не заданы в переменных окружения.")
        return {}

    session_path = resolve_session_path()
    client = TelegramClient(session_path, API_ID, API_HASH)
    logger.info("--- Начинаем резолвинг %d чатов (сессия: %s) ---", len(usernames), session_path)
    resolved_ids = {}

    try:
        await client.start()
        logger.info("✅ Клиент Telethon подключён.")

        for username in usernames:
            try:
                entity = await client.get_entity(username)
                chat_id = utils.get_peer_id(entity)
                resolved_ids[username] = chat_id
                logger.info("✅ Найден: %s -> ID: %s", username, chat_id)
            except Exception as e:
                logger.warning("❌ Не удалось резолвить %s: %s", username, e)

    except Exception as e:
        logger.error("🚨 Критическая ошибка подключения к Telegram API: %s", e)
    finally:
        await client.disconnect()
        logger.info("--- Клиент Telethon отключён ---")

    return resolved_ids


def save_resolved_ids_to_config(resolved_ids, config_path="config.json"):
    """УСТАРЕЛО: сохранение ID прямо в config.json запрещено.

    Резолв юзернеймов (ссылок, предоставленных оператором) сохраняет их как
    КАНДИДАТОВ с основанием «ссылка оператора». Отправка — только через
    утверждённую кампанию с разрешением администратора.
    """
    if not resolved_ids:
        return 0

    from store import PipelineStore

    store = PipelineStore()
    chats = [
        {"chat_id": chat_id, "title": username.lstrip("@"), "username": username.lstrip("@")}
        for username, chat_id in resolved_ids.items()
    ]
    added = store.add_candidates(chats, source="operator-links",
                                 relevance_basis="юзернейм предоставлен оператором")
    return len(added)


async def main():
    results = await resolve_usernames(USERNAMES)

    print("\n=======================================")
    print("✅ ИТОГОВЫЕ ID ДЛЯ КАНДИДАТОВ (data/candidates.json):")
    print("=======================================")
    for username, chat_id in results.items():
        print(f"  {username}: {chat_id}")
    print("=======================================")

    added = save_resolved_ids_to_config(results)
    if added:
        logger.info("Добавлено %d новых кандидатов в data/candidates.json.", added)
    elif results:
        logger.info("Все найденные ID уже присутствуют среди кандидатов.")


if __name__ == "__main__":
    asyncio.run(main())
