import asyncio
import os
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError, ChatWriteForbiddenError

SESSION = '9a169f6c02bb4db18f2aee59c56b48b8'
CHAT_ID = -1599443406  # DajLapuBelgrad
MESSAGE = 'Тестовое сообщение от бота рассылки'

async def main():
    client = TelegramClient(SESSION, int(os.getenv('API_ID')), os.getenv('API_HASH'))
    await client.connect()
    me = await client.get_me()
    print('Авторизован: %s' % me.first_name)
    try:
        await client.send_message(CHAT_ID, MESSAGE)
        print('Успешно отправлено в %d' % CHAT_ID)
    except ChatWriteForbiddenError:
        print('Нет прав на запись в чат %d' % CHAT_ID)
    except FloodWaitError as e:
        print('FloodWait %d сек' % e.seconds)
    except RPCError as e:
        print('RPC ошибка: %s' % e)
    except Exception as e:
        print('Ошибка: %s' % e)
    await client.disconnect()

asyncio.run(main())
