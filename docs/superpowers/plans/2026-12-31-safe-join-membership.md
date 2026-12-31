# Safe Join, Membership Matrix & Broadcast Reliability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a repeatable, observable safe-join and `account × chat` membership system (with Supabase sync and `/api/dashboard/summary`), and fix the 2 failing reliability tests (`Permission.topic_id`/`text_only` and `ALLOW_PAYMENT_REQUIRED` / `ChatSendPhotosForbiddenError` blocking).

**Architecture:** Extract chat resolution, membership checks, and safe-join cascade (`get_dialogs` cache warm → `master invite` → `invite_link` fallback → `FloodWait` cooldown / `needs_human`) into a focused `membership_manager.py` backed by `PipelineStore` (`data/memberships.json`) and Supabase (`public.tg_memberships`). Wire it into `orchestrator.py`, `scripts/check_memberships.py`, `autopilot.py`, and `web_manager.py`, while patching `domain.py`, `pipeline.py`, and `sender.py` for forum topics, text-only chats, and hard error blocks.

**Tech Stack:** Python 3.13, Telethon, Flask/waitress, Supabase PostgREST (`urllib`), pytest.

**Spec:** [2026-12-31-safe-join-membership-design.md](file:///c:/Projects/telegram-broadcast/docs/superpowers/specs/2026-12-31-safe-join-membership-design.md)

## Global Constraints

- Preserve existing `data/*.json` formats, `AccountPool`, `PipelineStore`, and `/api/pipeline/*` + `/api/master/invite_workers` contracts.
- Never keep two SQLite handles open on the same `.session` file (worker always disconnects after `get_me` before `master` invite).
- Do not add new third-party dependencies (use stdlib + existing `telethon`, `flask`, `pytest`).
- Do not silently auto-join `restricted` accounts (default `allow_restricted=False`, only `spambot_status == "clean"`).
- Default `safe_join_batch` delay is randomized `45–120 s` (configurable via `anti_ban.join_delay_min_s` / `join_delay_max_s`).
- All unit tests run offline with fake clients (no real MTProto calls).

## Review Focus

- `Permission.from_dict` / `Task.from_dict` loading older JSON entries without `topic_id`, `text_only`, or `no_webpage` must default cleanly without `TypeError`.
- `resolve_chat_entity` called with a numeric ID already cached vs. missing from Telethon cache must warm `get_dialogs(limit=200)` at most once per client session, not on every chat.
- `SupabaseAccountSync.pull_memberships` receiving empty/stale remote rows must not overwrite local `needs_human`, `banned`, or non-empty `invite_link`.
- `safe_join_worker` must handle `FloodWaitError` on *either* the master client or the worker client by pausing the offending account with `int(seconds * 1.5) + 10` and setting `flood_cooldown_until = now + 86400`.
- `/api/dashboard/summary` must return valid JSON even when `memberships.json` does not exist yet or `tasks.json` is empty.

---

### Task 1: Fix `Permission`/`Task` fields and `sender.py` hard blocks

**Files:**
- Modify: `domain.py` (`Permission`, `Task`)
- Modify: `pipeline.py` (`build_queue`)
- Modify: `sender.py` (`execute_task`, `_mtproto_send`)
- Test: `tests/test_strategy_improvements.py`

**Interfaces:**
- Produces:
  - `Permission.topic_id: Optional[int] = None`, `Permission.text_only: bool = False`
  - `Task.topic_id: Optional[int] = None`, `Task.no_webpage: bool = False`
  - `execute_task` returns `SendResult("blocked", ...)` containing `"ALLOW_PAYMENT_REQUIRED"` or `"text_only=True"` for those errors.

- [ ] **Step 1: Verify the two target tests currently fail**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_strategy_improvements.py -v`
  Expected: 2 FAIL (`TypeError` on `topic_id`, `AssertionError: 'failed' == 'blocked'`).
- [ ] **Step 2: Add `topic_id`, `text_only` to `Permission` and `topic_id`, `no_webpage` to `Task` in `domain.py`, plus backward-compat test assertions**
  - Add fields with defaults (`None` / `False`).
  - Update `pipeline.py:build_queue` so `task.topic_id = perm.topic_id`; when `perm.text_only` is `True`, set `task.media_filename = None` and `task.no_webpage = True`.
  - Update `sender.py:_mtproto_send` to pass `reply_to=task.topic_id` when set and `link_preview=not task.no_webpage`.
  - Update `sender.py:execute_task` to treat `ALLOW_PAYMENT_REQUIRED` (in exception text or class name) and `ChatSendPhotosForbiddenError` (by class/type name) as `status="blocked"`, with `ALLOW_PAYMENT_REQUIRED` or `text_only=True` in `block_reason`/`reason`.
- [ ] **Step 3: Add backward-compat check for old JSON dicts without new fields**
  Assert `Permission.from_dict({"chat_id": -1001, "account_session": "w"}).topic_id is None` and `.text_only is False`; same for `Task.from_dict(...)` (in `tests/test_strategy_improvements.py`).
- [ ] **Step 4: Run tests**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_strategy_improvements.py -v`
  Expected: PASS (3/3).

---

### Task 2: `MembershipRecord` in `domain.py`, `PipelineStore`, and Supabase `tg_memberships`

**Files:**
- Modify: `domain.py` (add `MEMBERSHIP_STATUSES`, `MembershipRecord`)
- Modify: `store.py` (add `memberships` lock, `upsert_membership`, `get_membership`, `list_memberships`)
- Modify: `supabase_sync.py` (add `push_memberships`, `pull_memberships` with local `needs_human`/`banned`/`invite_link` preservation)
- Test: `tests/test_membership_manager.py`

**Interfaces:**
- Produces:
  - `MEMBERSHIP_STATUSES = ("unknown", "member", "not_member", "pending_invite", "needs_human", "privacy_blocked", "banned")`
  - `MembershipRecord(chat_id: int, account_session: str, status: str = "unknown", invite_link: Optional[str] = None, source: str = "check", last_checked_at: Optional[float] = None, last_attempt_at: Optional[float] = None, last_error: str = "", attempts: int = 0)`
  - `PipelineStore.upsert_membership(rec: MembershipRecord) -> MembershipRecord`
  - `PipelineStore.get_membership(chat_id: int, account_session: str) -> Optional[MembershipRecord]`
  - `PipelineStore.list_memberships(chat_id: Optional[int] = None, account_session: Optional[str] = None, status: Optional[str] = None) -> list[MembershipRecord]`
  - `SupabaseAccountSync.push_memberships(store) -> int`
  - `SupabaseAccountSync.pull_memberships(store, preserve_local_defaults: bool = True) -> int`

- [ ] **Step 1: Write failing tests for store persistence and `pull_memberships` preservation**
  In `tests/test_membership_manager.py`: test `upsert_membership` / `get_membership` / `list_memberships` filters, empty `memberships.json` defaulting to `[]`, and `pull_memberships` not overwriting local `needs_human`, `banned`, or non-empty `invite_link`.
- [ ] **Step 2: Run tests to verify failure**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_membership_manager.py -v`
  Expected: FAIL (`ImportError: MembershipRecord`).
- [ ] **Step 3: Implement `MembershipRecord`, `PipelineStore` methods, and `SupabaseAccountSync` membership methods**
  Use `_atomic_write_json` and a `"memberships"` file lock in `store.py`; upsert via `/rest/v1/tg_memberships?on_conflict=chat_id,account_session` in `supabase_sync.py`.
- [ ] **Step 4: Run tests and create `public.tg_memberships` table in Supabase**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_membership_manager.py -v`
  Apply SQL `CREATE TABLE IF NOT EXISTS public.tg_memberships (...)` with RLS via `supabase_mcp:execute_sql`.

---

### Task 3: Create `membership_manager.py`

**Files:**
- Create: `membership_manager.py`
- Test: `tests/test_membership_manager.py`

**Interfaces:**
- Consumes: `MembershipRecord` (`domain.py`), `PipelineStore` (`store.py`).
- Produces:
  - `parse_invite_hash(identifier: str) -> Optional[str]`
  - `resolve_chat_entity(client, identifier) -> tuple[Optional[object], Optional[str]]` (returns `(entity, invite_hash)`; warms `get_dialogs(limit=200)` at most once per client instance when numeric ID lookup fails with `ValueError`)
  - `check_membership(client, store, chat_identifier, session_name, invite_link=None) -> MembershipRecord`
  - `safe_join_worker(master_client, worker_client_factory, store, chat_identifier, worker_session, *, invite_link=None, anti_ban=None, allow_restricted=False, dry_run=False) -> MembershipRecord`
  - `safe_join_batch(master_client, worker_client_factory, store, pairs: Sequence[tuple[str, object]], *, anti_ban=None, allow_restricted=False, dry_run=False, max_joins: Optional[int] = None, sleep_fn=asyncio.sleep) -> dict`

- [ ] **Step 1: Write failing tests in `tests/test_membership_manager.py`**
  Cover:
  - `resolve_chat_entity` warms `get_dialogs(limit=200)` once per client when `get_entity(-100123)` raises `ValueError`, then succeeds; second numeric lookup does NOT call `get_dialogs` again.
  - `parse_invite_hash` extracts hash from `https://t.me/+AbCd` and `https://t.me/joinchat/XyZ`.
  - `safe_join_worker` skips `restricted` account (`allow_restricted=False`).
  - `safe_join_worker` disconnects worker after `get_me` before master invite.
  - `safe_join_worker` falls back to `invite_link` / `ImportChatInviteRequest` on `UserPrivacyRestrictedError`, and sets `privacy_blocked` when no link is available.
  - `safe_join_worker` handles `FloodWaitError` on master *and* on worker: sets `store.set_pause("account", <offender>, int(seconds * 1.5) + 10)` and `flood_cooldown_until`.
  - `safe_join_worker` sets `needs_human` on `InviteRequestSentError` / captcha-like error text.
  - `safe_join_batch` respects `max_joins`, randomizes sleep within `[45, 120]`, and stops immediately on `HALT` or master `FloodWaitError`.
- [ ] **Step 2: Run tests to verify failure**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_membership_manager.py -v`
  Expected: FAIL (`ModuleNotFoundError: membership_manager`).
- [ ] **Step 3: Implement `membership_manager.py`**
  Keep MTProto imports optional/guarded with name-based fallbacks so fake tests work without real Telethon exceptions, while real Telethon errors are handled natively.
- [ ] **Step 4: Run tests**
  Run: `.venv\Scripts\python.exe -m pytest tests/test_membership_manager.py -v`
  Expected: PASS.

---

### Task 4: Wire into `orchestrator.py`, `scripts/check_memberships.py`, `autopilot.py`, and `web_manager.py`

**Files:**
- Modify: `orchestrator.py` (`master_invite_account_to_chat`, `master_invite_all_workers_to_chat` delegate to `membership_manager`)
- Modify: `scripts/check_memberships.py` (use `parse_proxy`, `get_device_profile`, `check_membership`, flags `--all-deep`, `--push-supabase`)
- Modify: `autopilot.py` (sync `memberships` pull/push in `run_cycle`, optional `--join-missing` capped at 2 joins/cycle)
- Modify: `web_manager.py` (add `GET /api/dashboard/summary`, `POST /api/pipeline/memberships/check`, `POST /api/pipeline/memberships/join`)
- Test: `tests/test_membership_manager.py` (add test for `/api/dashboard/summary` with empty store and populated store)

**Interfaces:**
- Produces:
  - `GET /api/dashboard/summary` returning `{halted, accounts, memberships, membership_counts, queue_counts, pauses}`
  - `POST /api/pipeline/memberships/check` (triggers `check_membership` via master/worker pool)
  - `POST /api/pipeline/memberships/join` (triggers `safe_join_batch` for `clean` workers)

- [ ] **Step 1: Add failing test for `GET /api/dashboard/summary` on empty store**
  Assert HTTP 200 and keys `halted`, `accounts`, `memberships`, `membership_counts`, `queue_counts`, `pauses`.
- [ ] **Step 2: Run test to verify failure**
  Expected: 404.
- [ ] **Step 3: Implement wiring in `orchestrator.py`, `scripts/check_memberships.py`, `autopilot.py`, and `web_manager.py`**
  - In `web_manager.py`, follow existing auth decorator pattern used on `/api/pipeline/*`.
  - In `autopilot.py`, pull/push `memberships` alongside `accounts`, and only run `safe_join_batch(..., max_joins=2)` when `live=True` and `join_missing=True`.
- [ ] **Step 4: Run full verification**
  Run: `.venv\Scripts\python.exe -m pytest -q`
  Run: `.venv\Scripts\python.exe autopilot.py --once`
  Expected: **all tests pass (0 failures)** and `autopilot.py --once` reports `memberships_pulled` / `memberships_pushed`.

---

## Self-Review Check
- Spec coverage: every section of `2026-12-31-safe-join-membership-design.md` maps to Tasks 1–4.
- Type/name consistency: `MembershipRecord`, `MEMBERSHIP_STATUSES`, `resolve_chat_entity`, `check_membership`, `safe_join_worker`, `safe_join_batch`, `push_memberships`, `pull_memberships`, `/api/dashboard/summary` match across tasks.
- Review Focus: all 5 items have explicit tests inside Tasks 1, 2, 3, and 4.
- Dependencies: Tasks 1 and 2 are independent; Task 3 depends on Task 2; Task 4 depends on Tasks 1–3.
