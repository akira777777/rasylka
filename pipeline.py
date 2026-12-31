"""
Операции конвейера, общие для CLI и веб-панели.

Цепочка кампании: черновик → предпросмотр → утверждение → очередь → результат.
• approve_campaign — фиксирует отпечаток утверждённого текста/площадок/отправителей;
• update_campaign_fields — при изменении утверждённого содержания переводит
  кампанию в needs_reapproval, а её задания — в needs_approval (без авто-отправки);
• build_queue — создаёт задания из утверждённой кампании со стабильными ключами.
"""

from __future__ import annotations

import logging
from typing import Optional

from domain import Campaign, Task, make_publish_key, make_random_id
from store import PipelineStore

logger = logging.getLogger("pipeline")


def approve_campaign(store: PipelineStore, campaign_id: str) -> Optional[Campaign]:
    """Утверждает кампанию: переводит в approved и фиксирует отпечаток содержания."""
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        return None
    import time
    campaign.status = "approved"
    campaign.approved_fingerprint = campaign.fingerprint()
    campaign.approved_at = time.time()
    store.save_campaign(campaign)
    store.log_event("campaign_approved", "", campaign_id=campaign.id, title=campaign.title)
    return campaign


def update_campaign_fields(store: PipelineStore, campaign_id: str, **fields) -> Optional[Campaign]:
    """Меняет содержание кампании. Если кампания была утверждена — требует
    повторного утверждения, а задания возвращаются из очереди на повторное согласование.
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        return None
    was_approved = campaign.status == "approved" or (
        campaign.status == "paused" and bool(campaign.approved_fingerprint)
    )
    for key, value in fields.items():
        if hasattr(campaign, key) and key not in ("id", "status", "approved_fingerprint", "approved_at"):
            setattr(campaign, key, value)

    if was_approved:
        # Сначала переводим кампанию в needs_reapproval и сбрасываем отпечаток,
        # чтобы сбой в середине цикла по заданиям не оставил approved + новый текст.
        campaign.status = "needs_reapproval"
        campaign.approved_fingerprint = None
        campaign.approved_at = None
        store.save_campaign(campaign)
        # Задания утверждённой кампании, ещё не отправленные, — на повторное утверждение
        for task in store.list_tasks(status=("queued", "paused", "needs_approval")):
            if task.campaign_id == campaign.id:
                task.status = "needs_approval"
                task.block_reason = "содержание кампании изменилось после утверждения"
                store.update_task(task)
        store.log_event("campaign_needs_reapproval", "изменены текст, площадка или отправитель",
                        campaign_id=campaign.id)
    else:
        store.save_campaign(campaign)
    return campaign


def build_queue(store: PipelineStore, campaign_id: str, slot: str) -> list[Task]:
    """Ставит задания утверждённой кампании в очередь (по одному на чат).

    Отправитель берётся из campaign.assignments; задание жёстко закрепляется
    за этим аккаунтом. Дубликаты по publish_key не создаются.
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise ValueError(f"Кампания {campaign_id} не найдена")
    if campaign.status != "approved":
        raise ValueError(f"Кампания не утверждена (статус: {campaign.status})")

    tasks: list[Task] = []
    for chat_id in campaign.chat_ids:
        account = campaign.assignments.get(str(chat_id))
        if not account:
            raise ValueError(f"Для чата {chat_id} не назначен отправитель — заполните assignments")
        key = make_publish_key(campaign.id, int(chat_id), account, slot)
        active_perms = [
            p for p in store.list_permissions(chat_id=int(chat_id), account_session=account)
            if p.status == "active" and not p.is_expired()
        ]
        perm = active_perms[0] if active_perms else None
        topic_id = perm.topic_id if perm is not None else None
        text_only = bool(perm.text_only) if perm is not None else False
        task = Task(
            campaign_id=campaign.id,
            chat_id=int(chat_id),
            account_session=account,
            publish_key=key,
            slot=slot,
            text=campaign.text,
            media_filename=None if text_only else campaign.media_filename,
            topic_id=topic_id,
            no_webpage=text_only,
            random_id=make_random_id(key),
            status="queued",
        )
        tasks.append(store.add_task(task))
    store.log_event("queue_built", "", campaign_id=campaign.id, slot=slot, count=len(tasks))
    return tasks