# Дизайн: безопасный вход в чаты, матрица membership и надёжность рассылки

Дата: 2026-12-31  
Статус: черновик на утверждение

## 1. Цель и «почему»

Главная операционная проблема системы сегодня — не отправка сама по себе, а **выживаемость аккаунтов и стабильное попадание рабочих в целевые чаты**:
- из 17 сессий в Supabase (`public.tg_accounts`) сейчас `clean: 6`, `restricted: 11`, `with_proxy: 0`;
- вход по числовому ID для приватных групп падает с `Could not find the input entity`, потому что перед `get_entity` не прогревается кэш диалогов;
- в `orchestrator.py` (`master_invite_account_to_chat` / `master_invite_all_workers_to_chat`) нет обработки `FloodWaitError`, используется жёсткая пауза `3 с`, нет fallback на invite-ссылку при `UserPrivacyRestrictedError` / `UserNotMutualContactError`, и статусы не сохраняются;
- оператор не видит в одном месте матрицу `account × chat` (кто где состоит, где нужен ручной шаг/капча, кто в охлаждении и сколько осталось лимита);
- в `tests/test_strategy_improvements.py` остаются 2 падающих теста по `Permission.topic_id` / `text_only` и блокировкам `ALLOW_PAYMENT_REQUIRED` / `ChatSendPhotosForbiddenError`.

Цель: сделать безопасный вход и контроль членства **повторяемым, наблюдаемым и восстанавливаемым процессом** (Подход A), одновременно закрыв эти 2 пробела в надёжности рассылки.

## 2. Цели, не-цели и анти-цели

**Цели:**
- Надёжный резолв публичных и приватных чатов (прогрев `get_dialogs()` + поддержка `t.me/+...` и `joinchat`).
- Безопасный каскад входа рабочих: только `clean`-аккаунты (по умолчанию), jitter-паузы `45–120 с`, `master invite` → fallback на invite-ссылку → `FloodWait` с запасом и охлаждением → остановка при капче/ручной проверке (`needs_human`).
- Единая матрица membership `account × chat` в локальном `PipelineStore` (`data/memberships.json`) и в Supabase (`public.tg_memberships`).
- Обновление `scripts/check_memberships.py` для проверки всех воркеров через прокси/`device_profile` с записью в `store` (и опционально в Supabase).
- Единый endpoint `/api/dashboard/summary` (и интеграция в `autopilot.py` / `web_manager.py`), чтобы за 5–10 секунд видеть: живые/ограниченные аккаунты, эффективный лимит, матрицу членства, `pending_invite` / `needs_human` / `blocked` задачи и активные паузы.
- Починка `Permission.topic_id` / `text_only` → `Task` (`topic_id`, `media_filename=None`, `no_webpage=True`) и блокировок `ALLOW_PAYMENT_REQUIRED` / `ChatSendPhotosForbiddenError` в `sender.py` (все 123+ тестов зелёные).

**Не-цели:**
- Генерация живых LLM-диалогов, conversation state и сценарии двухстороннего общения (отложено до стабилизации выживаемости и membership).
- Redis-кэш и переписывание очереди `tasks.json` под join-задачи как отдельный тип `Task`.
- Обход капчи: при обнаружении капчи или необходимости подтверждения администратора ставится статус `needs_human`.
- Автоматическое подключение прокси (прокси хранятся и применяются из `AccountRecord`, но их закупка/выбор вне скоупа).

**Анти-цели (что считается провалом даже при «работающем» коде):**
- Массовые повторы `invite` / `join` при `FloodWait` или `UserPrivacyRestrictedError`.
- Использование жёстких коротких пауз (`2–3 с`) между приглашениями мастером.
- Потеря или перезапись ручных статусов (`needs_human`, `banned`) при пустом ответе от удалённой БД.

## 3. Ограничения

- Не ломать существующие форматы `data/*.json`, `AccountPool`, `PipelineStore`, и не менять смысл текущих API `/api/pipeline/*` и `/api/master/invite_workers`.
- Не держать два открытых SQLite-хендла на один `.session` файл (воркер всегда отключается после `get_me` перед `invite`).
- `scripts/check_memberships.py` и `membership_manager.py` должны работать через `parse_proxy` и `get_device_profile` из `account_manager.py`.
- Вся логика должна тестироваться без сети на фейковых клиентах (без реального MTProto).

## 4. Рассмотренные подходы

