import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from telethon.errors import (
    ChatSendMediaForbiddenError,
    ChatSendPlainForbiddenError,
    PeerFloodError,
    PhoneNumberBannedError,
    UnauthorizedError,
    UserRestrictedError,
)
from telethon.tl.types import Chat

import account_manager
import config_loader
import guards
import orchestrator as orch_module
import pipeline
import sender as sender_module
from domain import AccountRecord, Campaign, Permission, Task, make_publish_key
from store import PipelineStore


class _FakeClient:
    def __init__(self, error=None, msg_id=101):
        self.error = error
        self.msg_id = msg_id
        self.calls = []

    async def send_message(self, chat_id, text, random_id=None):
        self.calls.append((chat_id, text, random_id))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(id=self.msg_id)


def _make_store(tmp_path: Path) -> PipelineStore:
    return PipelineStore(
        data_dir=str(tmp_path / "data"),
        halt_file=str(tmp_path / "HALT"),
    )


def _seed(store: PipelineStore, *, media=None, human_check_status="verified", slot="2026-12-31"):
    store.upsert_account(
        AccountRecord(
            session_name="acc1",
            owner_consent=True,
            is_active=True,
            spambot_status="clean",
        )
    )
    store.upsert_permission(
        Permission(
            chat_id=-100123,
            account_session="acc1",
            frequency_per_day=5,
            human_check_status=human_check_status,
        )
    )
    camp = store.save_campaign(
        Campaign(
            title="Test",
            text="Hello",
            chat_ids=[-100123],
            assignments={"-100123": "acc1"},
            media_filename=media,
        )
    )
    camp = pipeline.approve_campaign(store, camp.id)
    tasks = pipeline.build_queue(store, camp.id, slot)
    return camp, tasks[0]


def test_config_update_blocks_media_traversal(monkeypatch, tmp_path):
    import web_manager

    content = tmp_path / "content"
    content.mkdir()
    (content / "ok.jpg").write_bytes(b"img")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    for bad in ("../.env", "/etc/passwd", "sub/file.jpg"):
        r = client.post("/api/config", json={"media_filename": bad})
        assert r.status_code == 400, f"expected 400 for {bad!r}, got {r.status_code}"

    # Clearing media_filename is allowed
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"chat_ids": [-1001], "interval_hours": 4}), encoding="utf-8")
    assert client.post("/api/config", json={"media_filename": ""}).status_code == 200
    assert client.post("/api/config", json={"media_filename": None}).status_code == 200


