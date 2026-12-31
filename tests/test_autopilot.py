import asyncio
import time
from types import SimpleNamespace

from account_manager import AccountPool
from autopilot import run_cycle
from domain import AccountRecord, Campaign, Permission
from guards import pre_send_check
from pipeline import approve_campaign, build_queue
from store import PipelineStore
from supabase_sync import SupabaseAccountSync


class _FakeClient:
    def __init__(self, uid: int, spambot_reply: str = "Good news, no limits are currently applied."):
        self.uid = uid
        self.spambot_reply = spambot_reply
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
                entity=SimpleNamespace(id=777, bot=False),
                message=SimpleNamespace(id=1, message="Привет"),
            ),
            SimpleNamespace(
                is_user=False,
                is_channel=True,
                is_group=False,
                unread_count=0,
                entity=SimpleNamespace(id=-100999),
                message=SimpleNamespace(id=55, message="Пост"),
            ),
        ]

    async def send_read_acknowledge(self, entity):
        pass

    async def send_message(self, peer, text):
        self.sent.append((peer, text))

    async def get_messages(self, peer, limit=1):
        return [SimpleNamespace(message=self.spambot_reply)]

    async def send_reaction(self, entity, msg_id, emoji):
        self.reactions.append((entity.id, msg_id, emoji))


def test_sync_with_store_backfills_missing_profile_fields(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_account(AccountRecord(session_name="s1", spambot_status="clean"))

    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))
    pool.add_account("s1", str(tmp_path / "s1.session"), daily_limit=15)
    pool.sync_with_store(store)

    rec = store.get_account("s1")
    assert rec.device_model
    assert rec.system_version
    assert rec.app_version
    assert rec.warmup_started_at is not None
    assert rec.spambot_status == "clean"
    assert pool.accounts[0].daily_limit == 3


def test_pre_send_check_enforces_effective_warmup_limit(tmp_path):
    store = PipelineStore(tmp_path / "data")
    now = time.time()
    store.upsert_account(
        AccountRecord(
            session_name="acc1",
            owner_consent=True,
            is_active=True,
            warmup_started_at=now - 1 * 86400,  # день 1 -> лимит 3
        )
    )
    store.upsert_permission(
        Permission(chat_id=-1001, account_session="acc1", frequency_per_day=10, human_check_status="verified")
    )
    camp = Campaign(title="C", text="Hi", chat_ids=[-1001], assignments={"-1001": "acc1"})
    store.save_campaign(camp)
    approve_campaign(store, camp.id)

    # Имитируем 3 уже отправленных сегодня сообщения этим аккаунтом
    for i in range(3):
        (t,) = build_queue(store, camp.id, f"2026-12-31-k{i}")
        t.status = "sent"
        t.sent_at = now
        store.update_task(t)

    (t_next,) = build_queue(store, camp.id, "2026-12-31-next")
    res = pre_send_check(store, t_next, anti_ban={"daily_limit_per_account": 15, "avoid_night_sending": False})
    assert not res.ok
    assert res.new_status == "paused"
    assert "3/3" in res.reason


def test_supabase_pull_preserves_local_defaults(tmp_path):
    store = PipelineStore(tmp_path / "data")
    store.upsert_account(
        AccountRecord(
            session_name="acc1",
            owner_consent=True,
            device_model="iPhone 15 Pro",
            system_version="iOS 17.5",
            app_version="10.14.2",
            warmup_started_at=1700000000.0,
        )
    )
    sb = SupabaseAccountSync("https://example.supabase.co", "key")
    sb._request = lambda m, p, payload=None, extra_headers=None: [
        {
            "session_name": "acc1",
            "spambot_status": "clean",
            "proxy": "socks5://1.2.3.4:1080",
            "device_model": "",
            "warmup_started_at": None,
        }
    ]
    pulled = sb.pull_to_store(store, preserve_local_defaults=True)
    assert pulled == 1
    rec = store.get_account("acc1")
    assert rec.proxy == "socks5://1.2.3.4:1080"
    assert rec.spambot_status == "clean"
    assert rec.device_model == "iPhone 15 Pro"
    assert rec.warmup_started_at == 1700000000.0
    assert rec.owner_consent is True


def test_autopilot_run_cycle_dry_and_live(tmp_path):
    store = PipelineStore(tmp_path / "data")
    (tmp_path / "a1.session").write_bytes(b"")
    (tmp_path / "a2.session").write_bytes(b"")

    pool = AccountPool(sessions_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))
    pool.add_account("a1", str(tmp_path / "a1.session"), daily_limit=15)
    pool.add_account("a2", str(tmp_path / "a2.session"), daily_limit=15)
    pool.discover_sessions = lambda: None  # не трогаем реальные sessions/

    msg_file = tmp_path / "message.txt"
    msg_file.write_text("Тестовое сообщение", encoding="utf-8")

    cfg = {"anti_ban": {"daily_limit_per_account": 15, "avoid_night_sending": False}, "pause_between_messages": 0}

    # Dry-run
    rep_dry = asyncio.run(
        run_cycle(store, pool, config=cfg, live=False, message_path=str(msg_file), skip_supabase=True)
    )
    assert rep_dry["mode"] == "dry-run"
    assert rep_dry["accounts_total"] == 2
    assert rep_dry["accounts_connected"] == 0
    assert rep_dry["message_chars"] > 0

    # Live with fake clients + fake Supabase
    clients = {"a1": _FakeClient(101), "a2": _FakeClient(102)}

    async def provider(name: str):
        return clients.get(name)

    sb_calls = []
    sb = SupabaseAccountSync("https://example.supabase.co", "key")

    def fake_req(method, path, payload=None, extra_headers=None):
        sb_calls.append((method, path))
        return []

    sb._request = fake_req

    rep_live = asyncio.run(
        run_cycle(
            store,
            pool,
            config=cfg,
            live=True,
            message_path=str(msg_file),
            force_spambot=True,
            supabase=sb,
            client_provider=provider,
        )
    )
    assert rep_live["mode"] == "live"
    assert rep_live["accounts_connected"] == 2
    assert rep_live["spambot_checked"] == 2
    assert rep_live["accounts_clean"] == 2 or store.get_account("a1").spambot_status == "clean"
    assert rep_live["warmup"]["dm_replies"] == 2
    assert rep_live["warmup"]["reactions"] == 2
    assert rep_live["warmup"]["cross_messages"] == 2
    assert rep_live["supabase_pushed"] == 2
    assert any(m == "GET" for m, _ in sb_calls)
    assert any(m == "POST" for m, _ in sb_calls)
