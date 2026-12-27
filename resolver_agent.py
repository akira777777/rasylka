import asyncio
import os
import logging

from telethon import TelegramClient
from telethon.tl.types import Chat

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("resolver_agent")

# API_ID и API_HASH берутся из переменных окружения (не коммитим в код!)
API_ID = int(os.getenv("TELETHON_API_ID", "0") or "0")
API_HASH = os.getenv("TELETHON_API_HASH", "")

# Список юзернеймов для поиска (можно дополнить через переменную окружения TELETHON_USERNAMES)
_default_usernames = [
    "@petsittingbelgrade",
    "@petsittingnovisad",
    "@petsittinginbelgrade",
    "@KoshatnikiNoviSad",
    "@pawosaurr",
    "@lapki_ns",
    "@PetSittinginSerbia_bot",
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

    client = TelegramClient("tg_session", API_ID, API_HASH)
    logger.info("--- Начинаем резолвинг %d чатов ---", len(usernames))
    resolved_ids = {}

    try:
        await client.start()
        logger.info("✅ Клиент Telethon подключён.")

        for username in usernames:
            try:
                entity = await client.get_entity(username)
                chat_id = entity.id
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


async def main():
    results = await resolve_usernames(USERNAMES)

    print("\n=======================================")
    print("✅ ИТОГОВЫЕ ID ДЛЯ ОБНОВЛЕНИЯ CONFIG.JSON:")
    print("=======================================")
    for username, chat_id in results.items():
        print(f"  {username}: {chat_id}")
    print("=======================================")


if __name__ == "__main__":
    asyncio.run(main())
