import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def dashboard_sessions(monkeypatch, tmp_path):
    accounts = []

    def add_account(*, session_name, session_file, name=None, daily_limit=30, is_master=False):
        acc = SimpleNamespace(
            session_name=session_name,
            session_file=session_file,
            name=name or session_name,
            daily_limit=daily_limit,
            is_master=is_master,
        )
        accounts.append(acc)
        return acc

    pool = SimpleNamespace(
        discover_sessions=lambda **kwargs: None,
        get_master_account=lambda: None,
        accounts=accounts,
        add_account=add_account,
    )
    monkeypatch.setitem(sys.modules, "account_manager", SimpleNamespace(account_pool=pool))
    monkeypatch.setitem(sys.modules, "orchestrator", SimpleNamespace(orchestrator=None))
    monkeypatch.chdir(tmp_path)
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    config = {
        "main_message": "test",
        "session_pattern": "*.session",
        "sessions_dir": "sessions",
        "master_session": "tg_session",
        "anti_ban": {"daily_limit_per_account": 30},
    }
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")

    spec = importlib.util.spec_from_file_location(
        "web_manager_sessions_test", Path(__file__).resolve().parents[1] / "web_manager.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module.app.test_client(), sessions_dir, pool


def test_list_sessions_uses_sessions_dir(dashboard_sessions):
    client, sessions_dir, _ = dashboard_sessions
    (sessions_dir / "workerA.session").write_bytes(b"x" * 100)
    data = client.get("/api/sessions/list").get_json()
    names = [s["filename"] for s in data["sessions"]]
    assert "workerA.session" in names


def test_list_sessions_ignores_root_stub_when_sessions_dir_exists(dashboard_sessions, tmp_path):
    client, sessions_dir, _ = dashboard_sessions
    (tmp_path / "root.session").write_bytes(b"root")
    (sessions_dir / "worker.session").write_bytes(b"worker")
    data = client.get("/api/sessions/list").get_json()
    names = [s["filename"] for s in data["sessions"]]
    assert "worker.session" in names
    assert "root.session" not in names


def test_add_session_finds_file_in_sessions_dir(dashboard_sessions):
    client, sessions_dir, pool = dashboard_sessions
    (sessions_dir / "workerB.session").write_bytes(b"x" * 100)
    r = client.post("/api/sessions/add", json={"filename": "workerB.session"})
    assert r.status_code == 200
    assert any(a.session_name == "workerB" for a in pool.accounts)


def test_add_session_rejects_path_escape(dashboard_sessions):
    client, sessions_dir, _ = dashboard_sessions
    r = client.post("/api/sessions/add", json={"filename": "../outside.session"})
    assert r.status_code == 400


def test_delete_session_only_inside_dir(dashboard_sessions):
    client, sessions_dir, _ = dashboard_sessions
    target = sessions_dir / "gone.session"
    target.write_bytes(b"x")
    r = client.post("/api/sessions/delete", json={"filename": "gone.session"})
    assert r.status_code == 200
    assert not target.exists()
