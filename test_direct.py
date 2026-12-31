import asyncio

from dotenv import load_dotenv

async def main():
    from account_manager import account_pool
    from telethon.tl.functions.channels import JoinChannelRequest

    master = account_pool.get_master_account()
    await master.connect()
    entity = await master.client.get_entity('@kuce_beograd')
    print('Entity:', entity.title)
    await master.client(JoinChannelRequest(entity))
    print('SUCCESS')

if __name__ == "__main__":
    load_dotenv()
    asyncio.run(main())
