import asyncio
import os
from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)
from account_manager import account_pool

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
    # Загружаем сессии из папки
    account_pool.discover_sessions()
    print('Аккаунтов в пуле: %d' % len(account_pool.accounts))
    for acc in account_pool.accounts:
        print('  • %s (активен: %s)' % (acc.name, acc.is_active))

    print('\nВступаем в %d чатов...' % len(CHAT_USERNAMES))
    results = await account_pool.join_all_chats(CHAT_USERNAMES)

    ok = sum(1 for v in results.values() if v)
    fail = sum(1 for v in results.values() if not v)
    print('\nИтого: %d успешных, %d неудачных' % (ok, fail))

asyncio.run(main())