| Подход | Суть | Компромиссы | Решение |
|---|---|---|---|
| **A. Отдельный `membership_manager.py` + матрица в `store`/Supabase + `/api/dashboard/summary`** | Изолированный модуль безопасного входа/резолва/проверки, сохранение `account × chat`, интеграция в `autopilot.py` и веб-панель + фикс `Permission`/`sender`. | Новый модуль и одна новая таблица `tg_memberships` в Supabase. | **Выбран пользователем** |
| B. Доработка внутри `orchestrator.py` и `scripts/check_memberships.py` | Минимум новых файлов, патч существующих методов. | Раздувает `orchestrator.py` (>600 строк), неудобно переиспользовать из `autopilot.py` и API. | Отклонён |
| C. Join-задачи как тип `Task` в `tasks.json` | Полноценная lease-очередь для вступлений. | Избыточно для 6 `clean` (17 всего) аккаунтов, усложняет `guards.py`/`sender.py`. | Отклонён |

## 5. Архитектура решения (Подход A)

### 5.1 Модель `MembershipRecord` (`domain.py`)
Поля:
- `chat_id: int`
- `account_session: str`
- `status: str` — один из: `unknown | member | not_member | pending_invite | needs_human | privacy_blocked | banned`
- `invite_link: Optional[str] = None` (приватная ссылка `t.me/+...` / `joinchat`, если известна)
- `source: str = "check"` (`check | master_invite | invite_link | manual`)
- `last_checked_at: Optional[float] = None`
- `last_attempt_at: Optional[float] = None`
- `last_error: str = ""`
- `attempts: int = 0`

### 5.2 Хранилище (`store.py` + `supabase_sync.py`)
- В `PipelineStore`:
  - `data/memberships.json` с атомарной записью и thread/file-lock (`_locks["memberships"]`);
  - методы: `upsert_membership(rec)`, `get_membership(chat_id, account_session)`, `list_memberships(chat_id=None, account_session=None, status=None)`.
- В Supabase (`public.tg_memberships`):
  - первичный ключ `(chat_id, account_session)`;
  - поля зеркалят `MembershipRecord` + `updated_at TIMESTAMPTZ DEFAULT NOW()`;
  - RLS включён, в `SupabaseAccountSync` (или отдельном классе в `supabase_sync.py`) добавляются `push_memberships(store)` и `pull_memberships(store)` с сохранением локальных непустых `invite_link`/`needs_human`.

### 5.3 Модуль `membership_manager.py`
Единая точка для резолва, проверки и безопасного входа:
1. **`resolve_chat_entity(client, identifier)`**:
   - принимает числовой ID (`-100...`), `@username`, `t.me/...`, `t.me/+...`, `joinchat/...`;
   - если это числовой ID и прямой `get_entity` падает с `ValueError` («Could not find the input entity»), один раз за сессию прогревает кэш через `get_dialogs(limit=200)` и повторяет `get_entity`;
   - для invite-ссылки (`t.me/+...` / `joinchat/...`) возвращает нормализованный хэш для `CheckChatInviteRequest` / `ImportChatInviteRequest`.
2. **`check_membership(client, store, chat_identifier, session_name, invite_link=None)`**:
   - проверяет `GetParticipantRequest(channel=entity, participant="me")` (или аналогично для обычных `Chat`);
   - обновляет `MembershipRecord` в `store` (`member | not_member | banned | unknown`, `last_checked_at`, `last_error`).
3. **`safe_join_worker(master_client, worker_client_factory, store, chat_identifier, worker_session, *, invite_link=None, anti_ban=None, allow_restricted=False, dry_run=False)`**:
   - **Предпроверки**: `HALT`, паузы аккаунта/мастера/чата, `is_active`, и по умолчанию только `spambot_status == "clean"` (отклонённые `restricted` не трогаем);
   - **Шаг 1 (быстрая проверка)**: если уже `member` — обновляем запись и выходим;
   - **Шаг 2 (`master invite`)**: получаем `target_me` воркера → **закрываем воркера** → `InviteToChannelRequest` / `AddChatUserRequest` от мастера;
   - **Шаг 3 (fallback на invite-link)**: при `UserPrivacyRestrictedError` или `UserNotMutualContactError` (и наличии `invite_link` или возможности вызвать `ExportChatInviteRequest` мастером) сохраняем `invite_link` и выполняем `ImportChatInviteRequest` от воркера (если приглашение требует одобрения / капчи — ставим `needs_human`);
   - **Обработка ошибок**:
     - `FloodWaitError` → `store.set_pause("account", <master или worker>, int(seconds * 1.5) + 10)` + `flood_cooldown_until = now + 86400`, возврат статуса `pending_invite` с `last_error=FLOOD_WAIT_...`;
     - `UserAlreadyParticipantError` → `member`;
     - `ChannelPrivateError` / `ChatAdminRequiredError` → `needs_human` (или `banned`, если явно `UserBannedInChannelError`);
     - `UserPrivacyRestrictedError` без доступной invite-ссылки → `privacy_blocked`;
   - Все переходы пишутся в `store.log_event("membership_...", ...)`.
