# Быстрый старт (Telethon Multi-Account)

> **Важно:** храните проект, `sessions/`, `data/` и логи на локальном диске вне OneDrive/Dropbox (например, `C:\Projects\telegram-broadcast`). Синхронизация облачных дисков конфликтует с SQLite `.session` и атомарными файлами состояния.

## Безопасность — сначала

- Никогда не коммитьте `.env`, `config.json`, `sessions/`, `data/`, `backups/`, `*.log`.
- По умолчанию во всех точках входа включён **DRY-RUN** (Telegram не вызывается). Реальная отправка разрешается только явно: `BROADCAST_LIVE=1` + команда оператора.

### 1. Подготовьте `.env`

```powershell
Copy-Item .env.example .env
```

Заполните:
```env
TELETHON_API_ID=1234567
TELETHON_API_HASH=your_api_hash_from_my_telegram_org
WEB_ADMIN_TOKEN=your_secure_random_token_here
# Реальная отправка (раскомментировать только при готовности):
# BROADCAST_LIVE=1
```

### 2. Создайте `.session` файлы

```powershell
python scripts/login.py tg_session +381600000000   # мастер-аккаунт
python scripts/login.py worker1 +381600000001      # рабочий аккаунт
```

### 3. Проверьте конфигурацию

```powershell
python scripts/test_config.py
```

Скрипт читает `config.json` в строгом режиме (`strict=True`) и проверяет наличие `chat_ids`, сессий, `content/`, `TELETHON_API_ID`/`TELETHON_API_HASH` и зависимостей.

### 4. Работа через безопасный конвейер (`cli.py`)

```powershell
python cli.py status
python cli.py candidates
python cli.py registry-add worker1 --owner "Имя"
python cli.py permit-add --chat -100123456789 --account worker1 --topic "собаки" --freq 1
python cli.py campaign-create --title "Анонс" --text-file content/message.txt --chats -100123456789 --assign "-100123456789=worker1"
python cli.py campaign-preview <camp_id>
python cli.py campaign-approve <camp_id>
python cli.py queue-build <camp_id> --slot 2026-12-31
python cli.py run            # DRY-RUN (по умолчанию)
python cli.py run --live     # реальная отправка (только по команде оператора)
python cli.py halt "причина" # аварийная остановка
python cli.py resume
```

### 5. Запуск бота, watchdog и веб-дашборда

В Windows PowerShell запускайте процессы в **отдельных терминалах** (оператор `&` из bash в PowerShell 5.1 не работает):

```powershell
# Терминал 1 — основной бот (DRY-RUN по умолчанию; для live: $env:BROADCAST_LIVE="1")
python main.py

# Терминал 2 — внешний watchdog (уважает HALT, circuit breaker 5 рестартов/15 мин)
python watchdog_enhanced.py

# Терминал 3 — веб-дашборд (waitress на http://127.0.0.1:8081)
python run_web.py
```

Проверка доступности веб-сервера:
- `GET http://127.0.0.1:8081/api/health` (без токена)
- `python scripts/smoke_web_api.py`
- `python scripts/smoke_403.py`

### 6. Резервное копирование и тесты

```powershell
python scripts/backup_state.py        # архив data/, config.json, SQLite-снимки sessions/ -> backups/
python -m pytest tests/
```

## Ключевые поля `config.json`

| Ключ | Описание | Пример |
|------|----------|--------|
| `interval_hours` | Интервал между циклами (часы) | `4` |
| `main_message` | Текст сообщения (legacy-режим) | `"Привет!"` |
| `chat_ids` | Список числовых ID чатов | `[-100123456789]` |
| `stealth_mode` | Случайный джиттер задержек | `true` |
| `pause_between_messages` | Пауза между сообщениями (сек) | `60` |
| `max_retries` | Повторы при ошибке в legacy-режиме | `2` |
| `media_filename` | Имя файла внутри `content/` | `"promo_dogsport.jpg"` |
| `master_session` | Имя мастер-сессии (без `.session`) | `"tg_session"` |
| `sessions_dir` | Каталог с `.session` файлами | `"sessions"` |
| `anti_ban.daily_limit_per_account` | Суточный лимит на аккаунт | `15` |
| `anti_ban.max_daily_messages_total` | Глобальный суточный лимит | `80` |
| `anti_ban.flood_wait_backoff_seconds` | Резервный cooldown (сек) | `600` |
| `anti_ban.account_cooldown_seconds` | Cooldown после ошибки (сек) | `900` |
| `anti_ban.max_consecutive_failures` | Порог деактивации в legacy-оркестраторе | `3` |
| `anti_ban.random_jitter_seconds` | Амплитуда джиттера (сек) | `45` |
| `anti_ban.avoid_night_sending` | Ночной режим | `true` |
| `anti_ban.stealth_hours_start` | Начало ночи (час) | `22` |
| `anti_ban.stealth_hours_end` | Конец ночи (час) | `8` |
| `anti_ban.timezone` | Таймзона IANA | `"Europe/Belgrade"` |
