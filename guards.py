"""
Проверки перед вызовом Telegram.

guards.pre_send_check(store, task) заново проверяет всё, что могло измениться
с момента постановки задания в очередь:

1. Аварийная остановка (HALT) — блокирует ЛЮБЫЕ новые запросы.
2. Кампания: существует, статус approved, отпечаток (текст+площадки+отправители)
   не изменился после утверждения — иначе needs_reapproval.
3. Паузы: аккаунт / чат / кампания — иначе paused с причиной.
4. Реестр: аккаунт существует, владелец дал согласие, аккаунт активен.
5. Разрешение: для пары (чат, аккаунт) есть активное разрешение, не истекло.
6. Частота: суточный лимит публикаций в чат по правилу разрешения.

Любой отказ фиксируется в журнале событий с причиной (guards.log_block).
Старые точки входа (main.py, web_manager, orchestrator) вызывают
guards.check_global(), чтобы хотя бы HALT/паузы действовали и на них.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from config_loader import DEFAULT_TIMEZONE, get_current_hour
from domain import Task
from store import PipelineStore

logger = logging.getLogger("guards")


@dataclass
class GuardResult:
    ok: bool
    reason: str = ""
    new_status: Optional[str] = None  # paused | blocked | needs_approval | None


def check_global(store: PipelineStore) -> GuardResult:
    """Лёгкая проверка для старых точек входа: только HALT и глобальные паузы кампании."""
    if store.is_halted():
        return GuardResult(False, "аварийная остановка (HALT)", "blocked")
    return GuardResult(True)


def _is_night_hour(anti_ban: dict, hour: Optional[int] = None) -> bool:
    if not anti_ban.get("avoid_night_sending", False):
        return False
    tz_name = anti_ban.get("timezone") or DEFAULT_TIMEZONE
    h = get_current_hour(tz_name) if hour is None else hour
    start = int(anti_ban.get("stealth_hours_start", 22))
    end = int(anti_ban.get("stealth_hours_end", 8))
    if start > end:
        return h >= start or h < end
    return start <= h < end


def effective_account_daily_limit(account, base_limit: int = 30, now: Optional[float] = None) -> int:
    """Прогрессивный суточный лимит аккаунта с учётом прогрева и охлаждения после FloodWait."""
    import time as _time
    ts = _time.time() if now is None else now
    limit = account.daily_limit_override if getattr(account, "daily_limit_override", None) else base_limit
    warmup_at = getattr(account, "warmup_started_at", None)
    if warmup_at is not None:
        days = max(0.0, (ts - warmup_at) / 86400.0)
        if days < 3:
            limit = min(limit, 3)
        elif days < 6:
            limit = min(limit, 7)
        elif days < 10:
            limit = min(limit, 15)
    cooldown_until = getattr(account, "flood_cooldown_until", None)
    if cooldown_until is not None and cooldown_until > ts:
        limit = max(1, limit // 2)
    return max(1, int(limit))


def pre_send_check(store: PipelineStore, task: Task, anti_ban: Optional[dict] = None,
                   current_hour: Optional[int] = None) -> GuardResult:
    """Полная повторная проверка задания перед вызовом Telegram."""

    # 1. Аварийная остановка
    if store.is_halted():
        return GuardResult(False, "аварийная остановка (HALT)", "blocked")

    # 2. Кампания: статус и неизменность утверждённого содержания
    campaign = store.get_campaign(task.campaign_id)
    if campaign is None:
        return GuardResult(False, f"кампания {task.campaign_id} не найдена", "blocked")
    if campaign.status == "paused":
        return GuardResult(False, "кампания на паузе", "paused")
    if campaign.status != "approved":
        return GuardResult(False, f"кампания не утверждена (статус {campaign.status})", "needs_approval")
    if not campaign.approved_fingerprint or campaign.fingerprint() != campaign.approved_fingerprint:
        return GuardResult(
            False,
            "утверждённые текст, площадка или отправитель изменились — нужно повторное утверждение",
            "needs_approval",
        )
    if store.pause_active("campaign", campaign.id):
        return GuardResult(False, "пауза кампании", "paused")

    # 3. Паузы аккаунта и чата
    if store.pause_active("account", task.account_session):
        return GuardResult(False, f"пауза аккаунта {task.account_session}", "paused")
    if store.pause_active("chat", str(task.chat_id)):
        return GuardResult(False, f"пауза чата {task.chat_id} (SLOWMODE/ограничение)", "paused")

    # 4. Реестр аккаунтов: согласие владельца и активность
    account = store.get_account(task.account_session)
    if account is None:
        return GuardResult(False, f"аккаунт {task.account_session} отсутствует в реестре", "blocked")
    if not account.owner_consent:
        return GuardResult(False, f"владелец аккаунта {task.account_session} не дал согласия", "blocked")
    if not account.is_active:
        return GuardResult(False, f"аккаунт {task.account_session} деактивирован", "blocked")
    if account.spambot_status == "restricted":
        return GuardResult(
            False,
            f"аккаунт {task.account_session} имеет ограничение @SpamBot",
            "blocked",
        )

    # 5. Разрешение для пары (чат, аккаунт)
    perms = [
        p for p in store.list_permissions(chat_id=task.chat_id, account_session=task.account_session)
        if p.status == "active" and not p.is_expired()
    ]
    if not perms:
        revoked = store.list_permissions(chat_id=task.chat_id, account_session=task.account_session)
        if revoked:
            reason = "разрешение для чата отозвано или истекло"
        else:
            reason = f"нет разрешения администратора для чата {task.chat_id} и аккаунта {task.account_session}"
        return GuardResult(False, reason, "blocked")

    # 6. Проверка «Я не бот» и частота публикаций в чат
    perm = perms[0]
    if perm.human_check_status not in ("not_required", "verified"):
        return GuardResult(
            False,
            f"проверка «Я не бот» не подтверждена для чата {task.chat_id} и аккаунта {task.account_session} "
            f"(статус: {perm.human_check_status})",
            "blocked",
        )
    sent = store.sent_today_count(task.chat_id)
    if sent >= perm.frequency_per_day:
        return GuardResult(
            False,
            f"частота исчерпана: {sent}/{perm.frequency_per_day} за сутки в чат {task.chat_id}",
            "paused",
        )

    # 7. Антибан-лимиты (если передана секция anti_ban из config.json)
    if anti_ban:
        if _is_night_hour(anti_ban, hour=current_hour):
            return GuardResult(False, "ночной режим (avoid_night_sending)", "paused")
        acc_limit = int(anti_ban.get("daily_limit_per_account", 0) or 0)
        if acc_limit > 0:
            eff_limit = effective_account_daily_limit(account, base_limit=acc_limit)
            acc_sent = store.sent_today_by_account(task.account_session)
            if acc_sent >= eff_limit:
                return GuardResult(
                    False,
                    f"дневной лимит аккаунта {task.account_session} исчерпан: {acc_sent}/{eff_limit}",
                    "paused",
                )
        total_limit = int(anti_ban.get("max_daily_messages_total", 0) or 0)
        if total_limit > 0:
            total_sent = store.sent_today_total()
            if total_sent >= total_limit:
                return GuardResult(
                    False,
                    f"глобальный дневной лимит исчерпан: {total_sent}/{total_limit}",
                    "paused",
                )

    return GuardResult(True)


def apply_guard_result(store: PipelineStore, task: Task, result: GuardResult) -> Task:
    """Фиксирует отказ проверки в задании и журнале (причина видна оператору)."""
    if result.ok:
        return task
    task.status = result.new_status or "blocked"
    task.block_reason = result.reason
    task.worker_id = None
    store.update_task(task)
    store.log_event("task_blocked", result.reason, task_id=task.id, chat_id=task.chat_id,
                    account=task.account_session, publish_key=task.publish_key)
    logger.warning("Задание %s заблокировано (%s): %s", task.id, task.status, result.reason)
    return task