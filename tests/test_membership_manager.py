import asyncio
import time
from types import SimpleNamespace

from domain import AccountRecord, MembershipRecord
from membership_manager import (
    check_membership,
    parse_invite_hash,
    resolve_chat_entity,
    safe_join_batch,
    safe_join_worker,
)
from store import PipelineStore
from supabase_sync import SupabaseAccountSync


class _FakeFloodWait(Exception):
    def __init__(self, seconds: int):
        super().__init__(f"FloodWait {seconds}")
        self.seconds = seconds


class _FakeUserPrivacyRestricted(Exception):
    pass


class _FakeInviteRequestSent(Exception):
    pass


class _FakeMaster:
    def __init__(self, entities=None, invite_err=None, export_link=None):
        self.entities = entities or {}
        self.dialogs_calls = 0
        self.warmed = False
        self.invite_err = invite_err
        self.export_link = export_link
        self.invited = []

    async def get_entity(self, lookup):
        if isinstance(lookup, int) and not self.warmed:
            raise ValueError("Could not find the input entity")
        return self.entities.get(lookup, SimpleNamespace(id=lookup))

    async def get_dialogs(self, limit=200):
        self.dialogs_calls += 1
        self.warmed = True
        return []

    async def get_input_entity(self, user):
        return SimpleNamespace(user_id=user.id)

    async def invite_user(self, entity, target_user):
        if self.invite_err is not None:
            raise self.invite_err
        self.invited.append((getattr(entity, "id", None), target_user.user_id))

    async def export_invite_link(self, entity):
        return self.export_link


class _FakeWorker:
    def __init__(self, uid: int = 10, import_err=None, participant: bool = False):
        self.uid = uid
        self.disconnected = False
        self.import_err = import_err
        self.participant = participant
        self.imported_hashes = []

    async def get_me(self):
        return SimpleNamespace(id=self.uid)

    async def disconnect(self):
        self.disconnected = True

    async def import_chat_invite(self, inv_hash: str):
        if self.import_err is not None:
            raise self.import_err
        self.imported_hashes.append(inv_hash)

    async def get_entity(self, lookup):
        return SimpleNamespace(id=lookup)

    async def is_participant(self, entity):
        return self.participant


def test_store_membership_crud_and_filters(tmp_path):
    store = PipelineStore(tmp_path / "data")
    assert store.list_memberships() == []

    store.upsert_membership(MembershipRecord(chat_id=-1001, account_session="a1", status="member"))
    store.upsert_membership(MembershipRecord(chat_id=-1002, account_session="a1", status="needs_human", last_error="captcha"))
    store.upsert_membership(MembershipRecord(chat_id=-1001, account_session="a2", status="banned"))

    assert store.get_membership(-1001, "a1").status == "member"
    assert len(store.list_memberships(account_session="a1")) == 2
    assert len(store.list_memberships(chat_id=-1001)) == 2
    assert len(store.list_memberships(status="needs_human")) == 1


