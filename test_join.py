import asyncio

from dotenv import load_dotenv

async def main():
    from config_loader import load_config
    from orchestrator import orchestrator

    config = load_config()
    usernames = config.get('chat_usernames', [])
    print('Testing usernames:', usernames[:3])
    
    # Test orchestrator's method with 3 usernames
    result = await orchestrator.master_join_all_configured_chats(usernames[:3])
    print('Result:', result)

if __name__ == "__main__":
    load_dotenv()
    asyncio.run(main())
