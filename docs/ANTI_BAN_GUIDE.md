

# 🛡️ Руководство по максимальной защите от банов (Telethon Multi-Account)

## ✅ Что реализовано для защиты:

### 1. **Мультиаккаунтная архитектура** 🤖
**Где:** `account_manager.py` + `orchestrator.py`
**Как работает:**
- Несколько Telethon аккаунтов (.session файлы) в пуле
- Один **мастер-аккаунт** — только управляет членством (вступает в чаты, приглашает рабочих)
- **Рабочие аккаунты** — только рассылают сообщения
- Чат закрепляется за одним рабочим аккаунтом (нет дублей)
- При бане/лимите аккаунт временно выводится из ротации
- **Результат:** Даже если один аккаунт забанят, остальные продолжают работу!

### 2. **Дневные лимиты** 📊
**Где:** `config.json` → `"anti_ban"` секция
```json
"anti_ban": {
    "daily_limit_per_account": 25,
    "max_daily_messages_total": 200,
    ...
}
```
**Как работает:**
- Каждый рабочий аккаунт не превышает `daily_limit_per_account` в сутки
- Сумма всех отправок не превышает `max_daily_messages_total`
- Лимиты сбрасываются автоматически раз в сутки
- Мастер-аккаунт **не учитывается** в лимитах (он не рассылает)

### 3. **Stealth Mode (Скрытый режим)** 🌙
**Где:** `config.json` → `"stealth_mode": true`
**Как работает:**
- Случайная задержка между сообщениями: `pause_between_messages` ± `random_jitter_seconds`
- В legacy-режиме `interval_hours` варьируется с джиттером `cycle_jitter = max(60, random_jitter_seconds)` (диапазон от `-cycle_jitter` до `+2*cycle_jitter` сек)
- По умолчанию `python main.py` работает в **конвейерном DRY-RUN режиме**; реальная отправка включается только через `BROADCAST_LIVE=1`

### 4. **Cooldown, Ротация и Защита от спам-ограничений** ⏸️
**Где:** `guards.py` + `sender.py` (конвейер) и `orchestrator.py` (legacy)
**Как работает:**
- При `FloodWaitError` / `FloodPremiumWaitError` / `FloodTestPhoneWaitError` ожидание Telegram **никогда не урезается** (`seconds + 5` в оркестраторе; пауза аккаунта в `data/pauses.json` в конвейере)
- При `SLOWMODE_WAIT` ставится пауза на конкретный чат в `data/pauses.json`
- При `PeerFloodError` / `UserRestrictedError` аккаунт в конвейере помечается `spambot_status="restricted"` и ставится на паузу 24 ч
- При `UnauthorizedError` / `UserDeactivatedBanError` / `PhoneNumberBannedError` аккаунт деактивируется (`is_active=False`)
- В legacy-оркестраторе временный `FloodWaitError` (429) НЕ деактивирует аккаунт навсегда; порог деактивации по подряд ошибкам — `anti_ban.max_consecutive_failures` (в текущем `config.json`: `3`)
- Конвейер дополнительно проверяет: `HALT`, `owner_consent`, `spambot_status`, активное `Permission`, `human_check_status` (`not_required` / `verified`), отпечаток утверждённой кампании (`approved_fingerprint`) и `random_id`

### 5. **Enhanced Watchdog Monitor** 📺
**Файл:** `watchdog_enhanced.py`
**Как работает:**
- Мониторинг процесса `main.py` по PID + проверке cmdline + авто-перезапуск
- Уважает файл `HALT` (не перезапускает остановленного оператором бота)
- Circuit breaker: не более 5 перезапусков за 15 минут
- Контроль TCP-доступности Telegram DC
- Чтение хвоста `broadcast_bot.log` без загрузки всего файла в память
- Плавный restart с задержкой `30-180 сек`
- **Как запустить:**
```powershell
# Терминал 1 — Enhanced Watchdog:
python watchdog_enhanced.py

# Терминал 2 — Main Bot:
python main.py
```

### 6. **Персистентное состояние** 💾
**Файлы:**
- Конвейер: `data/` (`registry.json`, `candidates.json`, `campaigns.json`, `tasks.json`, `pauses.json`, `events.json`) с атомарной записью и межпроцессными lock-файлами
- Legacy: `account_state.json`, `orchestrator_state.json`
**Важно:** не храните `data/` и `sessions/` внутри OneDrive/Dropbox. Для резервных копий используйте `python scripts/backup_state.py`.

### 7. **Ночной режим** 🌙
**Где:** `config.json` → `anti_ban.avoid_night_sending: true`
**Как работает:**
- В часы с `stealth_hours_start` (22) до `stealth_hours_end` (8) отправка приостанавливается
- Бот просто ждёт до утра, не потребляя лимиты

