# 🚀 Быстрый старт (Telethon Multi-Account)

## ⚠️ Безопасность — сначала!

Никогда не коммитьте реальные секреты в репозиторий. Все секреты вынесены в переменные окружения и файл `.env`.

### 1. Подготовьте `.env`

Скопируйте `.env.example` в `.env` и заполните реальными значениями:

```bash
copy .env.example .env
```

Отредактируйте `.env`:
```
TELETHON_API_ID=1234567
TELETHON_API_HASH=yourapihashfrommytelegramorg
# Опционально: токен для защиты API веб-дашборда (X-API-Key или Bearer)
WEB_ADMIN_TOKEN=your_secure_random_token_here
```

**Получите API_ID и API_HASH на https://my.telegram.org** (раздел "API development tools").

### 2. Создайте .session файлы для каждого аккаунта

Для каждого аккаунта, который будет участвовать в рассылке, создайте .session файл:

```bash
# Мастер-аккаунт (управляет членством в чатах, не рассылает)
python -c "
from telethon import TelegramClient
import os, asyncio
c = TelegramClient('tg_session', int(os.getenv('TELETHON_API_ID')), os.getenv('TELETHON_API_HASH'))
asyncio.run(c.start())
print('Master session created: tg_session.session')
"
```

```bash
# Рабочий аккаунт №1 (рассылает сообщения)
python -c "
from telethon import TelegramClient
import os, asyncio
c = TelegramClient('worker1', int(os.getenv('TELETHON_API_ID')), os.getenv('TELETHON_API_HASH'))
asyncio.run(c.start())
print('Worker session created: worker1.session')
"
```

```bash
# Рабочий аккаунт №2 (рассылает сообщения)
python -c "
from telethon import TelegramClient
import os, asyncio
c = TelegramClient('worker2', int(os.getenv('TELETHON_API_ID')), os.getenv('TELETHON_API_HASH'))
asyncio.run(c.start())
print('Worker session created: worker2.session')
"
```

> **Важно:** При первом запуске Telethon запросит номер телефона и код из Telegram. Вводите их в консоли. Сессия сохранится в `.session` файл.

### 3. Получите ID групп от @getmyidbot

1. Откройте Telegram → найдите @getmyidbot
2. Нажмите «Get User Info» → выберите ваши группы/каналы
3. Скопируйте ID (например: `-100123456789`)
4. Вставьте их в массив `chat_ids` в `config.json`

### 4. (Опционально) Добавьте медиафайлы

Положите картинки/PDF в папку `content/` (PNG/JPG/PDF). Укажите имя файла в `config.json` → `media_filename`.

### 5. Проверьте конфигурацию

```bash
python scripts/test_config.py
```

Должно показать:
- `[OK] config.json загружен корректно!`
- `[OK] Чаты для рассылки найдены (N шт.)`
- `[OK] Найдено N .session файлов`
- `[OK] TELETHON_API_ID и TELETHON_API_HASH заданы!`
- `[OK] telethon установлен!`

### 6. Запустите бота

**Вариант А — один терминал (просто):**
```bash
python main.py
```

**Вариант Б — два терминала (максимальная защита):**
```bash
# Терминал 1 — watchdog
python watchdog_enhanced.py
# Терминал 2 — бот
python main.py
```

**Веб-дашборд (опционально):**
```bash
python web_manager.py
# Откройте http://localhost:8081
```

### 7. Запустите тесты

```bash
python -m pytest tests/
```

---

## 📋 Структура конфигурации (`config.json`)

| Ключ | Описание | Пример |
|------|----------|--------|
| `interval_hours` | Интервал между рассылками (часы) | `4` |
| `main_message` | Текст сообщения для рассылки | `"Привет!"` |
| `chat_ids` | Список ID чатов для рассылки | `[-100123456789]` |
| `stealth_mode` | Случайные задержки между сообщениями | `true` |
| `pause_between_messages` | Пауза между сообщениями (сек) | `2` |
| `max_retries` | Максимум попыток отправки в чат | `3` |
| `max_concurrent` | Макс. параллельных отправок | `1` |
| `media_path` | Папка с медиафайлами | `"./content/"` |
| `media_filename` | Имя файла медиа | `"sample_image.jpg"` |
| `master_session` | Имя мастер-сессии (без .session) | `"tg_session"` |
| `session_pattern` | Паттерн для поиска сессий | `"*.session"` |
| `anti_ban.daily_limit_per_account` | Дневной лимит на аккаунт | `25` |
| `anti_ban.max_daily_messages_total` | Глобальный дневной лимит | `200` |
| `anti_ban.flood_wait_backoff_seconds` | Бэкофф при FloodWait (сек) | `300` |
| `anti_ban.account_cooldown_seconds` | Cooldown аккаунта при ошибке (сек) | `600` |
| `anti_ban.avoid_night_sending` | Избегать ночное время | `true` |
| `anti_ban.stealth_hours_start` | Начало ночного режима (час) | `22` |
| `anti_ban.stealth_hours_end` | Конец ночного режима (час) | `8` |

---

## 🆘 Если что-то не работает

| Симптом | Решение |
|---------|---------|
| `TELETHON_API_ID не заданы` | Заполните `.env` с `TELETHON_API_ID` и `TELETHON_API_HASH` |
| `.session файлы не найдены` | Создайте их через Telethon (см. п.2 выше) |
| `chat_ids пуст` | Добавьте реальные ID групп в `config.json` |
| Ошибка импорта `flask` / `psutil` | `pip install -r requirements.txt` |
| Тесты не проходят | Убедитесь, что установили зависимости (`pip install -r requirements.txt`) |
| `config.json не найден` | Проверьте, что файл существует и валиден JSON |

---

## 🔧 Полезные команды

```bash
# Поиск сербских чатов (Белград/Нови-Сад) и добавление в config.json
python serbian_discovery.py

# Резолвинг юзернеймов в chat_id
python resolver_agent.py

# Проверка конфигурации
python scripts/test_config.py

# Запуск с watchdog (рекомендуется для продакшена)
python watchdog_enhanced.py & python main.py
```
