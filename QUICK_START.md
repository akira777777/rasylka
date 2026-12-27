# 🚀 Быстрый старт (v2.0 Enhanced)

## ⚠️ Безопасность — сначала!
Никогда не коммитьте реальные токены в репозиторий. Все секреты вынесены в переменные окружения и файл `.env`.

### 1. Подготовьте `.env`
Скопируйте `.env.example` в `.env` и заполните реальными значениями:

```bash
copy .env.example .env
```

Отредактируйте `.env`:
```
BOT_TOKEN=1234567890:AAYourRealTokenFromBotFather
BACKUP_TOKENS=token1,token2
API_ID=1234567
API_HASH=yourapihashfrommytelegramorg
```

### 2. Получите токен от @BotFather
1. Откройте Telegram → найдите @BotFather
2. Напишите `/start newbot` и следуйте инструкциям
3. Скопируйте токен (пример: `1234567890:AAGfTcVXjRnZkqPwLmNpOaBxYzCvDgEhI`)
4. Вставьте его в `BOT_TOKEN` в файле `.env`

### 3. Получите ID групп от @getmyidbot
1. Откройте Telegram → найдите @getmyidbot
2. Нажмите «Get User Info» → выберите ваши группы/каналы
3. Скопируйте ID (например: `-100123456789` или `123456789`)
4. Вставьте их в массив `chat_ids` в `config.json`

### 4. (Опционально) Добавьте медиафайлы
Положите картинки в папку `content/` (PNG/JPG). Укажите имя файла в `config.json` → `media_filename`.

### 5. Проверьте конфигурацию
```bash
python test_config.py
```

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
# Откройте http://localhost:8080
```

### 7. Запустите тесты
```bash
python -m pytest tests/
```

---

## 📋 Структура конфигурации (`config.json`)

| Ключ | Описание | Пример |
|------|----------|--------|
| `interval_hours` | Интервал между рассылками (часы) | `3` |
| `main_message` | Текст сообщения для рассылки | `"Привет!"` |
| `backup_tokens` | Резервные токены для failover | `[]` |
| `chat_ids` | Список ID чатов для рассылки | `["-100123456789"]` |
| `stealth_mode` | Случайные задержки между сообщениями | `true` |
| `pause_between_messages` | Пауза между сообщениями (сек) | `1.0` |
| `max_retries` | Максимум попыток отправки в чат | `3` |
| `media_path` | Папка с медиафайлами | `"./content/"` |
| `media_filename` | Имя файла медиа | `"sample_image.jpg"` |
| `state_file` | Файл для хранения состояния сбоев | `"broadcast_state.json"` |

---

## 🆘 Если что-то не работает

| Симптом | Решение |
|---------|---------|
| `bot_token.txt не найден` | Создайте `.env` с `BOT_TOKEN` или положите токен в `bot_token.txt` |
| `chat_ids пуст` | Добавьте реальные ID групп в `config.json` |
| Ошибка импорта `flask` / `psutil` | `pip install -r requirements.txt` |
| Тесты не проходят | Убедитесь, что установили `pytest` (`pip install -r requirements.txt`) |
