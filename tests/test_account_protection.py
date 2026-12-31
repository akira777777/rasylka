import asyncio
import time
from types import SimpleNamespace

from account_manager import check_spambot, get_device_profile, parse_proxy
from domain import AccountRecord, Campaign, Permission
from guards import effective_account_daily_limit
from pipeline import approve_campaign, build_queue
from sender import FloodWaitError, execute_task
from store import PipelineStore
from warmup_worker import run_warmup_cycle


def test_parse_proxy_and_device_profile():
    p = parse_proxy("socks5://user1:pass1@127.0.0.1:1080")
    assert p == {
        "proxy_type": "socks5",
        "addr": "127.0.0.1",
        "port": 1080,
        "rdns": True,
        "username": "user1",
        "password": "pass1",
    }
    assert parse_proxy("") is None

    prof1 = get_device_profile("account-1")
    prof2 = get_device_profile("account-1")
    assert prof1 == prof2
    assert prof1["device_model"]

    rec = AccountRecord(session_name="account-1", device_model="CustomPhone X")
    prof_custom = get_device_profile("account-1", rec)
    assert prof_custom["device_model"] == "CustomPhone X"


def test_effective_account_daily_limit_ramp_and_cooldown():
    now = time.time()
    acc_new = AccountRecord(session_name="a1", warmup_started_at=now - 1 * 86400)
    assert effective_account_daily_limit(acc_new, base_limit=30, now=now) == 3

    acc_mid = AccountRecord(session_name="a1", warmup_started_at=now - 4 * 86400)
    assert effective_account_daily_limit(acc_mid, base_limit=30, now=now) == 7

    acc_warm = AccountRecord(session_name="a1", warmup_started_at=now - 12 * 86400)
    assert effective_account_daily_limit(acc_warm, base_limit=30, now=now) == 30

    acc_cool = AccountRecord(
        session_name="a1",
        warmup_started_at=now - 12 * 86400,
        flood_cooldown_until=now + 3600,
    )
    assert effective_account_daily_limit(acc_cool, base_limit=30, now=now) == 15


def test_check_spambot_updates_store(tmp_path):
    store = PipelineStore(tmp_path / "db.sqlite")
    store.upsert_account(AccountRecord(session_name="acc1", owner_consent=True, is_active=True))

    class CleanBotClient:
        async def send_message(self, peer, text):
            pass

        async def get_messages(self, peer, limit=1):
            return [SimpleNamespace(message="Good news, no limits are currently applied to your account.")]

    status = asyncio.run(check_spambot(CleanBotClient(), store, "acc1"))
    assert status == "clean"
    assert store.get_account("acc1").spambot_status == "clean"


def test_flood_wait_sets_extended_cooldown(tmp_path):
    store = PipelineStore(tmp_path / "db.sqlite")
    store.upsert_account(AccountRecord(session_name="acc1", owner_consent=True, is_active=True))
    store.upsert_permission(
        Permission(chat_id=-1001, account_session="acc1", human_check_status="verified", status="active")
    )
    camp = Campaign(title="T", text="Hi", chat_ids=[-1001], assignments={"-1001": "acc1"})
    store.save_campaign(camp)
    approve_campaign(store, camp.id)
    (task,) = build_queue(store, camp.id, "2026-12-31-fw")

    class FloodClient:
        async def send_message(self, *args, **kwargs):
            err = FloodWaitError("wait")
            err.seconds = 20
            raise err

    res = asyncio.run(execute_task(store, task, FloodClient(), live=True))
    assert res.status == "queued"
    acc = store.get_account("acc1")
    assert acc.flood_cooldown_until is not None
    assert acc.flood_cooldown_until > time.time()


def test_warmup_worker_cycle(tmp_path):
    store = PipelineStore(tmp_path / "db.sqlite")

    class FakeWarmupClient:
        def __init__(self, uid):
            self.uid = uid
            self.sent = []
            self.reactions = []

        async def get_me(self):
            return SimpleNamespace(id=self.uid, username=f"user_{self.uid}")

        async def get_dialogs(self, limit=15):
            return [
                SimpleNamespace(
                    is_user=True,
                    is_channel=False,
                    is_group=False,
                    unread_count=1,
                    entity=SimpleNamespace(id=999, bot=False),
                    message=SimpleNamespace(id=1, message="Привет, как дела?"),
                ),
                SimpleNamespace(
                    is_user=False,
                    is_channel=True,
                    is_group=False,
                    unread_count=0,
                    entity=SimpleNamespace(id=-100500),
                    message=SimpleNamespace(id=42, message="Пост"),
                ),
            ]

        async def send_read_acknowledge(self, entity):
            pass

        async def send_message(self, peer, text):
            self.sent.append((peer, text))

        async def send_reaction(self, entity, msg_id, emoji):
            self.reactions.append((entity.id, msg_id, emoji))

    c1 = FakeWarmupClient(101)
    c2 = FakeWarmupClient(102)
    stats = asyncio.run(run_warmup_cycle([("acc1", c1), ("acc2", c2)], store))
    assert stats["dm_replies"] == 2
    assert stats["reactions"] == 2
    assert stats["cross_messages"] == 2

    store.set_halt("test")
    try:
        halted = asyncio.run(run_warmup_cycle([("acc1", c1), ("acc2", c2)], store))
        assert halted == {"skipped": "halted"}
    finally:
        store.clear_halt()


def test_account_pool_sync_with_store(tmp_path):
    from account_manager import AccountPool

    store = PipelineStore(tmp_path / "db.sqlite")
    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))
    pool.add_account("acc-sync-1", str(tmp_path / "acc-sync-1.session"), daily_limit=30)
    pool.sync_with_store(store)

    rec = store.get_account("acc-sync-1")
    assert rec is not None
    assert rec.device_model
    assert rec.warmup_started_at is not None

    rec.proxy = "socks5://127.0.0.1:9050"
    store.upsert_account(rec)
    pool.sync_with_store(store)
    assert pool.accounts[0].proxy == "socks5://127.0.0.1:9050"
    assert pool.accounts[0].daily_limit == 3  # день 0 прогрева
