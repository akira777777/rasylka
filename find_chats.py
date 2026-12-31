import os
from dotenv import load_dotenv
load_dotenv()

import asyncio
from serbian_discovery import SerbianDiscovery

async def run():
    # Use existing master session which is already authorized
    d = SerbianDiscovery(session_name="tg_session")
    await d.connect()
    print("Connected, searching...")
    # Only search for a few specific keywords to test
    d.SERBIAN_KEYWORDS = ["Београд", "Novi Sad", "Сербия"]
    chats = await d.discover_all(limit_per_keyword=2)
    print(f"Found {len(chats)} chats")
    for c in chats[:20]:
        print(f"  {c['title']} (ID: {c['chat_id']} @{c.get('username')})")
    # Сохраняем как кандидатов — решение об отправке принимает оператор
    added = await d.save_as_candidates(chats)
    print(f"Saved {added} new candidates (nothing was added to chat_ids or the queue)")
    await d.disconnect()

# Run with timeout
async def main():
    try:
        await asyncio.wait_for(run(), timeout=60.0)
    except asyncio.TimeoutError:
        print("TIMEOUT: Search took too long")

asyncio.run(main())