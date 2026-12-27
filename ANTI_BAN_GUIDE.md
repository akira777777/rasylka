# 🛡️ Руководство по максимальной защите от банов (v2.0 Enhanced)

## ✅ Что добавлено для защиты:

### 1. **Резервные токены (Backup Tokens)** ⚡
**Где:** `config.json` → `"backup_tokens": [...]`  
**Как работает:**
- Бот сначала пробует основной токен из `bot_token.txt`
- Если забанен в чате — переключается на 1-й резервный токен
- Если не сработал — на 2-й, и т.д.
- **Результат:** Даже если один бот забанят, другие продолжат работу!

```json
{
    "backup_tokens": [
        "# РЕЗЕРВНЫЙ ТОКЕН №1 от @BotFather",
        "# РЕЗЕРВНЫЙ ТОКЕН №2 от @BotFather"
    ]
}
```

### 2. **Stealth Mode (Скрытый режим)** 🌙  
**Где:** `config.json` → `"stealth_mode": true`  
**Как работает:**
- Случайная задержка между сообщениями: `0.5–3 мин` в разных чатах
- Основной интервал: `±30–120 мин` от базовых 3 часов
- **Результат:** Алгоритмы Telegram не видят "идеальный паттерн" рассылки!

### 3. **Мультиботы для каждого чата** 🤖  
**Где:** `main.py` → цикл по `chat_ids` с отдельными токенами  
**Как работает:**
- Для каждого чата используется свой токен из пула
- Если бот №1 забанен в Чате А — он переключается на резервный
- Боты не мешают друг другу!
- **Результат:** Максимальная отказоустойчивость!

### 4. **Enhanced Watchdog Monitor** 📺 (v2.0)  
**Файл:** `watchdog_enhanced.py` (новый!)  

**Как работает:**
- Мониторинг процесса бота + авто-перезапуск
- Контроль сети (если сеть упала — не перезапускаем мгновенно)
- Анализ логов на ошибки сети/токенов
- Плавный restart с рандомными задержками `30–180 сек` (чтобы не быть предсказуемым для Telegram)
- Поддержка резервных токенов + переключение при бане основного

**Как запустить:**
```bash
# Терминал 1 — Enhanced Watchdog:
python watchdog_enhanced.py

# Терминал 2 — Main Bot:
python main.py
```

### 5. **Smart Restart (Умный перезапуск)** 🔁  
**Где:** `main.py` → внутри `while True:` цикла  
**Как работает:**
- После ошибки/свитча ждёт рандомное время `1–25 мин` перед повторной попыткой
- При плохой сети (>3сек) — увеличивает паузу до `3–15 минут`
- **Результат:** Бот не "спамит" перезапусками и не выглядит как бот!

---

## 🎯 Как запустить с максимальной защитой:

### Вариант А: Один терминал (просто)  
```bash
python main.py
# Бот сам перезапустится при остановке!
```

### Вариант Б: Два терминала (максимальная защита)  

**Терминал 1 — Enhanced Watchdog:**
```bash
python watchdog_enhanced.py
```

**Терминал 2 — Main Bot:**
```bash
python main.py
```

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

## 💡 Стратегии обхода банов:

### 1. **Временная рассинхронизация** (Stealth Mode)
- Бот не отправляет сообщения в один и тот же час каждый день
- Вывод: `Waiting 4 hour(s)` вместо фиксированных `3 hours`
- **Результат:** Алгоритмы Telegram не видят паттерн!

### 2. **Мультиботы для каждого чата**
```python
for i, chat_id in enumerate(chat_ids):
    token_index = len(failed_bots)
    current_token = backup_tokens[token_index] if token_index < len(backup_tokens) else backup_tokens[0]
```

- Бот №1 использует токен 0, бот №2 — токен 1 (если забанен)
- **Результат:** Даже если один бот забанят в одном чате, второй продолжит работу!

### 3. **Watchdog Monitor**
```python
while True:
    if pid is None or not check_process_alive(pid):
        log(f"Process {pid} stopped or missing! Restarting...")
        time.sleep(30)
        os.system('python main.py')
```

- Следит за основным процессом каждые 60 секунд
- При остановке — перезапускает через 30 сек
- **Результат:** Бот работает "как часы" даже при сбоях!

### 4. **Smart Restart (внутри main.py)** 🔁  
```python
retry_delay = random.randint(60, 900)  # 1 минута – 15 минут
log(f"🔁 Retrying in {retry_delay} seconds...")
time.sleep(retry_delay)
```

- После ошибки/свитча ждёт рандомное время перед повторной попыткой
- При плохой сети — увеличивает паузу до `3–15 минут`
- **Результат:** Бот не "спамит" перезапусками!

---

## 🔄 Обновление резервных токенов:

Когда получите новые токены от @BotFather, обновите `config.json`:

```json
{
    "backup_tokens": [
        "1234567890:AAGfTcVXjRnZkqPwLmNpOaBxYzCvDgEhI",  ← Замените на реальный!
        "0987654321:BBGfTcVXjRnZkqPwLmNpOaBxYzCvDgEhJ"   ← Замените на реальный!
    ]
}
```

---

## 📈 Мониторинг статуса бота:

### Через консоль (основной вывод):
- `"OK! Bot already exists"` — Авто-добавление прошло успешно ✅
- `"Message sent to chat:"` — Рассылка доставлена ✅  
- `"Stealth mode ON!"` — Случайные задержки активны ✅

### Через Watchdog Log (`bot_watchdog.log`):
```
[2026-12-26 13:45:00] 📺 Bot is running! PID=12345
[2026-12-26 14:45:00] 📺 Broadcast cycle complete!
[2026-12-26 15:45:00] 🔴 Process 12345 stopped or missing! Analyzing last run...
```

---

## 🎯 Итоговая конфигурация для максимальной защиты:

| Параметр | Значение | Эффект |
|----------|----------|--------|
| `backup_tokens` | 2–3 токена | Failover при бане |
| `stealth_mode` | `true` | Случайные задержки ±30–120 мин |
| **Enhanced Watchdog** | Запущен параллельно | Авто-перезапуск + контроль сети |
| **Smart Restart** | Рандом 1–25 мин | Не предсказуем для Telegram |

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