def test_supabase_pull_memberships_preserves_local_state(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_membership(
        MembershipRecord(
            chat_id=-1001,
            account_session="a1",
            status="needs_human",
            invite_link="https://t.me/+secret123",
            last_error="captcha",
        )
    )
    sb = SupabaseAccountSync("https://example.supabase.co", "key")
    sb._request = lambda m, p, payload=None, extra_headers=None: [
        {"chat_id": -1001, "account_session": "a1", "status": "unknown", "invite_link": None, "last_error": ""}
    ]
    assert sb.pull_memberships(store, preserve_local_defaults=True) == 1
    rec = store.get_membership(-1001, "a1")
    assert rec.status == "needs_human"
    assert rec.invite_link == "https://t.me/+secret123"
    assert rec.last_error == "captcha"


def test_parse_invite_hash_and_resolve_warms_dialogs_once():
    assert parse_invite_hash("https://t.me/+AbCd_123") == "AbCd_123"
    assert parse_invite_hash("https://t.me/joinchat/XyZ-9") == "XyZ-9"
    assert parse_invite_hash("https://t.me/public_chat") is None

    master = _FakeMaster()
    e1, h1 = asyncio.run(resolve_chat_entity(master, -100123))
    e2, h2 = asyncio.run(resolve_chat_entity(master, -100456))
    assert e1.id == -100123 and h1 is None
    assert e2.id == -100456 and h2 is None
    assert master.dialogs_calls == 1


def test_safe_join_skips_restricted_and_disconnects_worker(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_account(AccountRecord(session_name="w_rest", spambot_status="restricted"))
    store.upsert_account(AccountRecord(session_name="w_clean", spambot_status="clean"))

    master = _FakeMaster()
    workers = {"w_rest": _FakeWorker(1), "w_clean": _FakeWorker(2)}

    async def factory(name):
        return workers[name]

    r_skip = asyncio.run(safe_join_worker(master, factory, store, -100111, "w_rest"))
    assert r_skip.status == "pending_invite"
    assert r_skip.last_error == "RESTRICTED"
    assert not master.invited

    r_ok = asyncio.run(safe_join_worker(master, factory, store, -100111, "w_clean"))
    assert r_ok.status == "member"
    assert workers["w_clean"].disconnected is True
    assert master.invited == [(-100111, 2)]


def test_safe_join_privacy_fallback_and_privacy_blocked(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_account(AccountRecord(session_name="w1", spambot_status="clean"))

    master_with_link = _FakeMaster(
        invite_err=_FakeUserPrivacyRestricted("UserPrivacyRestrictedError"),
        export_link="https://t.me/+FallBackHash",
    )
    w1 = _FakeWorker(10)

    async def f1(name):
        return w1

    r1 = asyncio.run(safe_join_worker(master_with_link, f1, store, -100222, "w1"))
    assert r1.status == "member"
    assert r1.source == "invite_link"
    assert w1.imported_hashes == ["FallBackHash"]

    master_no_link = _FakeMaster(invite_err=_FakeUserPrivacyRestricted("UserPrivacyRestrictedError"), export_link=None)
    r2 = asyncio.run(safe_join_worker(master_no_link, f1, store, -100333, "w1"))
    assert r2.status == "privacy_blocked"


def test_safe_join_flood_wait_master_and_worker_and_needs_human(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_account(AccountRecord(session_name="master", spambot_status="clean"))
    store.upsert_account(AccountRecord(session_name="w1", spambot_status="clean"))
    store.upsert_account(AccountRecord(session_name="w2", spambot_status="clean"))

    # FloodWait on master
    m_fw = _FakeMaster(invite_err=_FakeFloodWait(30))
    w1 = _FakeWorker(11)

    async def f1(name):
        return w1 if name == "w1" else _FakeWorker(12, import_err=_FakeFloodWait(20))

    r_m = asyncio.run(safe_join_worker(m_fw, f1, store, -100444, "w1", master_session="master"))
    assert r_m.status == "pending_invite"
    assert "FLOOD_WAIT_30:master" in r_m.last_error
    assert store.pause_active("account", "master")
    assert store.get_account("master").flood_cooldown_until > time.time()

    # FloodWait on worker via direct invite link
    r_w = asyncio.run(safe_join_worker(m_fw, f1, store, "https://t.me/+WHash", "w2", master_session="m_other"))
    assert r_w.status == "pending_invite"
    assert "FLOOD_WAIT_20:w2" in r_w.last_error
    assert store.pause_active("account", "w2")
    assert store.get_account("w2").flood_cooldown_until > time.time()

    # Captcha / approval -> needs_human
    m_cap = _FakeMaster(invite_err=_FakeInviteRequestSent("admin approval required"))
    r_c = asyncio.run(safe_join_worker(m_cap, f1, store, -100555, "w1", master_session="m_cap"))
    assert r_c.status == "needs_human"


def test_safe_join_batch_jitter_max_joins_and_halt(tmp_path):
    store = PipelineStore(tmp_path / "data")
    for name in ("w1", "w2", "w3"):
        store.upsert_account(AccountRecord(session_name=name, spambot_status="clean"))

    master = _FakeMaster()
    sleeps = []

    async def fake_sleep(sec):
        sleeps.append(sec)

    async def factory(name):
        return _FakeWorker(hash(name) % 1000)

    res = asyncio.run(
        safe_join_batch(
            master,
            factory,
            store,
            [("w1", -1001), ("w2", -1002), ("w3", -1003)],
            anti_ban={"join_delay_min_s": 45, "join_delay_max_s": 120},
            max_joins=2,
            sleep_fn=fake_sleep,
        )
    )
    assert res["attempted"] == 2
    assert res["joined"] == 2
    assert len(sleeps) == 1
    assert 45 <= sleeps[0] <= 120

    # HALT stops batch immediately
    store.set_halt("test")
    try:
        res_h = asyncio.run(
            safe_join_batch(master, factory, store, [("w3", -1003)], sleep_fn=fake_sleep)
        )
        assert res_h["stopped_reason"] == "halted"
        assert res_h["attempted"] == 0
    finally:
        store.clear_halt()

    # check_membership records status
    c_res = asyncio.run(check_membership(_FakeWorker(1, participant=True), store, -100777, "w1"))
    assert c_res.status == "member"
    assert store.get_membership(-100777, "w1").status == "member"


def test_dashboard_summary_endpoint_empty_store(tmp_path, monkeypatch):
    import store as store_mod
    import web_manager

    orig_init = store_mod.PipelineStore.__init__

    def _patched_init(self, data_dir="data", halt_file="HALT"):
        orig_init(self, data_dir=str(tmp_path), halt_file=str(tmp_path / "HALT"))

    monkeypatch.setattr(store_mod.PipelineStore, "__init__", _patched_init)
    monkeypatch.setattr(web_manager, "_auth_token", lambda: "")

    client = web_manager.app.test_client()
    resp = client.get("/api/dashboard/summary")
    assert resp.status_code == 200
    body = resp.get_json()
    for key in ("halted", "accounts", "memberships", "membership_counts", "queue_counts", "pauses"):
        assert key in body
    assert body["memberships"] == []
    assert body["queue_counts"] == {}
