import os
from dotenv import load_dotenv
load_dotenv()

import asyncio
from account_manager import account_pool

async def check():
    # Load all sessions
    account_pool.discover_sessions(pattern="*.session")
    
    # Check only master first
    master = account_pool.get_master_account()
    if master:
        await master.connect()
        print(f"\n{'='*60}")
        print(f"MASTER: {master.name} ({master.session_name})")
        print(f"Active: {master.is_active}, Daily sent: {master.daily_sent}/{master.daily_limit}")
        
        try:
            dialogs = await master.client.get_dialogs()
            print(f"Dialogs count: {len(dialogs)}")
            for d in dialogs:
                entity = d.entity
                title = getattr(entity, 'title', getattr(entity, 'username', 'Unknown'))
                username = getattr(entity, 'username', None)
                chat_id = d.id
                is_channel = getattr(entity, 'broadcast', False)
                is_group = getattr(entity, 'megagroup', False)
                is_forum = getattr(entity, 'forum', False)
                type_str = "Channel" if is_channel else ("Forum" if is_forum else ("Group" if is_group else "Chat"))
                print(f"  - {title} (@{username}) ID:{chat_id} [{type_str}]")
        except Exception as e:
            print(f"  Error getting dialogs: {e}")
        await master.disconnect()

asyncio.run(check())