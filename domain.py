"""
Доменные модели конвейера «Рассылка».

Сущности:
• Candidate  — найденная площадка со статусом кандидата (поиск НЕ авторизует отправку);
• Permission — запись о разрешении: конкретный чат + допустимый аккаунт + тема + частота (+ срок);
• AccountRecord — аккаунт в реестре с согласием владельца;
• Campaign   — кампания: черновик → предпросмотр → утверждение → очередь → результат;
• Task       — задание очереди с стабильным ключом публикации (publish_key) и random_id.

Все модели сериализуются в JSON (data/*.json) и переживают перезапуск.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def make_publish_key(campaign_id: str, chat_id: int, account_session: str, slot: str) -> str:
    """Стабильный ключ публикации: один и тот же слот всегда даёт один ключ.

    Используется для идемпотентности (random_id) и защиты от двойной отправки.
    """
    raw = f"{campaign_id}|{chat_id}|{account_session}|{slot}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def make_random_id(publish_key: str) -> int:
    """Детерминированный random_id для MTProto-вызова из ключа публикации.

    Сохраняется в задании ДО отправки и учитывается при восстановлении.
    """
    return int(hashlib.sha256(("rid:" + publish_key).encode("utf-8")).hexdigest()[:8], 16) & 0x7FFFFFFF


def campaign_fingerprint(campaign: "Campaign") -> str:
    """Отпечаток утверждённого содержания кампании: текст + площадки + отправители.

    Если после утверждения меняется что-то из этого — отпечаток не совпадает
    и задание возвращается на повторное утверждение.
    """
    parts = [
        campaign.text.strip(),
        campaign.media_filename or "",
        "|".join(str(c) for c in sorted(campaign.chat_ids)),
        "|".join(f"{cid}={campaign.assignments.get(str(cid), '')}" for cid in sorted(campaign.chat_ids, key=str)),
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------
# Кандидат (найденная площадка)
# ----------------------------------------------------------------------
CANDIDATE_STATUSES = ("candidate", "needs_review", "approved", "rejected")


@dataclass
class Candidate:
    chat_id: int
    title: str = ""
    username: Optional[str] = None
    is_channel: bool = False
    members: int = 0
    source: str = ""                 # источник находки (поиск/каталог/ссылка оператора)
    found_at: float = field(default_factory=_now)
    checked_at: Optional[float] = None   # дата последней проверки
    relevance_basis: str = ""        # основание релевантности (тема/гео/ключевые слова)
    publication_rules: str = ""      # известные правила публикаций (если есть)
    status: str = "candidate"        # candidate | needs_review | approved | rejected
    review_note: str = ""
    id: str = field(default_factory=lambda: _new_id("cand"))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Candidate":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})
# ----------------------------------------------------------------------
# Реестр аккаунтов и разрешений
# ----------------------------------------------------------------------
SPAMBOT_STATUSES = ("unchecked", "clean", "restricted")
HUMAN_CHECK_STATUSES = ("not_required", "pending", "verified", "unchecked")


@dataclass
class AccountRecord:
    session_name: str
    owner_name: str = ""
    owner_consent: bool = False      # явное согласие владельца на автоматические действия
    consent_at: Optional[float] = None
    is_active: bool = True
    spambot_status: str = "unchecked"  # unchecked | clean | restricted
    spambot_checked_at: Optional[float] = None
    spambot_note: str = ""
    note: str = ""
    # Сетевая и device-гигиена
    proxy: Optional[str] = None      # socks5://user:pass@host:port или http://...
    device_model: str = ""
    system_version: str = ""
    app_version: str = ""
    lang_code: str = "en"
    system_lang_code: str = "en-US"
    # Прогрев и охлаждение
    warmup_started_at: Optional[float] = None
    daily_limit_override: Optional[int] = None
    flood_cooldown_until: Optional[float] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AccountRecord":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})


PERMISSION_STATUSES = ("active", "revoked", "expired")


@dataclass
class Permission:
    chat_id: int
    account_session: str             # допустимый аккаунт для этого чата
    topic: str = ""                  # тема публикаций
    frequency_per_day: int = 1       # частота публикаций
    admin_confirmation: str = ""     # чем подтверждено разрешение администратора
    human_check_status: str = "not_required"  # not_required | pending | verified | unchecked
    valid_until: Optional[float] = None  # срок разрешения (если зафиксирован)
    topic_id: Optional[int] = None       # ID темы форума (если публикация в топик)
    text_only: bool = False              # отправлять без медиа и превью ссылок
    status: str = "active"
    granted_by: str = "operator"
    granted_at: float = field(default_factory=_now)
    id: str = field(default_factory=lambda: _new_id("perm"))

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.valid_until is None:
            return False
        return (now if now is not None else _now()) >= self.valid_until

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Permission":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})


# ----------------------------------------------------------------------
# Кампания
# ----------------------------------------------------------------------
CAMPAIGN_STATUSES = ("draft", "preview", "approved", "paused", "needs_reapproval", "done")


@dataclass
class Campaign:
    title: str
    text: str
    chat_ids: list[int] = field(default_factory=list)
    assignments: dict[str, str] = field(default_factory=dict)  # chat_id(str) -> account_session
    media_filename: Optional[str] = None
    status: str = "draft"
    approved_fingerprint: Optional[str] = None
    approved_at: Optional[float] = None
    created_at: float = field(default_factory=_now)
    id: str = field(default_factory=lambda: _new_id("camp"))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Campaign":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})

    def fingerprint(self) -> str:
        return campaign_fingerprint(self)


# ----------------------------------------------------------------------
# Задание очереди
# ----------------------------------------------------------------------
TASK_STATUSES = ("queued", "sending", "sent", "failed", "unknown", "paused", "blocked", "needs_approval")
# Статусы, из которых задание считается «в работе» (занято воркером)
IN_FLIGHT_STATUSES = ("sending",)
# Терминальные статусы (повторная отправка запрещена без явного решения оператора)
TERMINAL_STATUSES = ("sent",)


@dataclass
class Task:
    campaign_id: str
    chat_id: int
    account_session: str
    publish_key: str
    slot: str                        # слот публикации (например, дата по плану)
    text: str = ""
    media_filename: Optional[str] = None  # изображение из content/ (если есть)
    topic_id: Optional[int] = None        # ID темы форума (reply_to)
    no_webpage: bool = False              # отключить превью ссылок
    random_id: int = 0               # сохраняется ДО вызова MTProto
    status: str = "queued"
    run_after: float = 0.0           # не отправлять раньше этого времени (FLOOD_WAIT и т.п.)
    message_id: Optional[int] = None  # сохраняется только после подтверждённой отправки
    worker_id: Optional[str] = None
    lease_expires: float = 0.0
    attempts: int = 0
    last_error: str = ""
    block_reason: str = ""
    sent_at: Optional[float] = None
    dry_run: bool = False
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    id: str = field(default_factory=lambda: _new_id("task"))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})


MEMBERSHIP_STATUSES = (
    "unknown",
    "member",
    "not_member",
    "pending_invite",
    "needs_human",
    "privacy_blocked",
    "banned",
)


@dataclass
class MembershipRecord:
    chat_id: int
    account_session: str
    status: str = "unknown"
    invite_link: Optional[str] = None
    source: str = "check"
    last_checked_at: Optional[float] = None
    last_attempt_at: Optional[float] = None
    last_error: str = ""
    attempts: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MembershipRecord":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})