import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def dashboard(monkeypatch, tmp_path):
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
    path = tmp_path / "config.json"
    original = {"main_message": "Before", "session_pattern": "*.session", "custom": {"enabled": True}}
    path.write_text(json.dumps(original), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(
        "web_manager_test", Path(__file__).resolve().parents[1] / "web_manager.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module.app.test_client(), path, original


def test_status_requires_token_when_configured(dashboard, monkeypatch):
    client, _, _ = dashboard
    monkeypatch.setenv("WEB_ADMIN_TOKEN", "secret-test-token")
    assert client.get("/api/status").status_code == 401
    ok = client.get("/api/status", headers={"X-API-Key": "secret-test-token"})
    assert ok.status_code == 200


def test_save_merges_form_fields(dashboard):
    client, path, original = dashboard

    response = client.post(
        "/api/config", json={"main_message": "После", "chat_ids": "-1001, -1002", "pause_between_messages": 0}
    )

    assert response.status_code == 200
    expected = dict(original, main_message="После", chat_ids=[-1001, -1002], pause_between_messages=0)
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    assert client.get("/api/config").get_json() == expected


@pytest.mark.parametrize(
    "body",
    [
        "{",
        "null",
        "[]",
        "{}",
        '{"custom": 1}',
        '{"chat_ids": "-1001, bad"}',
        '{"chat_ids": [true]}',
        '{"chat_ids": [1.5]}',
        '{"interval_hours": 0}',
        '{"interval_hours": NaN}',
        '{"pause_between_messages": -1}',
        '{"stealth_mode": "false"}',
    ],
)
def test_invalid_save_preserves_previous_file(dashboard, body):
    client, path, _ = dashboard
    previous_bytes = path.read_bytes()

    response = client.post("/api/config", data=body, content_type="application/json")

    assert response.status_code == 400
    assert response.get_json()["error"]
    assert path.read_bytes() == previous_bytes


def test_save_reports_disk_failure(dashboard, monkeypatch):
    client, path, _ = dashboard
    previous_bytes = path.read_bytes()

    def deny_replace(*args):
        raise PermissionError("test disk failure")

    monkeypatch.setattr("os.replace", deny_replace)
    response = client.post("/api/config", json={"main_message": "After"})

    assert response.status_code == 500
    assert response.get_json()["error"]
    assert path.read_bytes() == previous_bytes
    assert list(path.parent.iterdir()) == [path]


def test_save_preserves_an_unreadable_config(dashboard):
    client, path, _ = dashboard
    path.write_bytes(b'{"broken":')

    response = client.post("/api/config", json={"main_message": "After"})

    assert response.status_code == 500
    assert path.read_bytes() == b'{"broken":'


@pytest.mark.parametrize("authorized", [True, False])
def test_master_join_checks_auth_and_disconnects_on_the_request_loop(dashboard, authorized, monkeypatch):
    client, path, original = dashboard
    path.write_text(json.dumps(dict(original, chat_ids=[-1001])), encoding="utf-8")
    connected_loops = []
    disconnected_loops = []

    async def connect():
        connected_loops.append(asyncio.get_running_loop())

    async def disconnect():
        disconnected_loops.append(asyncio.get_running_loop())

    master = SimpleNamespace(
        connect=connect,
        disconnect=disconnect,
        client=SimpleNamespace(get_me=AsyncMock(return_value=object() if authorized else None)),
    )
    sys.modules["account_manager"].account_pool.get_master_account = lambda: master
    join_chats = AsyncMock(return_value={"-1001": True})
    monkeypatch.setattr(
        sys.modules["web_manager_test"], "orchestrator",
        SimpleNamespace(master_join_all_configured_chats=join_chats),
    )

    for _ in range(2):
        response = client.post("/api/master/join_chats")
        assert response.status_code == (200 if authorized else 409)
        if not authorized:
            assert response.get_json()["error"]

    assert join_chats.await_count == (2 if authorized else 0)
    assert connected_loops == disconnected_loops
    assert len(set(connected_loops)) == 2


def test_broadcast_start_forbidden_without_live(dashboard, monkeypatch):
    client, path, original = dashboard
    path.write_text(json.dumps(dict(original, chat_ids=[-1001])), encoding="utf-8")
    monkeypatch.delenv("BROADCAST_LIVE", raising=False)
    r = client.post("/api/broadcast/start", json={"message": "x"})
    assert r.status_code == 403
