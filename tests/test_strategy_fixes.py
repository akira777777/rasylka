import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.errors import ChatWriteForbiddenError, FloodWaitError

from account_manager import AccountPool
from domain import AccountRecord, Campaign, Permission, Task, make_publish_key
from guards import pre_send_check
from orchestrator import AccountOrchestrator
from pipeline import approve_campaign
from sender import run_queue
from store import PipelineStore
import watchdog_enhanced


def _setup_pool(tmp_path, monkeypatch):
    state_file = tmp_path / "account_state.json"
    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(state_file))
    pool.add_account("tg_session", "tg_session.session", is_master=True, daily_limit=15)
    pool.add_account("w1", "w1.session", is_master=False, daily_limit=15)
    pool.add_account("w2", "w2.session", is_master=False, daily_limit=15)
    monkeypatch.setattr("orchestrator.account_pool", pool)
    monkeypatch.setattr("orchestrator.load_config", lambda: {"anti_ban": {
        "daily_limit_per_account": 15,
        "max_daily_messages_total": 80,
        "flood_wait_backoff_seconds": 600,
        "max_consecutive_failures": 3,
        "account_cooldown_seconds": 900,
        "random_jitter_seconds": 45,
        "avoid_night_sending": False,
    }})
    orch = AccountOrchestrator(state_file=tmp_path / "orch_state.json")
    return pool, orch, state_file


def test_pool_get_available_excludes_master(tmp_path, monkeypatch):
    pool, _, _ = _setup_pool(tmp_path, monkeypatch)
    # Remove workers — only master remains
    pool.accounts = [a for a in pool.accounts if a.is_master]
    assert pool.get_available_account() is None


def test_stats_excludes_master_daily_sent(tmp_path, monkeypatch):
    pool, orch, _ = _setup_pool(tmp_path, monkeypatch)
    master = next(a for a in pool.accounts if a.is_master)
    w1 = next(a for a in pool.accounts if a.session_name == "w1")
    master.daily_sent = 99
    w1.daily_sent = 4
    assert orch.get_stats()["total_sent_today"] == 4


def test_send_to_chat_persists_state_and_does_not_truncate_flood_wait(tmp_path, monkeypatch):
    pool, orch, state_file = _setup_pool(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)

    async def run():
        # 1) Success persists daily_sent
        monkeypatch.setattr(orch, "_get_client", AsyncMock(return_value=object()))
        monkeypatch.setattr(orch, "_send", AsyncMock(return_value=None))
        assert await orch.send_to_chat(-1001, "hi", max_retries=2) is True
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        sent_by_name = {item["session_name"]: item["daily_sent"] for item in saved}
        assert sent_by_name["w1"] == 1

        # 2) FloodWait 1800s must NOT be truncated to flood_wait_backoff=600
        fw = FloodWaitError(request=None, capture=1800)
        monkeypatch.setattr(orch, "_send", AsyncMock(side_effect=fw))
        before = time.time()
        assert await orch.send_to_chat(-1002, "hi", max_retries=1) is False
        # Load balancing picks least-used worker (w2: 0 sent vs w1: 1 sent)
        assert orch.account_cooldowns["w2"] >= before + 1800

    asyncio.run(run())


def test_max_consecutive_failures_from_config(tmp_path, monkeypatch):
    pool, orch, _ = _setup_pool(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(orch, "_get_client", AsyncMock(return_value=object()))
    monkeypatch.setattr(orch, "_send", AsyncMock(side_effect=ChatWriteForbiddenError(request=None)))

    w1 = next(a for a in pool.accounts if a.session_name == "w1")
    for i in range(3):
        orch.clear_cooldown("w1")
        w1.banned_in_chats.clear()
        asyncio.run(orch.send_to_chat(-10010 - i, "hi", max_retries=1))
    assert w1.failure_count == 3
    assert w1.is_active is False


def test_discover_sessions_updates_daily_limit(tmp_path, monkeypatch):
    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))
    (tmp_path / "w1.session").write_bytes(b"")
    pool.add_account("w1", str(tmp_path / "w1.session"), daily_limit=30)
    monkeypatch.setattr("account_manager.load_config", lambda: {
        "sessions_dir": str(tmp_path),
        "anti_ban": {"daily_limit_per_account": 12},
    })
    pool.discover_sessions()
    assert pool.accounts[0].daily_limit == 12


