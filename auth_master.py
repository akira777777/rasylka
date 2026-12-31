import asyncio
import os
import sys
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from telethon import TelegramClient

PHONE = '+420737155602'
SESSION = 'master_session'

async def main():
    client = TelegramClient(SESSION, int(os.getenv('API_ID')), os.getenv('API_HASH'))
    await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        print('УЖЕ АВТОРИЗОВАН: %s (%s)' % (me.first_name, me.phone))
        await client.disconnect()
        return
    print('Отправляю запрос кода на %s...' % PHONE)
    await client.send_code_request(PHONE)
    print('Код отправлен. Введите код подтверждения:')
    code = input().strip()
    try:
        await client.sign_in(PHONE, code)
        me = await client.get_me()
        print('Успешно autorizado: %s (%s)' % (me.first_name, me.phone))
    except Exception as e:
        print('Ошибка авторизации: %s' % e)
    await client.disconnect()

asyncio.run(main())
