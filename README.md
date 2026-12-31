
ц

# 🤖 Telegram Auto-Broadcast Bot (Telethon Multi-Account)

## 🧭 Конвейер публикаций (новый оркестратор)

Один оркестратор для нескольких аккаунтов: поиск площадок → кандидаты → разрешение
администратора → утверждённая кампания → очередь → результат.

Модули: `domain.py` (модели), `store.py` (персистентное хранилище data/ с локами),
`guards.py` (проверки перед вызовом Telegram + HALT), `sender.py` (идемпотентная
отправка, FLOOD_WAIT/SLOWMODE_WAIT, unknown-статусы), `pipeline.py` (утверждение
кампаний и очередь), `cli.py` (операторский интерфейс).

**Безопасность:** сессии хранятся в `sessions/` (вне Git, ограниченный ACL),
не логируются. Поиск сохраняет только КАНДИДАТОВ — ничего не попадает в отправку
автоматически. Dry-run включён по умолчанию; реальная отправка — только
`BROADCAST_LIVE=1` + явная команда оператора.

```bash
# Полный локальный путь в dry-run:
python cli.py candidates                                  # кандидаты с источниками
python cli.py registry-add acc1 --owner "Имя"             # аккаунт + согласие владельца
python cli.py permit-add --chat -100xxx --account acc1 --topic "..." --freq 1
python cli.py campaign-create --title "..." --text-file text.txt --chats -100xxx "--assign=-100xxx=acc1"
python cli.py campaign-approve <camp_id>                  # утверждение текста/площадок/отправителей
python cli.py queue-build <camp_id> --slot 2026-12-30
python cli.py run                                         # DRY-RUN (без обращения к Telegram)
python cli.py run --live                                  # РЕАЛЬНАЯ отправка (только по команде оператора)
python cli.py pause --kind account --key acc1 --seconds 600
python cli.py halt "причина" / python cli.py resume
python cli.py results                                     # журнал результатов

python -m pytest tests/                                   # включая 10 тестов приёмки (tests/test_acceptance.py)
```

## 🎯 Что делает этот бот

* **Мультиаккаунтная рассылка** — несколько Telethon аккаунтов (.session) отправляют сообщения в чаты
* **Оркестрация аккаунтов** — чаты распределяются между аккаунтами, учитываются дневные лимиты
* **Мастер-аккаунт** — один аккаунт управляет членством: вступает в чаты, приглашает рабочие аккаунты
* **Защита от банов**: дневные лимиты, cooldown, ночной режим, stealth-паузы, ротация при FloodWait
* **Персистентное состояние** — назначение чатов и cooldown сохраняются между запусками
* **Веб-дашборд** на Flask для мониторинга (http://localhost:8081)
* **Поиск чатов** — автоматическое обнаружение сербских чатов (Белград/Нови-Сад)

## 📦 Структура проекта

```
РАССЫЛКА/
├── main.py                    # Основной цикл рассылки (while True + интервал)
├── config_loader.py           # Загрузка/сохранение config.json + логирование
├── account_manager.py         # Пул Telethon аккаунтов (.session файлы)
├── orchestrator.py            # Оркестратор: распределение чатов, лимиты, ротация
├── watchdog_enhanced.py       # Enhanced Watchdog (авто-перезапуск, контроль сети)
├── web_manager.py             # Веб-дашборд на Flask (http://localhost:8081)
├── serbian_discovery.py       # Поиск сербских чатов через Telethon
├── resolver_agent.py          # Резолвинг юзернеймов в chat_id через Telethon
├── config.json                # Конфигурация (заполняется пользователем)
├── .env.example               # Шаблон переменных окружения (скопировать в .env)
├── .gitignore                 # Исключает секреты, логи, __pycache__, .session
├── content/                   # Папка для медиафайлов
│   └── sample_image.jpg
├── tests/                     # Покрытие тестами (pytest)
│   ├── test_config_loader.py
│   └── test_master.py
├── test_config.py             # Быстрая проверка перед запуском
├── QUICK_START.md             # Быстрый старт
├── ANTI_BAN_GUIDE.md          # Подробная защита от банов
├── requirements.txt           # Зависимости
└── README.md                  # Этот файл
```

## ⚡ Быстрый старт

См. [QUICK_START.md](./QUICK_START.md).

Кратко:
1. Скопируйте `.env.example` → `.env` и укажите `TELETHON_API_ID` и `TELETHON_API_HASH` (с https://my.telegram.org)
2. Создайте .session файлы: `python -c "from telethon import TelegramClient; import os; c=TelegramClient('tg_session', int(os.getenv('TELETHON_API_ID')), os.getenv('TELETHON_API_HASH')); import asyncio; asyncio.run(c.start())"` (повторите для каждого аккаунта)
3. Заполните `chat_ids` в `config.json` реальными ID групп
4. Запустите `python test_config.py` для проверки
5. Запустите `python main.py` (или с `watchdog_enhanced.py` в отдельном терминале)
6. Тесты: `python -m pytest tests/`

## 🛡️ Ключевые особенности защиты от банов

1. **Дневные лимиты** — на аккаунт и глобально (настраивается в `anti_ban`)
2. **Stealth Mode** — случайные задержки между сообщениями и циклами
3. **Персистентное состояние** — назначение чатов и cooldown выживают после перезапуска
4. **Enhanced Watchdog** — мониторинг процесса, контроль сети, умный перезапуск
5. **Обработка FloodWait (429)** — ожидание `retry_after` секунд перед повторной попыткой
6. **Ротация аккаунтов** — при бане/лимите аккаунт временно выводится из ротации
7. **Ночной режим** — отправка приостанавливается в настраиваемые часы

## 🔐 Безопасность

**Никогда не коммитьте реальные секреты!**
- `.env`, `*.session`, `config.json`, `*.log`, `*.pid` добавлены в `.gitignore`
- API_ID и API_HASH загружаются из переменных окружения (`.env`)
- Для веб-дашборда задайте `WEB_ADMIN_TOKEN` в `.env`

## 🧪 Тесты

Запуск всего набора:
```bash
python -m pytest tests/
```

Покрыто: `config_loader`, `account_manager` (через orchestrator), `orchestrator`.

## 📖 Документация

| Файл | Для чего |
|------|----------|
| [QUICK_START.md](QUICK_START.md) | Быстрый старт + настройка |
| [ANTI_BAN_GUIDE.md](ANTI_BAN_GUIDE.md) | Защита от банов (обязательно к прочтению) |
