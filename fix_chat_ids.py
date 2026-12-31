import json
from config_loader import load_config, save_config

config = load_config()
old_ids = config.get('chat_ids', [])
new_ids = []
for cid in old_ids:
    cid = int(cid)
    s = str(cid)
    if s.startswith('-100') and len(s) == 12:
        new_ids.append(cid)
    else:
        new_ids.append(int('-100' + str(abs(cid))))

config['chat_ids'] = new_ids
save_config(config)
print('Обновлено %d chat_id:' % len(new_ids))
for cid in new_ids:
    print('  %d' % cid)
