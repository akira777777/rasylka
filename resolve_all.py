import os
from dotenv import load_dotenv
load_dotenv()

import asyncio
from resolver_agent import resolve_usernames, save_resolved_ids_to_config

usernames = [
    '@kuce_beograd', '@dogsns', '@petsittingbelgrade', '@petsittingnovisad',
    '@petsittinginbelgrade', '@KosatnikiNoviSad', '@pawosaurr', '@lapki_ns',
    '@PetSittinginSerbia_bot', '@hotel4dogs', '@lostanimals_serbia',
    '@DajLapuBelgrad', '@mackapas', '@teremok_rs'
]

async def run():
    results = await resolve_usernames(usernames)
    print('Resolved:')
    for u, cid in results.items():
        print(f'  {u}: {cid}')
    added = save_resolved_ids_to_config(results)
    print(f'Added {added} new chat IDs to config.json')

asyncio.run(run())