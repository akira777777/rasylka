import os
from dotenv import load_dotenv
load_dotenv()

import asyncio
from account_manager import account_pool

async def check():
    master = account_pool.get_master_account()
    if master.client and master._connected:
        await master.client.disconnect()
        master._connected = False
        master.client = None
    await master.connect()
    dialogs = await master.client.get_dialogs()
    print(f'Dialogs: {len(dialogs)}')
    for d in dialogs:
        entity = d.entity
        title = getattr(entity, 'title', getattr(entity, 'username', 'Unknown'))
        username = getattr(entity, 'username', None)
        chat_id = d.id
        print(f'  - {title} (@{username}) ID:{chat_id}')

asyncio.run(check())