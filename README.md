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
├── cli.py                     # Операторский CLI конвейера публикаций
├── run_web.py                 # Точка входа веб-дашборда
├── web_manager.py             # Веб-дашборд на Flask (http://localhost:8081)
├── watchdog_enhanced.py       # Enhanced Watchdog (авто-перезапуск, контроль сети)
├── config_loader.py           # Загрузка/сохранение config.json + логирование
├── account_manager.py         # Пул Telethon аккаунтов (.session файлы)
├── orchestrator.py            # Оркестратор: распределение чатов, лимиты, ротация
├── domain.py                  # Доменные модели конвейера
├── store.py                   # Персистентное хранилище data/ с локами
├── guards.py                  # Проверки перед отправкой + HALT
├── sender.py                  # Идемпотентная отправка, FloodWait/Slowmode
├── pipeline.py                # Утверждение кампаний и сборка очереди
├── serbian_discovery.py       # Поиск сербских чатов через Telethon
├── resolver_agent.py          # Резолвинг юзернеймов в chat_id через Telethon
├── scripts/                   # Утилиты и smoke-проверки
│   ├── test_config.py         # Проверка конфигурации перед запуском
│   ├── login.py               # Интерактивная авторизация новой сессии
│   ├── check_sessions.py      # Проверка авторизации сессий
│   ├── check_memberships.py   # Проверка ключей и членства в чатах
│   ├── list_dialogs.py        # Список диалогов сессии
│   ├── import_operator_links.py # Импорт ссылок оператора в кандидаты
│   ├── smoke_403.py           # Smoke-проверка защиты /api/broadcast/start
│   └── smoke_web_api.py       # Smoke-проверка эндпоинтов веб-API
├── docs/                      # Документация и отчёты
│   ├── QUICK_START.md         # Быстрый старт
│   ├── ANTI_BAN_GUIDE.md      # Подробная защита от банов
│   └── telegram-permissions-report.md # Отчёт по правам и площадкам
├── templates/                 # HTML-шаблоны веб-дашборда
├── static/                    # CSS/JS ассеты веб-дашборда
├── content/                   # Медиафайлы и материалы кампаний
├── tests/                     # Покрытие тестами (pytest)
├── data/                      # Хранилище конвейера (вне Git)
├── sessions/                  # Telethon .session файлы (вне Git)
├── config.json                # Конфигурация (вне Git)
├── .env.example               # Шаблон переменных окружения
├── .gitignore                 # Исключения Git
├── pytest.ini                 # Настройки pytest
├── requirements.txt           # Зависимости
└── README.md                  # Этот файл
```

## ⚡ Быстрый старт

См. [docs/QUICK_START.md](./docs/QUICK_START.md).

Кратко:
1. Скопируйте `.env.example` → `.env` и укажите `TELETHON_API_ID` и `TELETHON_API_HASH` (с https://my.telegram.org)
2. Создайте .session файлы через `python scripts/login.py <session_name> <phone>` (повторите для каждого аккаунта)
3. Заполните `chat_ids` в `config.json` реальными ID групп
4. Запустите `python scripts/test_config.py` для проверки
5. Запустите `python main.py` (или с `watchdog_enhanced.py` в отдельном терминале)
6. Веб-дашборд: `python run_web.py` (http://localhost:8081)
7. Тесты: `python -m pytest tests/`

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
| [docs/QUICK_START.md](docs/QUICK_START.md) | Быстрый старт + настройка |
| [docs/ANTI_BAN_GUIDE.md](docs/ANTI_BAN_GUIDE.md) | Защита от банов (обязательно к прочтению) |
| [docs/telegram-permissions-report.md](docs/telegram-permissions-report.md) | Отчёт по правам и площадкам |