def test_rebalance_skips_banned_account(tmp_path, monkeypatch):
    pool, orch, _ = _setup_pool(tmp_path, monkeypatch)
    w1 = next(a for a in pool.accounts if a.session_name == "w1")
    w1.ban_in_chat(-1001)
    orch.chat_to_account = {-1001: "w1", -1002: "w1"}
    orch.rebalance_chats()
    assert orch.get_account_for_chat(-1001) == "w2"


def test_store_corrupt_json_raises_instead_of_returning_empty(tmp_path):
    store = PipelineStore(data_dir=str(tmp_path / "data"), halt_file=str(tmp_path / "HALT"))
    (tmp_path / "data" / "tasks.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        store.list_tasks()


def test_run_queue_connect_error_requeues_instead_of_unknown(tmp_path):
    store = PipelineStore(data_dir=str(tmp_path / "data"), halt_file=str(tmp_path / "HALT"))
    key = make_publish_key("camp_1", -1001, "w1", "2026-12-31")
    task = store.add_task(Task(campaign_id="camp_1", chat_id=-1001, account_session="w1", publish_key=key, slot="s1"))

    async def failing_provider(session_name):
        raise ConnectionError("network down")

    processed = asyncio.run(run_queue(store, failing_provider, live=True, max_tasks=1, poll_seconds=0.01))
    assert processed == 0
    saved = store.get_task(task.id)
    assert saved.status == "queued"
    assert saved.run_after > time.time()


def test_guards_enforce_anti_ban_when_provided(tmp_path):
    store = PipelineStore(data_dir=str(tmp_path / "data"), halt_file=str(tmp_path / "HALT"))
    store.upsert_account(AccountRecord(session_name="w1", owner_consent=True, is_active=True))
    store.upsert_permission(Permission(chat_id=-1001, account_session="w1", frequency_per_day=5))
    camp = store.save_campaign(Campaign(title="t", text="hi", chat_ids=[-1001], assignments={"-1001": "w1"}))
    approve_campaign(store, camp.id)

    t1 = store.add_task(Task(campaign_id=camp.id, chat_id=-1001, account_session="w1",
                             publish_key="k1", slot="s1", status="sent", sent_at=time.time()))
    t2 = store.add_task(Task(campaign_id=camp.id, chat_id=-1001, account_session="w1",
                             publish_key="k2", slot="s2"))

    # Night mode blocks send
    g_night = pre_send_check(store, t2, anti_ban={"avoid_night_sending": True, "stealth_hours_start": 22, "stealth_hours_end": 8}, current_hour=2)
    assert not g_night.ok and g_night.new_status == "paused"

    # Per-account daily limit blocks send
    g_acc = pre_send_check(store, t2, anti_ban={"avoid_night_sending": False, "daily_limit_per_account": 1}, current_hour=12)
    assert not g_acc.ok and g_acc.new_status == "paused"

    # Global daily limit blocks send
    g_tot = pre_send_check(store, t2, anti_ban={"avoid_night_sending": False, "daily_limit_per_account": 10, "max_daily_messages_total": 1}, current_hour=12)
    assert not g_tot.ok and g_tot.new_status == "paused"

    # Dry-run sent task does NOT count toward anti-ban live limits
    t1.dry_run = True
    store.update_task(t1)
    g_ok = pre_send_check(store, t2, anti_ban={"avoid_night_sending": False, "daily_limit_per_account": 1, "max_daily_messages_total": 1}, current_hour=12)
    assert g_ok.ok


def test_watchdog_targets_main_log_file():
    assert watchdog_enhanced.MAIN_LOG_FILE == "broadcast_bot.log"
