import importlib.util
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from domain import AccountRecord
from store import PipelineStore


@pytest.fixture
def web_env(monkeypatch, tmp_path):
    accounts = []

    def add_account(*, session_name, session_file, name=None, daily_limit=30, is_master=False):
        acc = SimpleNamespace(
            session_name=session_name,
            session_file=session_file,
            name=name or session_name,
            daily_limit=daily_limit,
            is_master=is_master,
            is_active=True,
            failure_count=0,
            daily_sent=0,
            banned_in_chats=set(),
        )
        accounts.append(acc)
        return acc

    def remove_account(session_name):
        for i, acc in enumerate(accounts):
            if acc.session_name == session_name:
                accounts.pop(i)
                return True
        return False

    def get_stats():
        return [
            {
                "name": a.name,
                "session": a.session_name,
                "is_master": a.is_master,
                "is_active": a.is_active,
                "failure_count": a.failure_count,
                "daily_sent": a.daily_sent,
                "daily_limit": a.daily_limit,
                "banned_chats_count": len(a.banned_in_chats),
            }
            for a in accounts
        ]

    pool = SimpleNamespace(
        discover_sessions=lambda **kwargs: None,
        get_master_account=lambda: None,
        accounts=accounts,
        add_account=add_account,
        remove_account=remove_account,
        get_stats=get_stats,
        join_all_chats=AsyncMock(return_value={"worker_ok:-1001": True}),
    )

    orch = SimpleNamespace(
        account_cooldowns={},
        clear_cooldown=lambda s: orch.account_cooldowns.pop(s, None),
    )

    monkeypatch.setitem(sys.modules, "account_manager", SimpleNamespace(account_pool=pool))
    monkeypatch.setitem(sys.modules, "orchestrator", SimpleNamespace(orchestrator=orch))
    monkeypatch.chdir(tmp_path)

    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("BROADCAST_LIVE", "1")

    (tmp_path / "sessions").mkdir()
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "ok.jpg").write_bytes(b"\xff\xd8\xff")
    (tmp_path / "config.json").write_text(
        json.dumps({
            "main_message": "Default message from config",
            "chat_ids": [-100123456],
            "session_pattern": "*.session",
            "sessions_dir": "sessions",
            "interval_hours": 4,
            "pause_between_messages": 60.0,
        }),
        encoding="utf-8",
    )

    spec = importlib.util.spec_from_file_location(
        "web_manager_p1_test", Path(__file__).resolve().parents[1] / "web_manager.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module, module.app.test_client(), pool, orch, tmp_path


def test_accounts_endpoint_enriches_cooldown_remaining(web_env):
    module, client, pool, orch, tmp_path = web_env
    pool.add_account(session_name="w1", session_file="sessions/w1.session")
    pool.add_account(session_name="w2", session_file="sessions/w2.session")
    pool.add_account(session_name="w3", session_file="sessions/w3.session")

    orch.account_cooldowns["w1"] = time.time() + 120
    store = PipelineStore()
    store.set_pause("account", "w2", 300)
    orch.account_cooldowns["w2"] = time.time() + 50

    data = client.get("/api/accounts").get_json()["accounts"]
    by_session = {a["session"]: a for a in data}
    assert 100 <= by_session["w1"]["cooldown_remaining"] <= 125
    assert 280 <= by_session["w2"]["cooldown_remaining"] <= 305
    assert by_session["w3"]["cooldown_remaining"] == 0

    status = client.get("/api/status").get_json()
    s_by_session = {a["session"]: a for a in status["accounts"]}
    assert s_by_session["w1"]["cooldown_remaining"] > 0


def test_logs_validates_lines_range_and_value_error(web_env):
    _, client, _, _, tmp_path = web_env
    (tmp_path / "broadcast_bot.log").write_text("l1\nl2\nl3\n", encoding="utf-8")

    assert client.get("/api/logs?lines=0").status_code == 400
    assert client.get("/api/logs?lines=-5").status_code == 400
    assert client.get("/api/logs?lines=1001").status_code == 400
    assert client.get("/api/logs?lines=abc").status_code == 400

    res = client.get("/api/logs?lines=2")
    assert res.status_code == 200
    assert res.get_json()["logs"] == ["l2\n", "l3\n"]


def test_pipeline_value_errors_return_400(web_env):
    _, client, _, _, _ = web_env
    assert client.get("/api/pipeline/results?limit=abc").status_code == 400
    assert client.get("/api/pipeline/results?limit=0").status_code == 400
    assert client.post("/api/pipeline/pause", json={"kind": "account", "key": "w1", "seconds": "bad"}).status_code == 400
    assert client.post("/api/pipeline/pause", json={"kind": "account", "key": "w1", "seconds": float("inf")}).status_code == 400
    assert client.post("/api/pipeline/campaigns", json={"title": "T", "chat_ids": ["bad"]}).status_code == 400
    assert client.post("/api/pipeline/campaigns", json={"title": "T", "chat_ids": [True]}).status_code == 400


def test_campaign_create_and_patch_validate_media_filename(web_env):
    _, client, _, _, _ = web_env

    # Traversal rejected
    r = client.post("/api/pipeline/campaigns", json={"title": "T", "chat_ids": [-1001], "media_filename": "../config.json"})
    assert r.status_code == 400

    # Missing file rejected
    r = client.post("/api/pipeline/campaigns", json={"title": "T", "chat_ids": [-1001], "media_filename": "missing.jpg"})
    assert r.status_code == 400

    # Existing file saved
    r = client.post("/api/pipeline/campaigns", json={"title": "T", "chat_ids": [-1001], "media_filename": "ok.jpg"})
    assert r.status_code == 200
    camp = r.get_json()["campaign"]
    assert camp["media_filename"] == "ok.jpg"

    # PATCH also validates media_filename
    r = client.patch(f"/api/pipeline/campaigns/{camp['id']}", json={"media_filename": "../.env"})
    assert r.status_code == 400


def test_pipeline_pauses_list_and_delete(web_env):
    _, client, _, _, _ = web_env
    r = client.post("/api/pipeline/pause", json={"kind": "account", "key": "w1", "seconds": 60})
    assert r.status_code == 200
    listed = client.get("/api/pipeline/pauses").get_json()
    assert len(listed["pauses"]) == 1
    assert listed["pauses"][0]["key"] == "w1"
    assert listed["pauses"][0]["remaining_seconds"] > 0
    assert listed["halted"] is False

    d = client.delete("/api/pipeline/pause/account/w1")
    assert d.status_code == 200
    assert client.get("/api/pipeline/pauses").get_json()["pauses"] == []


def test_remove_account_and_delete_session_hint(web_env):
    _, client, pool, orch, tmp_path = web_env
    session_file = tmp_path / "sessions" / "w_del.session"
    session_file.write_bytes(b"data")
    pool.add_account(session_name="w_del", session_file=str(session_file))
    orch.account_cooldowns["w_del"] = time.time() + 100

    r = client.post("/api/sessions/delete", json={"filename": "w_del.session"})
    assert r.status_code == 400
    assert "/api/accounts/remove" in r.get_json()["error"]

    r = client.post("/api/accounts/remove", json={"session_name": "w_del"})
    assert r.status_code == 200
    assert "w_del" not in orch.account_cooldowns

    r = client.post("/api/sessions/delete", json={"filename": "w_del.session"})
    assert r.status_code == 200
    assert not session_file.exists()


def test_discover_and_join_enforce_halt_and_owner_consent(web_env):
    _, client, pool, _, _ = web_env
    pool.add_account(session_name="worker_no_consent", session_file="sessions/a.session")

    store = PipelineStore()
    store.set_halt("test halt")
    assert client.post("/api/discover/serbian", json={}).status_code == 403
    assert client.post("/api/accounts/join_chats", json={"chat_ids": [-1001]}).status_code == 403

    store.clear_halt()
    # No owner_consent in registry -> 403
    assert client.post("/api/accounts/join_chats", json={"chat_ids": [-1001]}).status_code == 403
    assert client.post("/api/discover/serbian", json={"join_accounts": True}).status_code == 403

    # Grant consent to worker_ok -> join proceeds only for consented account
    pool.add_account(session_name="worker_ok", session_file="sessions/b.session")
    store.upsert_account(AccountRecord(session_name="worker_ok", owner_consent=True, is_active=True))
    res = client.post("/api/accounts/join_chats", json={"chat_ids": [-1001]})
    assert res.status_code == 200
    assert res.get_json()["skipped_without_consent"] == ["worker_no_consent"]
    pool.join_all_chats.assert_awaited_once_with([-1001], allowed_sessions={"worker_ok"})


def test_start_broadcast_defaults_message_and_validates_inputs(web_env, monkeypatch):
    module, client, _, _, _ = web_env
    captured = {}

    class DummyThread:
        def __init__(self, target, args, daemon):
            captured["args"] = args
        def start(self):
            pass
        def is_alive(self):
            return False

    monkeypatch.setattr(module.threading, "Thread", DummyThread)

    assert client.post("/api/broadcast/start", json={"live": True, "interval_hours": 0}).status_code == 400
    assert client.post("/api/broadcast/start", json={"live": True, "interval_hours": float("nan")}).status_code == 400
    assert client.post("/api/broadcast/start", json={"live": True, "media_path": "../outside"}).status_code == 400
    assert client.post("/api/broadcast/start", json={"live": True, "media_filename": "missing.jpg"}).status_code == 400

    res = client.post("/api/broadcast/start", json={"live": True, "media_filename": "ok.jpg"})
    assert res.status_code == 200
    assert captured["args"][0] == "Default message from config"
    assert captured["args"][2] == "ok.jpg"


def test_create_session_without_phone_guides_to_step_flow_or_cli(web_env):
    _, client, _, _, _ = web_env
    r = client.post("/api/sessions/create", json={"name": "worker_new"})
    assert r.status_code == 400
    err = r.get_json()["error"]
    assert "scripts/login.py" in err
    assert "phone" in err


def test_check_auth_config_refuses_non_loopback_without_token(web_env, monkeypatch):
    module, _, _, _, _ = web_env
    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        module.check_auth_config("0.0.0.0")
    module.check_auth_config("127.0.0.1")  # warns, does not raise
    monkeypatch.setenv("WEB_ADMIN_TOKEN", "strong-token")
    module.check_auth_config("0.0.0.0")  # allowed with token