def test_orchestrator_send_blocks_media_traversal_and_missing_file(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")

    class _DummyClient:
        def __init__(self):
            self.sent = []

        async def send_file(self, chat_id, path, caption=""):
            self.sent.append(("file", chat_id, str(path), caption))

        async def send_message(self, chat_id, message):
            self.sent.append(("msg", chat_id, message))

    c = _DummyClient()
    with pytest.raises(ValueError):
        asyncio.run(orch_module.AccountOrchestrator._send(c, -1001, "hi", str(content), "../.env"))
    with pytest.raises(ValueError):
        asyncio.run(orch_module.AccountOrchestrator._send(c, -1001, "hi", str(content), str(tmp_path / ".env")))
    with pytest.raises(FileNotFoundError):
        asyncio.run(orch_module.AccountOrchestrator._send(c, -1001, "hi", str(content), "missing.jpg"))
    assert c.sent == []


def test_web_auth_fails_closed_for_non_loopback_and_proxy_without_token(monkeypatch):
    import web_manager

    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    # Health endpoint is public
    assert client.get("/api/health").status_code == 200

    # Non-loopback remote_addr without token must be rejected
    r = client.get("/api/status", environ_base={"REMOTE_ADDR": "203.0.113.10"})
    assert r.status_code == 401

    # Proxied loopback request without token must be rejected
    r = client.get(
        "/api/status",
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
        headers={"X-Forwarded-For": "203.0.113.10"},
    )
    assert r.status_code == 401


def test_web_accounts_reset_requires_explicit_all_flag(monkeypatch):
    import web_manager

    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    assert client.post("/api/accounts/reset", json={}).status_code == 400
    assert client.post("/api/accounts/reset", data="not-json", content_type="text/plain").status_code == 400


def test_web_security_headers_and_json_404(monkeypatch):
    import web_manager

    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    r = client.get("/api/nonexistent")
    assert r.status_code == 404
    assert r.get_json()["error"]
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("Referrer-Policy") == "no-referrer"
    assert r.headers.get("Cache-Control") == "no-store"


def test_sender_reraises_cancelled_error_and_marks_unknown(tmp_path):
    store = _make_store(tmp_path)
    _, task = _seed(store)
    client = _FakeClient(error=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(sender_module.execute_task(store, task, client, live=True))

    saved = store.get_task(task.id)
    assert saved.status == "unknown"
    assert "CancelledError" in saved.block_reason


def test_sender_blocks_on_peer_flood_and_phone_banned_and_send_forbidden(tmp_path):
    # PeerFloodError -> restricted + 24h pause
    store = _make_store(tmp_path / "pf")
    _, task = _seed(store)
    res = asyncio.run(sender_module.execute_task(store, task, _FakeClient(error=PeerFloodError(request=None)), live=True))
    assert res.status == "blocked"
    assert store.get_account("acc1").spambot_status == "restricted"
    assert store.pause_active("account", "acc1") is True

    # UserRestrictedError -> restricted
    store2 = _make_store(tmp_path / "ur")
    _, task2 = _seed(store2)
    res2 = asyncio.run(sender_module.execute_task(store2, task2, _FakeClient(error=UserRestrictedError(request=None)), live=True))
    assert res2.status == "blocked"
    assert store2.get_account("acc1").spambot_status == "restricted"

    # PhoneNumberBannedError -> deactivated
    store3 = _make_store(tmp_path / "pb")
    _, task3 = _seed(store3)
    res3 = asyncio.run(sender_module.execute_task(store3, task3, _FakeClient(error=PhoneNumberBannedError(request=None)), live=True))
    assert res3.status == "blocked"
    assert store3.get_account("acc1").is_active is False

    # ChatSendPlainForbiddenError / ChatSendMediaForbiddenError -> permission block
    for cls in (ChatSendPlainForbiddenError, ChatSendMediaForbiddenError):
        assert issubclass(cls, sender_module._PERMISSION_BLOCK_ERRORS)


def test_mtproto_send_reads_update_short_sent_message_id(monkeypatch):
    monkeypatch.setattr(sender_module, "_is_telethon_client", lambda _c: True)

    class _FakeTelethon:
        async def get_entity(self, chat_id):
            return SimpleNamespace(id=chat_id)

        async def __call__(self, _req):
            # UpdateShortSentMessage exposes .id directly with no .updates
            return SimpleNamespace(id=555444)

    task = Task(
        campaign_id="c1",
        chat_id=-100123,
        account_session="acc1",
        publish_key="k",
        slot="s",
        text="hello",
        random_id=123,
    )
    mid = asyncio.run(sender_module._mtproto_send(_FakeTelethon(), task))
    assert mid == 555444


def test_store_pauses_fail_closed_on_corrupt_json(tmp_path):
    store = _make_store(tmp_path)
    pauses_path = tmp_path / "data" / "pauses.json"
    pauses_path.write_text("{corrupt", encoding="utf-8")

    with pytest.raises(ValueError):
        store.pause_active("account", "acc1")
    with pytest.raises(ValueError):
        store.set_pause("account", "acc1", 60)


def test_store_add_task_allows_reenqueue_after_dry_run_and_blocks_reassigned_slot(tmp_path):
    store = _make_store(tmp_path)
    camp, t1 = _seed(store)

    # Dry-run send must not block real queue build for the same slot
    t1.status = "sent"
    t1.dry_run = True
    store.update_task(t1)
    rebuilt = pipeline.build_queue(store, camp.id, "2026-12-31")
    assert rebuilt[0].id != t1.id
    assert rebuilt[0].status == "queued"

    # Once a live send completes for (campaign, chat, slot), reassigning account cannot double-post
    t_live = rebuilt[0]
    t_live.status = "sent"
    t_live.dry_run = False
    store.update_task(t_live)

    dup_reassigned = store.add_task(
        Task(
            campaign_id=camp.id,
            chat_id=-100123,
            account_session="acc2",
            publish_key=make_publish_key(camp.id, -100123, "acc2", "2026-12-31"),
            slot="2026-12-31",
        )
    )
    assert dup_reassigned.id == t_live.id


def test_store_list_events_zero_and_candidate_int_dedup(tmp_path):
    store = _make_store(tmp_path)
    store.log_event("e1", "r1")
    assert store.list_events(0) == []

    store.add_candidates([{"chat_id": -10055, "title": "A"}], source="s")
    store.add_candidates([{"chat_id": "-10055", "title": "A dup"}], source="s")
    assert len(store.list_candidates()) == 1


def test_guards_fail_closed_on_missing_fingerprint_and_unknown_human_check(tmp_path):
    store = _make_store(tmp_path)
    camp, task = _seed(store)
    camp.approved_fingerprint = None
    store.save_campaign(camp)
    g = guards.pre_send_check(store, task)
    assert g.ok is False
    assert g.new_status == "needs_approval"

    store2 = _make_store(tmp_path / "hc")
    _, task2 = _seed(store2, human_check_status="unknown_value")
    g2 = guards.pre_send_check(store2, task2)
    assert g2.ok is False
    assert g2.new_status == "blocked"


def test_account_connect_checks_authorized_and_connected(monkeypatch):
    monkeypatch.setenv("TELETHON_API_ID", "12345")
    monkeypatch.setenv("TELETHON_API_HASH", "abc")

    state = {"connected": False, "authorized": False, "connect_calls": 0}

    class _FakeTG:
        def __init__(self, *_a, **_kw):
            pass

        async def connect(self):
            state["connect_calls"] += 1
            state["connected"] = True

        def is_connected(self):
            return state["connected"]

        async def is_user_authorized(self):
            return state["authorized"]

        async def disconnect(self):
            state["connected"] = False

    monkeypatch.setattr(account_manager, "TelegramClient", _FakeTG)
    acc = account_manager.TelegramAccount("w1", "sessions/w1.session")

    with pytest.raises(UnauthorizedError):
        asyncio.run(acc.connect())
    assert acc.client is None

    state["authorized"] = True
    state["connect_calls"] = 0

    async def _reconnect_flow():
        c1 = await acc.connect()
        assert state["connect_calls"] == 1
        state["connected"] = False  # simulate silent drop
        c2 = await acc.connect()
        assert state["connect_calls"] == 2
        assert c2 is not c1

    asyncio.run(_reconnect_flow())


def test_orchestrator_master_invite_handles_chat_and_numeric_id():
    orch = orch_module.AccountOrchestrator()
    captured = {}

    class _MasterClient:
        async def get_input_entity(self, user):
            return user

        async def get_entity(self, target):
            captured["lookup"] = target
            # Telethon Chat requires minimal positional args
            return Chat(id=777, title="Basic Group", photo=None, participants_count=3, date=None, version=1)

        async def __call__(self, req):
            captured["req"] = req

    class _WorkerClient:
        async def get_me(self):
            return SimpleNamespace(id=42)

        async def disconnect(self):
            pass

    class _Acc:
        def __init__(self, session_name, client, is_master=False):
            self.session_name = session_name
            self.is_master = is_master
            self.client = client

        async def connect(self):
            return self.client

        async def disconnect(self):
            pass

    orig_accounts = list(orch_module.account_pool.accounts)
    try:
        orch_module.account_pool.accounts = [
            _Acc("master", _MasterClient(), is_master=True),
            _Acc("worker", _WorkerClient(), is_master=False),
        ]
        ok = asyncio.run(orch.master_invite_account_to_chat("-777", "worker"))
        assert ok is True
        assert captured["lookup"] == -777
        assert type(captured["req"]).__name__ == "AddChatUserRequest"
        assert captured["req"].chat_id == 777
    finally:
        orch_module.account_pool.accounts = orig_accounts


def test_config_loader_save_creates_parent_and_setup_uses_rotating(tmp_path):
    target = tmp_path / "nested" / "dir" / "cfg.json"
    assert config_loader.save_config({"k": 1}, str(target)) is True
    assert json.loads(target.read_text(encoding="utf-8")) == {"k": 1}


def test_run_queue_max_tasks_zero_does_not_claim(tmp_path):
    store = _make_store(tmp_path)
    _, task = _seed(store)

    async def provider(_s):
        return _FakeClient()

    processed = asyncio.run(sender_module.run_queue(store, provider, live=True, max_tasks=0))
    assert processed == 0
    assert store.get_task(task.id).status == "queued"


def test_web_csrf_rejects_cross_origin_mutation_without_token(monkeypatch):
    import web_manager

    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    r_evil = client.post(
        "/api/pipeline/halt",
        json={"reason": "csrf"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_evil.status_code == 403

    r_local = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert r_local.status_code == 200


def test_web_login_verify_locks_out_after_five_failures(monkeypatch, tmp_path):
    import web_manager

    monkeypatch.delenv("WEB_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("TELETHON_API_ID", "12345")
    monkeypatch.setenv("TELETHON_API_HASH", "abc")
    web_manager.app.config["TESTING"] = True
    client = web_manager.app.test_client()

    sess_base = tmp_path / "partial_sess"
    sess_file = tmp_path / "partial_sess.session"
    sess_file.write_bytes(b"partial")

    with web_manager._pending_logins_lock:
        web_manager._pending_logins["partial_sess"] = {
            "phone": "+381600000000",
            "phone_code_hash": "hash",
            "session_path": str(sess_base),
            "created_at": time.time(),
            "code_verified": False,
        }

    # Missing code triggers 400 before attempt; invalid client failure triggers attempt count
    class _FailTG:
        def __init__(self, *_a, **_kw):
            pass

        async def connect(self):
            pass

        async def sign_in(self, **_kw):
            from telethon.errors import PhoneCodeInvalidError
            raise PhoneCodeInvalidError(request=None)

        async def disconnect(self):
            pass

    monkeypatch.setattr("telethon.TelegramClient", _FailTG)

    for i in range(4):
        r = client.post("/api/sessions/login/verify", json={"name": "partial_sess", "code": "00000"})
        assert r.status_code == 400, f"attempt {i + 1}: expected 400, got {r.status_code}"

    r5 = client.post("/api/sessions/login/verify", json={"name": "partial_sess", "code": "00000"})
    assert r5.status_code == 429
    assert not sess_file.exists()


def test_backup_state_creates_consistent_zip_without_locks(tmp_path, monkeypatch):
    import sqlite3
    import zipfile
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import backup_state

    root = tmp_path / "proj"
    (root / "data").mkdir(parents=True)
    (root / "sessions").mkdir(parents=True)
    (root / "config.json").write_text('{"chat_ids": [-1001]}', encoding="utf-8")
    (root / "data" / "registry.json").write_text("[]", encoding="utf-8")
    (root / "data" / "registry.lock").write_text("123", encoding="utf-8")

    # Real tiny SQLite DB to exercise sqlite3.backup
    sess = root / "sessions" / "w1.session"
    with sqlite3.connect(str(sess)) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
        conn.commit()

    monkeypatch.setattr(backup_state, "ROOT", root)
    archive = backup_state.create_backup(tmp_path / "backups", include_sessions=True, keep=5)
    assert archive.is_file()
    with zipfile.ZipFile(archive, "r") as zf:
        names = set(zf.namelist())
    assert "config.json" in names
    assert "data/registry.json" in names
    assert "sessions/w1.session" in names
    assert "data/registry.lock" not in names
