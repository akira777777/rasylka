import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from telethon.errors import (
    ChannelInvalidError,
    ChatRestrictedError,
    PeerIdInvalidError,
    UserBannedInChannelError,
    UserNotParticipantError,
)
from telethon.tl.types import DocumentAttributeFilename, InputMediaUploadedDocument

import sender as sender_module
from config_loader import resolve_session_path
from domain import AccountRecord, Campaign, Permission, Task, make_publish_key
from guards import pre_send_check
from pipeline import approve_campaign, build_queue
from serbian_discovery import SerbianDiscovery
from store import PipelineStore

CHAT_ID = -1009998887776
ACCOUNT = "worker_p0"


class FakeClient:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def send_message(self, chat_id, text, random_id=None):
        self.calls.append((chat_id, text, random_id))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(id=12345)


def _make_store(tmp_path) -> PipelineStore:
    return PipelineStore(data_dir=str(tmp_path / "data"), halt_file=str(tmp_path / "HALT"))


def _seed(store: PipelineStore, *, spambot_status="clean", human_check_status="verified", media=None):
    store.upsert_account(
        AccountRecord(
            session_name=ACCOUNT,
            owner_name="Owner",
            owner_consent=True,
            spambot_status=spambot_status,
        )
    )
    store.upsert_permission(
        Permission(
            chat_id=CHAT_ID,
            account_session=ACCOUNT,
            frequency_per_day=5,
            human_check_status=human_check_status,
        )
    )
    camp = Campaign(
        title="P0 test",
        text="Hello",
        chat_ids=[CHAT_ID],
        assignments={str(CHAT_ID): ACCOUNT},
        media_filename=media,
    )
    store.save_campaign(camp)
    approve_campaign(store, camp.id)
    tasks = build_queue(store, camp.id, slot="2026-12-31")
    return camp, tasks[0]


def test_campaign_fingerprint_includes_media_filename(tmp_path):
    store = _make_store(tmp_path)
    camp, task = _seed(store, media="promo_a.jpg")
    fp_before = camp.fingerprint()

    camp.media_filename = "promo_b.jpg"
    assert camp.fingerprint() != fp_before
    store.save_campaign(camp)

    guard = pre_send_check(store, task)
    assert not guard.ok
    assert guard.new_status == "needs_approval"


def test_sent_today_count_ignores_dry_run_tasks(tmp_path):
    store = _make_store(tmp_path)
    camp, task1 = _seed(store)
    store.upsert_permission(
        Permission(chat_id=CHAT_ID, account_session=ACCOUNT, frequency_per_day=1, human_check_status="verified")
    )
    # Remove the original freq=5 permission so freq=1 is checked
    with store._locks["registry"]:
        raw = [d for d in store._read("registry") if not (d.get("kind") == "permission" and d.get("frequency_per_day") == 5)]
        store._write("registry", raw)

    # Dry-run send must NOT consume per-chat daily frequency
    res_dry = asyncio.run(sender_module.execute_task(store, task1, FakeClient(), live=False))
    assert res_dry.status == "sent"
    assert store.sent_today_count(CHAT_ID) == 0

    task2 = store.add_task(
        Task(
            campaign_id=camp.id,
            chat_id=CHAT_ID,
            account_session=ACCOUNT,
            publish_key=make_publish_key(camp.id, CHAT_ID, ACCOUNT, "slot-live"),
            slot="slot-live",
            text="Hello",
        )
    )
    assert pre_send_check(store, task2).ok

    # Real send MUST count toward per-chat daily frequency
    task2.status = "sent"
    task2.dry_run = False
    task2.sent_at = time.time()
    store.update_task(task2)
    assert store.sent_today_count(CHAT_ID) == 1


def test_guards_block_spambot_restricted_account(tmp_path):
    store = _make_store(tmp_path)
    _, task = _seed(store, spambot_status="restricted")
    guard = pre_send_check(store, task)
    assert not guard.ok
    assert guard.new_status == "blocked"
    assert "SpamBot" in guard.reason


@pytest.mark.parametrize("status,allowed", [
    ("not_required", True),
    ("verified", True),
    ("pending", False),
    ("unchecked", False),
])
def test_guards_enforce_human_check_status(tmp_path, status, allowed):
    store = _make_store(tmp_path)
    _, task = _seed(store, human_check_status=status)
    guard = pre_send_check(store, task)
    assert guard.ok is allowed
    if not allowed:
        assert guard.new_status == "blocked"
        assert "Я не бот" in guard.reason


def test_execute_task_forwards_anti_ban_to_guards(tmp_path):
    store = _make_store(tmp_path)
    _, task = _seed(store)
    client = FakeClient()

    from config_loader import get_current_hour

    # Always-night window around current Europe/Belgrade hour
    hour = get_current_hour("Europe/Belgrade")
    anti_ban = {
        "avoid_night_sending": True,
        "stealth_hours_start": hour,
        "stealth_hours_end": (hour + 1) % 24,
        "timezone": "Europe/Belgrade",
    }
    res = asyncio.run(sender_module.execute_task(store, task, client, live=True, anti_ban=anti_ban))
    assert res.status == "paused"
    assert "ночной режим" in res.reason
    assert client.calls == []


