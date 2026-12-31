import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

import config_loader
import guards
import orchestrator as orchestrator_module
import watchdog_enhanced
from account_manager import AccountPool
from store import _FileLock, _is_pid_alive, _read_lock_pid


@pytest.fixture
def web_client(monkeypatch, tmp_path):
    pool = SimpleNamespace(
        discover_sessions=lambda **kwargs: None,
        get_master_account=lambda: None,
        accounts=[],
        get_stats=lambda: [],
    )
    monkeypatch.setitem(sys.modules, "account_manager", SimpleNamespace(account_pool=pool))
    monkeypatch.setitem(sys.modules, "orchestrator", SimpleNamespace(orchestrator=None))
    monkeypatch.chdir(tmp_path)
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    (tmp_path / "config.json").write_text(
        json.dumps({"main_message": "test", "session_pattern": "*.session"}),
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location(
        "web_manager_p2_test", Path(__file__).resolve().parents[1] / "web_manager.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module.app.test_client(), tmp_path


def test_account_pool_persist_state_is_atomic(tmp_path, monkeypatch):
    state_file = tmp_path / "account_state.json"
    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(state_file))
    pool.add_account("w1", str(tmp_path / "w1.session"))
    pool.mark_success("w1")
    previous_bytes = state_file.read_bytes()

    def deny_replace(*args):
        raise PermissionError("simulated failure")

    monkeypatch.setattr("os.replace", deny_replace)
    pool.mark_success("w1")

    assert state_file.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [state_file]


def test_get_current_hour_handles_timezone_and_fallback():
    h = config_loader.get_current_hour("Europe/Belgrade")
    assert 0 <= h <= 23

    try:
        from datetime import datetime
        expected = datetime.now(ZoneInfo("Europe/Belgrade")).hour
        assert h == expected
    except ZoneInfoNotFoundError:
        pass

    fallback_h = config_loader.get_current_hour("Invalid/Nonexistent_TZ")
    assert 0 <= fallback_h <= 23


def test_guards_and_orchestrator_use_configured_timezone(tmp_path, monkeypatch):
    seen_tzs = []

    def fake_hour(tz_name=None):
        seen_tzs.append(tz_name)
        return 23  # night

    monkeypatch.setattr(guards, "get_current_hour", fake_hour)
    monkeypatch.setattr(orchestrator_module, "get_current_hour", fake_hour)
    monkeypatch.setattr(
        orchestrator_module,
        "load_config",
        lambda: {
            "anti_ban": {
                "avoid_night_sending": True,
                "stealth_hours_start": 22,
                "stealth_hours_end": 8,
                "timezone": "Europe/Belgrade",
            }
        },
    )

    assert guards._is_night_hour(
        {
            "avoid_night_sending": True,
            "stealth_hours_start": 22,
            "stealth_hours_end": 8,
            "timezone": "Europe/Belgrade",
        }
    ) is True

    orch = orchestrator_module.AccountOrchestrator(state_file=tmp_path / "orch.json")
    assert orch.timezone == "Europe/Belgrade"
    assert orch._is_night() is True
    assert seen_tzs == ["Europe/Belgrade", "Europe/Belgrade"]


def test_file_lock_removes_stale_lock_with_dead_pid(tmp_path):
    lock_path = tmp_path / "tasks.lock"
    dead_pid = 99999999
    assert not _is_pid_alive(dead_pid)
    lock_path.write_text(f"{dead_pid} {time.time()}", encoding="ascii")
    assert _read_lock_pid(lock_path) == dead_pid

    started = time.monotonic()
    with _FileLock(tmp_path, "tasks"):
        assert lock_path.exists()
        assert _read_lock_pid(lock_path) == os.getpid()
    elapsed = time.monotonic() - started
    assert elapsed < 2.0
    assert not lock_path.exists()


def test_watchdog_respects_halt_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    halt = tmp_path / "HALT"
    halt.write_text("stop", encoding="utf-8")

    assert watchdog_enhanced.is_halted() is True
    monkeypatch.setattr(watchdog_enhanced.STOP_EVENT, "wait", lambda *_a, **_kw: True)
    assert watchdog_enhanced.smart_restart(0, 0) is False


def test_watchdog_check_network_uses_telegram_dc_tcp(monkeypatch):
    tried = []

    class DummyConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def ok_connect(addr, timeout=5.0):
        tried.append(addr)
        if addr == watchdog_enhanced.TELEGRAM_DCS[1]:
            return DummyConn()
        raise OSError("unreachable")

    monkeypatch.setattr(watchdog_enhanced.socket, "create_connection", ok_connect)
    ok, latency = watchdog_enhanced.check_network()
    assert ok is True
    assert latency >= 0
    assert tried == list(watchdog_enhanced.TELEGRAM_DCS[:2])

    def fail_connect(addr, timeout=5.0):
        raise OSError("down")

    monkeypatch.setattr(watchdog_enhanced.socket, "create_connection", fail_connect)
    ok_down, _ = watchdog_enhanced.check_network()
    assert ok_down is False


def test_watchdog_removed_backup_tokens_logic(tmp_path):
    assert not hasattr(watchdog_enhanced, "TOKENS_BACKUP")

    log_path = tmp_path / "broadcast_bot.log"
    log_path.write_text(
        "INFO token failover test\n"
        "WARNING FLOOD_WAIT_120 on worker1\n"
        "ERROR ConnectionError network down\n",
        encoding="utf-8",
    )
    issues = watchdog_enhanced.analyze_last_run(str(log_path))
    kinds = {k for k, _ in issues}
    assert "flood_wait" in kinds
    assert "slow_network" in kinds
    assert "token_used" not in kinds


def test_web_get_logs_rejects_zero_and_returns_tail(web_client):
    client, tmp_path = web_client
    (tmp_path / "broadcast_bot.log").write_text("l1\nl2\nl3\n", encoding="utf-8")

    r_zero = client.get("/api/logs?lines=0")
    assert r_zero.status_code == 400
    assert r_zero.get_json()["error"]

    r_two = client.get("/api/logs?lines=2")
    assert r_two.status_code == 200
    assert r_two.get_json()["logs"] == ["l2\n", "l3\n"]


def test_web_pipeline_campaign_create_validation(web_client):
    client, tmp_path = web_client
    content_dir = tmp_path / "content"
    content_dir.mkdir()
    (content_dir / "promo_dogsport.jpg").write_bytes(b"img")

    r_ok = client.post(
        "/api/pipeline/campaigns",
        json={
            "title": "Spring Campaign",
            "text": "Hello",
            "chat_ids": [-1001, -1002],
            "assignments": {"-1001": "w1", "-1002": "w2"},
            "media_filename": "promo_dogsport.jpg",
        },
    )
    assert r_ok.status_code == 200
    camp = r_ok.get_json()["campaign"]
    assert camp["title"] == "Spring Campaign"
    assert camp["chat_ids"] == [-1001, -1002]
    assert camp["media_filename"] == "promo_dogsport.jpg"
    assert camp["status"] == "draft"

    # Missing title / chat_ids
    assert client.post("/api/pipeline/campaigns", json={"title": "", "chat_ids": [-1001]}).status_code == 400
    assert client.post("/api/pipeline/campaigns", json={"title": "No chats", "chat_ids": []}).status_code == 400

    # Invalid chat_ids, assignments, and media traversal
    assert client.post("/api/pipeline/campaigns", json={"title": "Bad", "chat_ids": ["abc"]}).status_code == 400
    assert client.post(
        "/api/pipeline/campaigns",
        json={"title": "Bad", "chat_ids": [-1001], "assignments": ["w1"]},
    ).status_code == 400
    assert client.post(
        "/api/pipeline/campaigns",
        json={"title": "Bad", "chat_ids": [-1001], "media_filename": "../.env"},
    ).status_code == 400
