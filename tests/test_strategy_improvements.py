import asyncio
import time
from types import SimpleNamespace

from domain import AccountRecord, Campaign, Permission, Task
from pipeline import approve_campaign, build_queue
from sender import execute_task
from store import PipelineStore


def _setup_store(tmp_path):
    store = PipelineStore(data_dir=tmp_path)
    store.upsert_account(
        AccountRecord(
            session_name="worker1",
            owner_name="Test",
            owner_consent=True,
            consent_at=time.time(),
            is_active=True,
            spambot_status="clean",
        )
    )
    return store


def test_build_queue_propagates_topic_id_and_text_only(tmp_path):
    store = _setup_store(tmp_path)
    store.upsert_permission(
        Permission(
            chat_id=-1002119905048,
            account_session="worker1",
            topic="Животные",
            frequency_per_day=1,
            human_check_status="verified",
            topic_id=30632,
            text_only=True,
            status="active",
        )
    )
    camp = Campaign(
        title="Forum test",
        text="Hello",
        chat_ids=[-1002119905048],
        assignments={"-1002119905048": "worker1"},
        media_filename="promo_dogsport.jpg",
    )
    store.save_campaign(camp)
    approve_campaign(store, camp.id)

    tasks = build_queue(store, camp.id, "2026-12-31-test")
    assert len(tasks) == 1
    assert tasks[0].topic_id == 30632
    assert tasks[0].media_filename is None
    assert tasks[0].no_webpage is True


def test_execute_task_blocks_payment_required_and_photos_forbidden(tmp_path):
    store = _setup_store(tmp_path)
    store.upsert_permission(
        Permission(
            chat_id=-1002533660576,
            account_session="worker1",
            topic="Paid",
            frequency_per_day=1,
            human_check_status="verified",
            status="active",
        )
    )
    store.upsert_permission(
        Permission(
            chat_id=-1001503239863,
            account_session="worker1",
            topic="No photos",
            frequency_per_day=1,
            human_check_status="verified",
            status="active",
        )
    )
    camp = Campaign(
        title="Errors test",
        text="Hello",
        chat_ids=[-1002533660576, -1001503239863],
        assignments={"-1002533660576": "worker1", "-1001503239863": "worker1"},
    )
    store.save_campaign(camp)
    approve_campaign(store, camp.id)
    t_paid, t_photo = build_queue(store, camp.id, "2026-12-31-err")

    class PaidClient:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("RPCError 403: ALLOW_PAYMENT_REQUIRED")

    class ChatSendPhotosForbiddenError(Exception):
        pass

    class PhotoForbiddenClient:
        async def send_message(self, *args, **kwargs):
            raise ChatSendPhotosForbiddenError("You cannot send photos in this chat")

    r1 = asyncio.run(execute_task(store, t_paid, PaidClient(), live=True))
    r2 = asyncio.run(execute_task(store, t_photo, PhotoForbiddenClient(), live=True))

    assert r1.status == "blocked"
    assert "ALLOW_PAYMENT_REQUIRED" in r1.reason
    assert r2.status == "blocked"
    assert "text_only=True" in r2.reason


def test_permission_and_task_backward_compat_defaults():
    p = Permission.from_dict({"chat_id": -1001, "account_session": "w"})
    assert p.topic_id is None
    assert p.text_only is False
    t = Task.from_dict({
        "campaign_id": "c",
        "chat_id": -1001,
        "account_session": "w",
        "publish_key": "k",
        "slot": "s",
    })
    assert t.topic_id is None
    assert t.no_webpage is False