def test_permission_block_errors_include_banned_in_channel(tmp_path):
    for cls in (
        UserBannedInChannelError,
        UserNotParticipantError,
        ChatRestrictedError,
        PeerIdInvalidError,
        ChannelInvalidError,
    ):
        assert issubclass(cls, sender_module._PERMISSION_BLOCK_ERRORS)

    store = _make_store(tmp_path)
    _, task = _seed(store)
    client = FakeClient(error=UserBannedInChannelError(request=None))
    res = asyncio.run(sender_module.execute_task(store, task, client, live=True))
    assert res.status == "blocked"
    assert "UserBannedInChannelError" in res.reason


def test_mtproto_send_rejects_media_path_traversal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "content").mkdir()
    monkeypatch.setattr(sender_module, "_is_telethon_client", lambda _c: True)

    task = Task(
        campaign_id="c1",
        chat_id=CHAT_ID,
        account_session=ACCOUNT,
        publish_key="k1",
        slot="s1",
        text="hi",
        media_filename="../.env",
        random_id=1,
    )
    with pytest.raises(ValueError):
        asyncio.run(sender_module._mtproto_send(object(), task))


def test_mtproto_send_sets_document_mime_and_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    content = tmp_path / "content"
    content.mkdir()
    (content / "guide.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(sender_module, "_is_telethon_client", lambda _c: True)

    captured = {}

    class FakeTelethon:
        async def get_entity(self, chat_id):
            return SimpleNamespace(id=chat_id)

        async def upload_file(self, path):
            captured["uploaded_path"] = path
            return SimpleNamespace(name="uploaded")

        async def __call__(self, req):
            captured["req"] = req
            return SimpleNamespace(updates=[SimpleNamespace(message=SimpleNamespace(id=777))])

    task = Task(
        campaign_id="c1",
        chat_id=CHAT_ID,
        account_session=ACCOUNT,
        publish_key="k1",
        slot="s1",
        text="doc",
        media_filename="guide.pdf",
        random_id=42,
    )
    mid = asyncio.run(sender_module._mtproto_send(FakeTelethon(), task))
    assert mid == 777
    media = captured["req"].media
    assert isinstance(media, InputMediaUploadedDocument)
    assert media.mime_type == "application/pdf"
    assert any(isinstance(a, DocumentAttributeFilename) and a.file_name == "guide.pdf" for a in media.attributes)


def test_mtproto_send_text_only_uses_send_message_request(monkeypatch):
    from telethon.tl.functions.messages import SendMessageRequest

    monkeypatch.setattr(sender_module, "_is_telethon_client", lambda _c: True)
    captured = {}

    class FakeTelethon:
        async def get_entity(self, chat_id):
            return SimpleNamespace(id=chat_id)

        async def __call__(self, req):
            captured["req"] = req
            return SimpleNamespace(updates=[SimpleNamespace(message=SimpleNamespace(id=888))])

    task = Task(
        campaign_id="c1",
        chat_id=CHAT_ID,
        account_session=ACCOUNT,
        publish_key="k1",
        slot="s1",
        text="hello text",
        media_filename=None,
        random_id=99,
    )
    mid = asyncio.run(sender_module._mtproto_send(FakeTelethon(), task))
    assert mid == 888
    assert isinstance(captured["req"], SendMessageRequest)
    assert captured["req"].random_id == 99


def test_run_queue_skips_delay_on_blocked_task(tmp_path, monkeypatch):
    store = _make_store(tmp_path)
    _, task = _seed(store, spambot_status="restricted")
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(sender_module.asyncio, "sleep", fake_sleep)

    async def provider(_session):
        return FakeClient()

    processed = asyncio.run(
        sender_module.run_queue(
            store, provider, live=True, max_tasks=1, inter_task_delay=60.0, jitter_seconds=10.0
        )
    )
    assert processed == 1
    assert sleeps == []


def test_resolve_session_path_uses_sessions_dir(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    cfg = {"sessions_dir": str(sessions), "master_session": "tg_session"}
    resolved = resolve_session_path(config=cfg)
    assert Path(resolved) == sessions / "tg_session"

    resolved_ext = resolve_session_path("worker1.session", config=cfg)
    assert Path(resolved_ext) == sessions / "worker1"

    monkeypatch.setattr("serbian_discovery.resolve_session_path", lambda name=None: str(sessions / "tg_session"))
    disc = SerbianDiscovery()
    assert Path(disc.session_name) == sessions / "tg_session"


def test_main_live_uses_pipeline_mode_by_default(monkeypatch):
    import main as main_module

    called = {}

    async def fake_pipeline(live):
        called["live"] = live

    monkeypatch.setenv("BROADCAST_LIVE", "1")
    monkeypatch.delenv("BROADCAST_LEGACY", raising=False)
    monkeypatch.setattr(main_module.sys, "argv", ["main.py"])
    monkeypatch.setattr(main_module, "_pipeline_mode", fake_pipeline)
    monkeypatch.setattr(main_module, "write_pid", lambda _pid: None)
    monkeypatch.setattr(main_module, "remove_pid", lambda: None)

    asyncio.run(main_module.main_async())
    assert called == {"live": True}