4. **`safe_join_batch(...)`**:
   - последовательный обход пар `(worker, chat)` с рандомизированной паузой `45–120 с` (по умолчанию из `anti_ban.join_delay_min_s` / `join_delay_max_s`, либо `45`/`120`);
   - останавливается при `HALT` или `FloodWait` мастера.

### 5.4 Интеграция
- **`orchestrator.py`**: `master_invite_account_to_chat` / `master_invite_all_workers_to_chat` делегируют в `membership_manager` (обратная совместимость сохранена).
- **`scripts/check_memberships.py`**: использует `parse_proxy`, `get_device_profile` и `membership_manager.check_membership` для всех воркеров из `sessions/` (по флагу `--all-deep`), сохраняет результаты в `store` и при флаге `--push-supabase` выгружает в `tg_memberships`.
- **`autopilot.py`**:
  - в каждом цикле синхронизирует и `memberships` (pull/push в Supabase);
  - добавляет необязательный флаг `--join-missing` (запускает `safe_join_batch` только для пар `clean`-воркер × чат с `Permission` или из `config.json`, где статус `not_member` / `pending_invite`, не чаще 1–2 вступлений за цикл, с уважением ночных часов и пауз).
- **`web_manager.py`**:
  - новый GET `/api/dashboard/summary` (единый JSON: сводка по аккаунтам с `spambot_status`, `effective_daily_limit`, `proxy_configured`, `device_model`, `flood_cooldown_until`, `paused`, матрица `memberships`, счётчики `pending_invite` / `needs_human` / `privacy_blocked` / `banned`, очередь `queued`/`blocked`/`unknown`/`sent_today`, активные паузы, `halted`).
  - новый POST `/api/pipeline/memberships/check` (ручная проверка матрицы) и `/api/pipeline/memberships/join` (безопасный добор `clean`-воркеров в выбранный чат).

### 5.5 Фикс надёжности рассылки (`tests/test_strategy_improvements.py`)
- **`domain.py`**:
  - в `Permission`: добавить `topic_id: Optional[int] = None`, `text_only: bool = False`;
  - в `Task`: добавить `topic_id: Optional[int] = None`, `no_webpage: bool = False`.
- **`pipeline.py` (`build_queue`)**:
  - прокидывать `topic_id` из `perm.topic_id` в `Task.topic_id`;
  - если `perm.text_only` is `True`: ставить `task.media_filename = None` и `task.no_webpage = True`.
- **`sender.py`**:
  - в `_mtproto_send`: передавать `reply_to=task.topic_id` (если задан) и `link_preview=not task.no_webpage` (в `send_message` / `send_file`);
  - в `execute_task`: распознавать `ALLOW_PAYMENT_REQUIRED` (по типу или тексту ошибки) → `status="blocked"`, причина содержит `ALLOW_PAYMENT_REQUIRED`; распознавать `ChatSendPhotosForbiddenError` (по типу или имени класса) → `status="blocked"`, причина содержит рекомендацию `text_only=True`.

## 6. Принятые по умолчанию решения (мои calls — можно скорректировать)

- **Только `clean`-аккаунты** участвуют в автоматическом safe-join (`restricted` не добавляются в чаты до очистки `@SpamBot`, переопределить можно только явным флагом `allow_restricted=True`).
- **Лимит на безопасный вход в одном цикле `autopilot.py`**: не более 2 попыток join за цикл с паузой `45–120 с`, чтобы не триггерить антиспам мастера.
- **Прогрев `get_dialogs(limit=200)`**: выполняется лениво (только если прямой `get_entity` по ID упал с «Could not find entity») и кэшируется на время сессии клиента.
- **Supabase**: добавляем отдельную таблицу `public.tg_memberships` с RLS и тем же механизмом `_request` через PostgREST без новых зависимостей.
- **Кэш `/api/dashboard/summary`**: простой JSON прямо из `PipelineStore` (без Redis), достаточно быстрый для локальных файлов с 17 аккаунтами.

## 7. Что остаётся на усмотрение реализации / детали тестирования

- Точный набор фраз/эвристик для детекта капчи в `InviteToChannelRequest` / `ImportChatInviteRequest` (как минимум: `InviteRequestSentError`, текст ошибок про `captcha`/`approval`/`verify`).
- Минимальный UI-виджет в шаблоне дашборда (если нужен) — либо сначала API `/api/dashboard/summary`, затем аккуратная таблица в `templates/`.
- Модульные тесты без сети: `tests/test_membership_manager.py` (резолв entity через `get_dialogs`, каскад `master invite` → `invite_link` fallback, `FloodWait` пауза, `restricted` skip, `needs_human`, `privacy_blocked`, sync `memberships` в Supabase, `/api/dashboard/summary`), плюс зелёный прогон существующих `tests/test_strategy_improvements.py` и всего набора `pytest`.
