# 🤖 Telegram Auto-Broadcast Bot с защитой от банов (v2.0 Enhanced)

## 🎯 Что делает этот бот

• **Постоянная рассылка** текстовых сообщений и изображений в группы/чаты  
• **Авто-добавление** бота в группы через API (не нужно вручную добавлять!)  
• **Защита от банов**: резервные токены, stealth-режим, мультиботы  
• **Непрерывная работа**: Enhanced Watchdog + авто-перезапуск  
• **Веб-дашборд** на Flask для мониторинга и управления токенами  

## 📦 Структура проекта

```
РАССЫЛКА/
├── main.py                    # Основной цикл рассылки (while True + интервал)
├── broadcast_engine.py        # Движок отправки со stealth-паузами и ротацией токенов
├── config_loader.py           # Загрузка/сохранение config.json + логирование
├── token_manager.py           # Управление токенами (окружение + файлы + персистентное состояние)
├── watchdog_enhanced.py       # Enhanced Watchdog v2.0 (авто-перезапуск, контроль сети)
├── web_manager.py             # Веб-дашборд на Flask (http://localhost:8080)
├── resolver_agent.py          # Резолвинг юзернеймов в chat_id через Telethon
├── discovery_agent.py         # Поиск новых каналов через внешний API
├── config.json                # Конфигурация (заполняется пользователем)
├── .env.example               # Шаблон переменных окружения (скопировать в .env)
├── .gitignore                 # Исключает секреты, логи, __pycache__
├── bot_token.txt              # Основной токен (альтернатива BOT_TOKEN в .env)
├── backup_tokens.txt          # Резервные токены (альтернатива BACKUP_TOKENS в .env)
├── content/                   # Папка для изображений
│   └── sample_image.jpg
├── tests/                     # Покрытие тестами (pytest)
│   ├── test_token_manager.py
│   ├── test_config_loader.py
│   └── test_broadcast_engine.py
├── test_config.py             # Быстрая проверка перед запуском
├── QUICK_START.md             # Быстрый старт
├── ANTI_BAN_GUIDE.md          # Подробная защита от банов
├── TEST_GUIDE.md              # Тестирование (дополнить)
├── requirements.txt           # Зависимости
└── README.md                  # Этот файл
```

## ⚡ Быстрый старт

См. [QUICK_START.md](./QUICK_START.md).

Кратко:
1. Скопируйте `.env.example` → `.env` и укажите `BOT_TOKEN` и (опционально) `BACKUP_TOKENS`
2. Заполните `chat_ids` в `config.json` реальными ID групп
3. Запустите `python test_config.py` для проверки
4. Запустите `python main.py` (или с `watchdog_enhanced.py` в отдельном терминале)
5. Тесты: `python -m pytest tests/`

## 🛡️ Ключевые особенности защиты от банов

1. **Резервные токены (Backup Tokens)** — переключение на следующий токен при блокировке (403/429)
2. **Stealth Mode** — случайные задержки между сообщениями и циклами
3. **Персистентное состояние** — индекс токена для каждого чата сохраняется в `broadcast_state.json` и выживает после перезапуска
4. **Enhanced Watchdog** — мониторинг процесса, контроль сети, умный перезапуск с рандомной задержкой
5. **Обработка FloodLimit (429)** — ожидание `retry_after` секунд перед повторной попыткой

## 🔐 Безопасность

**Никогда не коммитьте реальные токены!**
- `bot_token.txt`, `backup_tokens.txt`, `config.json`, `tg_session.session` добавлены в `.gitignore`
- Токены загружаются из переменных окружения (`BOT_TOKEN`, `BACKUP_TOKENS`) с приоритетом перед файлами
- Для Telethon (`resolver_agent.py`) используются `TELETHON_API_ID` и `TELETHON_API_HASH` из окружения

## 🧪 Тесты

Запуск всего набора:
```bash
python -m pytest tests/
```

Покрыто: `token_manager`, `config_loader`, `broadcast_engine`.

## 📖 Документация

| Файл | Для чего |
|------|----------|
| [QUICK_START.md](QUICK_START.md) | Быстрый старт + настройка |
| [ANTI_BAN_GUIDE.md](ANTI_BAN_GUIDE.md) | Защита от банов (обязательно к прочтению) |
| [TEST_GUIDE.md](TEST_GUIDE.md) | Тестирование перед запуском |