---

## 🎯 Как запустить с максимальной защитой:

### Вариант А: Один терминал (только бот, без авто-перезапуска)
```powershell
python main.py           # DRY-RUN по умолчанию
# Для реальной отправки:
# $env:BROADCAST_LIVE = "1"; python main.py
```

> Внутри `main.py` нет встроенного watchdog — для авто-перезапуска запускайте `watchdog_enhanced.py` отдельным терминалом (Вариант Б).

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

### Основной бот (main.py):
```
==================================================
Запуск Telegram Broadcast Bot v4.0 (Multi-Account Telethon)
==================================================
Конфигурация: чаты=12, интервал=4.0 ч, stealth=True, аккаунты=3, медиа=media_preview.pdf
Начинаем цикл рассылки (12 чатов, 3 аккаунтов)....
Сообщение в чат -1001599443406 через Worker 1
Сообщение в чат -1001567135477 через Worker 2
...
Цикл завершён: успешно 12 из 12.
Следующая рассылка через 245.3 минут...
```

### Watchdog (watchdog_enhanced.py):
```
[2026-12-30 13:45:00] 📺 🛡️ Enhanced Watchdog started! Monitoring main.py...
[2026-12-30 13:45:01] 📺 Bot is running! PID=12345
[2026-12-30 14:45:00] 📺 Broadcast cycle complete!
```

---

## 💡 Стратегии обхода банов:

### 1. **Распределение нагрузки** (Multi-Account)
```python
# В orchestrator.py — pick_account()
# Выбирает наименее загруженного активного аккаунта вне cooldown
candidates.sort(key=lambda a: a.daily_sent)
return candidates[0]
```
- Каждый чат "принадлежит" одному аккаунту
- Нагрузка распределяется равномерно

### 2. **Временная рассинхронизация** (Stealth Mode)
- Бот не отправляет сообщения в один и тот же час каждый день
- Вывод: `Waiting 4.2 hour(s)` вместо фиксированных `4 hours`
- **Результат:** Алгоритмы Telegram не видят паттерн!

### 3. **Изоляция мастер-аккаунта**
- Мастер только вступает в чаты и приглашает рабочих
- Мастер **не рассылает** сообщения — его не банят за спам
- Рабочие аккаунты можно менять, мастер остаётся

### 4. **Умный перезапуск** (Watchdog)
```python
# watchdog_enhanced.py
delay = random.randint(30, 180)
time.sleep(delay)  # перед перезапуском
```
- Не перезапускает мгновенно при сбое сети
- Рандомная задержка делает поведение непредсказуемым

---

## 📈 Мониторинг статуса бота:

### Через веб-дашборд (http://127.0.0.1:8081):
- Запуск: `python run_web.py` (использует `waitress`, если установлен)
- Healthcheck (без токена): `http://127.0.0.1:8081/api/health`
- Статус запуска (PID, alive), активные аккаунты, мастер-аккаунт, конвейер и логи

### Через API:
```bash
curl -H "X-API-Key: your_token" http://127.0.0.1:8081/api/status
curl -H "X-API-Key: your_token" http://127.0.0.1:8081/api/orchestrator/stats
```

### Через логи (с ротацией 10 МБ × 5):
- `broadcast_bot.log` — основной лог бота и модулей
- `bot_watchdog.log` — лог watchdog'а

---

## 🎯 Текущая конфигурация `config.json`:

| Параметр | Значение | Эффект |
|----------|----------|--------|
| `daily_limit_per_account` | `15` | Не перегружаем один аккаунт |
| `max_daily_messages_total` | `80` | Глобальный потолок |
| `stealth_mode` | `true` | Случайный джиттер (`random_jitter_seconds: 45`) |
| `avoid_night_sending` | `true` | Ночной режим 22:00–08:00 (`Europe/Belgrade`) |
| `account_cooldown_seconds` | `900` | Пауза 15 мин при ошибке |
| `max_consecutive_failures` | `3` | Порог деактивации в legacy-оркестраторе |
| **Enhanced Watchdog** | Отдельный терминал | Авто-перезапуск + контроль сети + `HALT` |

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
- ✅ `Начинаем цикл рассылки (N чатов, M аккаунтов)` — мультиаккаунт работает
- ✅ `stealth=True` — случайные задержки активны
- ✅ `Enhanced Watchdog started!` — watchdog мониторит процесс
- ✅ `Аккаунт X на паузе` — cooldown срабатывает при ошибках

**Если всё в порядке:** Бот будет работать стабильно и не баниться! 🛡️