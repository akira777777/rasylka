import asyncio
import os
import json
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from telethon import TelegramClient
from telethon.errors import FloodWaitError, ChannelPrivateError, ChatIdInvalidError

SESSION = '9a169f6c02bb4db18f2aee59c56b48b8'
CHAT_IDS = [
    -1001785566597, -1001883341005, -1001567135477,
    -1001743602039, -1004362978813, -1002985461483,
    -1001515200268, -1001599443406, -1004433800162
]

async def main():
    client = TelegramClient(SESSION, int(os.getenv('API_ID')), os.getenv('API_HASH'))
    await client.connect()
    for cid in CHAT_IDS:
        try:
            entity = await client.get_entity(cid)
            print('OK: %s (ID: %s, username: %s, type: %s)' % (
                getattr(entity, 'title', '?'), cid,
                getattr(entity, 'username', None),
                type(entity).__name__))
        except ChannelPrivateError:
            print('PRIVATE: %s (нельзя просмотреть без вступления)' % cid)
        except ChatIdInvalidError:
            print('INVALID: %s' % cid)
        except FloodWaitError as e:
            print('FLOOD WAIT: %s, ждать %d сек' % (cid, e.seconds))
        except Exception as e:
            print('ERROR %s: %s' % (cid, e))
    await client.disconnect()

asyncio.run(main())
