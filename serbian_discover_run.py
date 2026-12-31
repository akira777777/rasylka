import asyncio
import os
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from serbian_discovery import SerbianDiscovery

async def run():
    d = SerbianDiscovery(session_name='9a169f6c02bb4db18f2aee59c56b48b8')
    await d.connect()
    chats = await d.discover_all(limit_per_keyword=5)
    print('Найдено уникальных чатов: %d' % len(chats))
    for c in chats[:30]:
        print('  • %s (ID: %s, @%s, участники: %s)' % (c['title'], c['chat_id'], c.get('username') or '-', c.get('members', 0)))
    await d.disconnect()

asyncio.run(run())
