# 🏗️ Архитектура системы "Неубиваемый Telegram-бот" (v2.0 Enhanced)

## 🎯 Общая концепция:

**Цель:** Бот работает в группах постоянно, отправляет картинки каждый 3 часа и не банится даже при большом количестве чатов.

---

## 🧩 Компоненты системы:

### 1️⃣ **Main Bot (main.py)** — Ядро рассылки
```python
┌─────────────────────────────────────┐
│  MAIN BOT (main.py)                │
│                                     │
│  • Загрузка токенов (основной + резервные) │
│  • Авто-добавление в группы через API     │
│  • Цикл рассылки: каждые 3 часа       │
│  • Smart Restart с рандомными паузами   │
└─────────────────────────────────────┘
              ↓
         Обработчики команд (/start, /help)
```

**Ключевые функции:**
- `load_config()` → читает `config.json` (группы + резервные токены)
- `get_bot_tokens()` → загружает основной + резервный токены с fallback
- `send_scheduled_message()` → отправляет изображение в каждый чат
- `while True:` цикл с **Smart Restart** (рандом 1–25 мин после ошибки)

---

### 2️⃣ **Enhanced Watchdog (watchdog_enhanced.py)** — Монитор непрерывной работы
```python
┌─────────────────────────────────────┐
│  ENHANCED WATCHDOG                  │
│                                     │
│  • Мониторинг PID файла              │
│  • Контроль сети (ping google.com)   │
│  • Анализ логов на ошибки            │
│  • Smart Restart с паузами           │
└─────────────────────────────────────┘
              ↓
         Перезапускает main.py при остановке!
```

**Ключевые функции:**
- `get_pid()` + `check_process_alive(pid)` → проверяет, жив ли бот
- `check_network()` → проверяет сеть (если >3сек — ждём дольше)
- `smart_restart()` → перезапуск с рандом 30–180 сек
- `parse_main_loop_log()` → анализ логов на ошибки сети/токенов

---

### 3️⃣ **Config System** — Конфигурация
```json
┌─────────────────────────────────────┐
│  CONFIG.JSON                       │
│                                     │
│  • chat_ids: ["#ГРУППА_1", ...]   │ ← реальные ID из @getmyidbot!
│  • backup_tokens: [...]            │ ← резервные токены для failover
│  • stealth_mode: true              │ ← случайные задержки
│  • interval_hours: 3               │ ← интервал между циклами
└─────────────────────────────────────┘
```

**Ключевые параметры:**
- `chat_ids` → список групп для рассылки (формат `-100...`)
- `backup_tokens` → резервные токены для переключения при бане
- `stealth_mode` → случайные задержки между сообщениями и циклами

---

### 4️⃣ **Token Management** — Управление токенами
```python
┌─────────────────────────────────────┐
│  TOKEN MANAGEMENT                   │
│                                     │
│  • bot_token.txt (основной)        │ ← главный токен
│  • config.json.backup_tokens       │ ← резервные токены
│  • backup_tokens.txt (автоматически)| ← после свитча сохраняется остаток
└─────────────────────────────────────┘
```

**Логика переключения:**
1. Пробуем `bot_token.txt` → если забанен в чате:
2. Переключаемся на 1-й резервный токен из `config.json.backup_tokens`
3. Если не сработал — на 2-й, и т.д.
4. После свитча сохраняем остаток токенов в `backup_tokens.txt`

---

### 5️⃣ **Network & Error Handling** — Обработка сетевых ошибок
```python
┌─────────────────────────────────────┐
│  NETWORK & ERROR HANDLING           │
│                                     │
│  • try/except NetworkError          │ ← сеть временно недоступна
│  • try/except TimedOut              │ ← таймаут запроса
│  • try/except Exception             │ ← любая ошибка → Smart Restart
└─────────────────────────────────────┘
```

**Логика обработки:**
- `NetworkError` / `TimedOut`: ждём 1 мин, пробуем снова
- `KeyboardInterrupt` / `EOFError`: graceful shutdown + сохранение состояния
- `Exception` (любая ошибка): **Smart Restart** с рандом 60–900 сек

---

## 🔄 Цикл работы системы:

```
┌──────────────────────────────────────────────────┐
│                                                  │
│   ┌─────────────┐    ┌─────────────┐            │
│   │ Watchdog    │◄──►│  Main Bot   │            │
│   │ (монитор)   │    │ (рассылка)  │            │
│   └─────────────┘    └─────────────┘            │
│         ↓                                        │
│   ┌──────────────────────────┐                  │
│   │  Smart Restart Loop      │                  │
│   │                          │                  │
│   │  1. send_scheduled_msg() │                  │
│   │  2. time.sleep(3600)     │ ← каждые 3 часа │
│   │  3. try/except →         │                  │
│   │      Smart Restart (рандом)              │
│   └──────────────────────────┘                  │
│                                                  │
└──────────────────────────────────────────────────┘
```

**Временная шкала:**
- **Каждые 3 часа**: основной цикл рассылки
- **Рандом 1–25 мин**: пауза после ошибки/свитча (чтобы не быть предсказуемым)
- **Каждую минуту**: watchdog проверяет, жив ли бот

---

## 🛡️ Стратегии защиты от банов:

### 1. **Failover Tokens** (резервные токены)
```python
# Если забанен в Чате А → переключаемся на резервный токен
token_index = len(failed_bots)
current_token = backup_tokens[token_index] if token_index < len(backup_tokens) else backup_tokens[0]
```

### 2. **Stealth Mode** (скрытый режим)
- Случайная задержка между сообщениями: `0.5–3 мин` в разных чатах
- Основной интервал: `±30–120 мин` от базовых 3 часов

### 3. **Multi-bot per chat** (мультиботы)
```python
for i, chat_id in enumerate(chat_ids):
    token_index = len(failed_bots)
    current_token = backup_tokens[token_index] if token_index < len(backup_tokens) else backup_tokens[0]
```

### 4. **Watchdog Monitor** (авто-перезапуск)
- Следит за основным процессом каждые 60 секунд
- При остановке → перезапускает через 30 сек

### 5. **Smart Restart** (умный перезапуск)
- После ошибки/свитча ждёт рандомное время `1–25 мин` перед повторной попыткой
- При плохой сети (>3сек) — увеличивает паузу до `3–15 минут`

---

## 📊 Ожидаемый вывод консоли при успешном запуске:

### Терминал 1 (Watchdog):
```
🛡️ Enhanced Watchdog started! Monitoring main.py...
[2026-12-26 13:45:00] 📺 Bot is running! PID=12345
[2026-12-26 14:45:00] 📺 Broadcast cycle complete!
```

### Терминал 2 (Main):
```
OK! Main token loaded from bot_token.txt
Backup tokens loaded from config.json: 2
Stealth mode ON! Random delay between messages: 1 min
Scheduled broadcast every 3 hour(s)
Next send: in 3 hours
   Using bot 1/2 with token #0
OK! Bot already exists (or auto-added) in: -100...
Message sent to chat #1/2: -100...
Stealth delay between batches: 3 min
Waiting 4 hour(s) for next broadcast cycle...
```

---

## 🎯 Итоговая конфигурация для максимальной защиты:

| Компонент | Файл | Статус | Эффект |
|-----------|------|--------|--------|
| **Main Bot** | `main.py` | ✅ | Рассылка + Smart Restart |
| **Enhanced Watchdog** | `watchdog_enhanced.py` | ✅ | Авто-перезапуск + контроль сети |
| **Config System** | `config.json` | ✅ | Резервные токены + stealth mode |
| **Token Management** | `bot_token.txt` + `backup_tokens.txt` | ✅ | Failover при бане |
| **Network Handling** | Встроено в main.py | ✅ | Умные паузы после ошибок |

---

## 🚀 Команды для запуска:

### Быстрый старт (один терминал):
```bash
python main.py
```

### Максимальная защита (два терминала):
**Терминал 1:** `python watchdog_enhanced.py`  
**Терминал 2:** `python main.py`

---

## 📞 Нужна помощь?

Проверьте консоль на наличие этих индикаторов:
- ✅ `"OK! Bot already exists"` — Авто-добавление работает!
- ✅ `"Stealth mode ON!"` — Случайные задержки активны!  
- ✅ `"Backup tokens available for failover:"` — Резервные токены готовы!

**Если всё в порядке:** Бот будет работать стабильно и не баниться! 🛡️