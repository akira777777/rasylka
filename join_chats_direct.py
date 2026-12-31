import asyncio
import os
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError, UserAlreadyParticipantError
from telethon.tl.functions.channels import JoinChannelRequest

SESSIONS = [
    ('9a169f6c02bb4db18f2aee59c56b48b8', 'Surja'),
    ('ac24abd2bf8847d7bd9a1dcae207f17b', 'Kayliah'),
    ('ae8accb7f8334dae9f23ccc1131612c3', 'Susanclark8437'),
]

CHAT_USERNAMES = [
    'DajLapuBelgrad',
    'KoshatnikiNoviSad',
    'PetSittinginSerbia_bot',
    'dogsns',
    'hotel4dogs',
    'kuce_beograd',
    'lapki_ns',
    'lostanimals_serbia',
    'mackapas',
    'pawosaurr',
    'petsittingbelgrade',
    'petsittinginbelgrade',
    'petsittingnovisad',
    'catalog_russpeaking_serbia_post',
    'novisadaily',
    'teremok_rs',
]

async def main():
    for session_name, display_name in SESSIONS:
        print('=== %s (%s) ===' % (display_name, session_name))
        client = TelegramClient(session_name, int(os.getenv('API_ID')), os.getenv('API_HASH'))
        await client.connect()
        if not await client.is_user_authorized():
            print('  НЕ Авторизован, пропускаем')
            await client.disconnect()
            continue
        me = await client.get_me()
        print('  Авторизован: %s' % (me.first_name or me.username or '?'))
        for username in CHAT_USERNAMES:
            try:
                entity = await client.get_entity(username)
                await client(JoinChannelRequest(entity))
                print('  OK вступил в @%s' % username)
            except UserAlreadyParticipantError:
                print('  OK уже в @%s' % username)
            except FloodWaitError as e:
                print('  FLOOD WAIT @%s: ждать %d сек' % (username, e.seconds))
                break
            except RPCError as e:
                print('  RPC @%s: %s' % (username, e))
            except Exception as e:
                print('  ERR @%s: %s' % (username, e))
            await asyncio.sleep(2)
        await client.disconnect()

asyncio.run(main())
