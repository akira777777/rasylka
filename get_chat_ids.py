import asyncio
import os
import json
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from telethon import TelegramClient
from config_loader import load_config, save_config

SESSION = '9a169f6c02bb4db18f2aee59c56b48b8'
CHAT_USERNAMES = [
    'DajLapuBelgrad',
    'KoshatnikiNoviSad',
    'hotel4dogs',
    'kuce_beograd',
    'lapki_ns',
    'lostanimals_serbia',
    'mackapas',
    'pawosaurr',
    'petsittingbelgrade',
    'petsittingnovisad',
    'catalog_russpeaking_serbia_post',
    'novisadaily',
]

async def main():
    client = TelegramClient(SESSION, int(os.getenv('API_ID')), os.getenv('API_HASH'))
    await client.connect()
    chat_ids = []
    for username in CHAT_USERNAMES:
        try:
            entity = await client.get_entity(username)
            cid = entity.id
            if cid > 0:
                cid = -cid  # channels have positive IDs, make negative for chat_id
            print('%s -> %d' % (username, cid))
            chat_ids.append(cid)
        except Exception as e:
            print('%s: ERROR %s' % (username, e))
    await client.disconnect()

    # Обновляем config.json
    config = load_config()
    config['chat_ids'] = chat_ids
    save_config(config)
    print('\nОбновлено config.json с %d chat_ids' % len(chat_ids))

asyncio.run(main())
