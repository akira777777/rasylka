import os
from dotenv import load_dotenv
load_dotenv()

import asyncio
from telethon import TelegramClient

async def reauth():
    api_id = int(os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "0")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or ""
    if not api_id or not api_hash:
        print("REAUTH_FAIL: TELETHON_API_ID/API_HASH не заданы в переменных окружения")
        return

    client = TelegramClient("tg_session", api_id, api_hash)
    print("Re-authorizing master session...")
    await client.start()
    print("Master session re-authorized successfully!")
    
    # Test getting dialogs
    dialogs = await client.get_dialogs()
    print(f'Dialogs: {len(dialogs)}')
    for d in dialogs:
        entity = d.entity
        title = getattr(entity, 'title', getattr(entity, 'username', 'Unknown'))
        username = getattr(entity, 'username', None)
        chat_id = d.id
        print(f'  - {title} (@{username}) ID:{chat_id}')
    
    await client.disconnect()

asyncio.run(reauth())