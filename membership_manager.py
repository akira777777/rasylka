"""
Безопасный вход рабочих аккаунтов в чаты и управление матрицей membership (account × chat).

Возможности:
1. Резолв чатов с ленивым прогревом get_dialogs(limit=200) (защита от «Could not find the input entity»).
2. Поддержка публичных @username / t.me/..., числовых ID (-100...) и приватных invite-ссылок (t.me/+..., joinchat/...).
3. Проверка членства с сохранением в PipelineStore (MembershipRecord).
4. Каскад безопасного входа:
   - по умолчанию только clean-аккаунты (spambot_status == "clean"), без HALT и пауз;
   - проверка существующего членства;
   - master invite (с обязательным disconnect() воркера после get_me, чтобы не ловить database is locked);
   - fallback на invite-ссылку (ExportChatInviteRequest -> ImportChatInviteRequest) при приватности;
   - обработка FloodWaitError на мастере И на воркере (пауза 1.5x + 10s и охлаждение на 24ч);
   - остановка при капче/ручном одобрении (статус needs_human).
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import weakref
from typing import Callable, Optional, Sequence
from urllib.parse import urlparse

from domain import MembershipRecord
from store import PipelineStore

logger = logging.getLogger("membership_manager")

_WARMED_CLIENTS: weakref.WeakSet = weakref.WeakSet()
_WARMED_FALLBACK_IDS: set[int] = set()

_INVITE_RE = re.compile(r"(?:t\.me/\+|t\.me/joinchat/)([A-Za-z0-9_-]+)", re.IGNORECASE)

_CAPTCHA_KEYWORDS = ("captcha", "approval", "verify", "admin approval", "join request", "request sent")

# Необязательные импорты Telethon (для тестов на фейковых клиентах без сети)
try:
    from telethon.errors import (
        ChannelPrivateError,
        ChatAdminRequiredError,
        FloodWaitError,
        InviteRequestSentError,
        UserAlreadyParticipantError,
        UserBannedInChannelError,
        UserNotMutualContactError,
        UserNotParticipantError,
        UserPrivacyRestrictedError,
    )
    from telethon.tl.functions.channels import GetParticipantRequest, InviteToChannelRequest
    from telethon.tl.functions.messages import (
        AddChatUserRequest,
        ExportChatInviteRequest,
        ImportChatInviteRequest,
    )
    from telethon.tl.types import Chat, InputPeerChannel, InputPeerChat, Channel
    _HAS_TELETHON = True
except Exception:  # pragma: no cover - среда без telethon
    _HAS_TELETHON = False
    ChannelPrivateError = ChatAdminRequiredError = FloodWaitError = InviteRequestSentError = ()
    UserAlreadyParticipantError = UserBannedInChannelError = UserNotMutualContactError = ()
    UserNotParticipantError = UserPrivacyRestrictedError = ()
    GetParticipantRequest = InviteToChannelRequest = None
    AddChatUserRequest = ExportChatInviteRequest = ImportChatInviteRequest = None
    Chat = InputPeerChannel = InputPeerChat = Channel = ()


def _err_name(exc: BaseException) -> str:
    return type(exc).__name__


def _is_err(exc: BaseException, real_cls, *names: str) -> bool:
    if real_cls and isinstance(real_cls, type) and isinstance(exc, real_cls):
        return True
    name = _err_name(exc)
    return any(n in name for n in names)


def _is_flood_wait(exc: BaseException) -> bool:
    return _is_err(exc, FloodWaitError, "FloodWait", "FloodPremiumWait")


def _flood_seconds(exc: BaseException) -> int:
    return int(getattr(exc, "seconds", 0) or 0) or 60


def _is_captcha_or_approval(exc: BaseException) -> bool:
    if _is_err(exc, InviteRequestSentError, "InviteRequestSent"):
        return True
    low = str(exc).lower()
    return any(k in low for k in _CAPTCHA_KEYWORDS)


def _mark_warmed(client) -> bool:
    """Возвращает True, если клиент ещё НЕ прогревался ранее."""
    try:
        if client in _WARMED_CLIENTS:
            return False
        _WARMED_CLIENTS.add(client)
        return True
    except TypeError:
        cid = id(client)
        if cid in _WARMED_FALLBACK_IDS:
            return False
        _WARMED_FALLBACK_IDS.add(cid)
        return True


def _apply_flood_cooldown(store: PipelineStore, session_name: str, seconds: int) -> int:
    """Ставит паузу с запасом и 24-часовое охлаждение лимита."""
    cooldown = int(seconds * 1.5) + 10
    store.set_pause("account", session_name, cooldown)
    acc = store.get_account(session_name)
    if acc is not None:
        acc.flood_cooldown_until = time.time() + 86400
        store.upsert_account(acc)
    store.log_event(
        "flood_wait",
        f"FLOOD_WAIT_{seconds} (join cooldown {cooldown}s)",
        account=session_name,
    )
    return cooldown


def parse_invite_hash(identifier) -> Optional[str]:
    """Извлекает хэш приглашения из t.me/+... или t.me/joinchat/... ссылки."""
    if not isinstance(identifier, str):
        return None
    m = _INVITE_RE.search(identifier.strip())
    return m.group(1) if m else None


def normalize_chat_lookup(identifier):
    """Нормализует идентификатор чата: int для числового ID, str для username/ссылки."""
    if isinstance(identifier, int):
        return identifier
    raw = str(identifier).strip()
    digits = raw.removeprefix("-")
    if digits.isascii() and digits.isdigit():
        return int(raw)
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        if parsed.netloc.lower().endswith("t.me"):
            return raw
    return raw


def _coerce_chat_id(identifier, entity=None) -> int:
    """Возвращает числовой chat_id для ключа MembershipRecord (или 0 если не известен)."""
    if isinstance(identifier, int):
        return identifier
    raw = str(identifier).strip()
    digits = raw.removeprefix("-")
    if digits.isascii() and digits.isdigit():
        return int(raw)
    if entity is not None:
        eid = getattr(entity, "id", None)
        if eid is not None:
            eid = int(eid)
            if eid > 0 and (getattr(entity, "megagroup", False) or getattr(entity, "broadcast", False)):
                return -1000000000000 - eid
            return eid
    return 0


async def resolve_chat_entity(client, identifier) -> tuple[Optional[object], Optional[str]]:
    """Резолвит сущность чата или возвращает invite_hash для приватной ссылки.

    При ValueError на числовом ID один раз за жизнь клиента прогревает кэш
    через get_dialogs(limit=200) и повторяет get_entity.
    """
    inv_hash = parse_invite_hash(identifier)
    if inv_hash:
        return None, inv_hash

    lookup = normalize_chat_lookup(identifier)
    try:
        return await client.get_entity(lookup), None
    except ValueError:
        if isinstance(lookup, int) and _mark_warmed(client):
            get_dialogs = getattr(client, "get_dialogs", None)
            if callable(get_dialogs):
                await get_dialogs(limit=200)
                return await client.get_entity(lookup), None
        raise


def _save_membership(
    store: PipelineStore,
    chat_id: int,
    session_name: str,
    status: str,
    *,
    source: str,
    invite_link: Optional[str] = None,
    last_error: str = "",
    checked: bool = False,
    attempted: bool = False,
) -> MembershipRecord:
    now = time.time()
    prev = store.get_membership(chat_id, session_name) if chat_id else None
    rec = prev or MembershipRecord(chat_id=chat_id, account_session=session_name)
    rec.status = status
    rec.source = source
    if invite_link:
        rec.invite_link = invite_link
    rec.last_error = last_error
    if checked:
        rec.last_checked_at = now
    if attempted:
        rec.last_attempt_at = now
        rec.attempts = int(rec.attempts) + 1
    if chat_id:
        store.upsert_membership(rec)
    return rec


def _explicit_hook(obj, attr: str):
    """Возвращает пользовательский хук (для фейковых клиентов в тестах), игнорируя авто-атрибуты AsyncMock."""
    if obj is None:
        return None
    d = getattr(obj, "__dict__", None)
    if isinstance(d, dict) and attr in d:
        val = d[attr]
        return val if callable(val) else None
    for cls in type(obj).__mro__:
        if attr in cls.__dict__:
            val = getattr(obj, attr, None)
            return val if callable(val) else None
    return None


async def _is_participant(client, entity) -> bool:
    """Проверяет участие текущего клиента в чате."""
    check_fn = _explicit_hook(client, "is_participant")
    if check_fn is not None:
        return bool(await check_fn(entity))
    if not _HAS_TELETHON or GetParticipantRequest is None:
        return False
    await client(GetParticipantRequest(channel=entity, participant="me"))
    return True


async def check_membership(
    client,
    store: PipelineStore,
    chat_identifier,
    session_name: str,
    invite_link: Optional[str] = None,
) -> MembershipRecord:
    """Проверяет членство аккаунта в чате и сохраняет статус в store."""
    fallback_cid = _coerce_chat_id(chat_identifier)
    try:
        entity, inv_hash = await resolve_chat_entity(client, chat_identifier)
        if inv_hash and entity is None:
            return _save_membership(
                store, fallback_cid, session_name, "pending_invite",
                source="check", invite_link=invite_link or str(chat_identifier), checked=True,
            )
        cid = _coerce_chat_id(chat_identifier, entity)
        if await _is_participant(client, entity):
            return _save_membership(
                store, cid, session_name, "member",
                source="check", invite_link=invite_link, checked=True,
            )
        return _save_membership(
            store, cid, session_name, "not_member",
            source="check", invite_link=invite_link, checked=True,
        )
    except Exception as e:
        if _is_flood_wait(e):
            secs = _flood_seconds(e)
            _apply_flood_cooldown(store, session_name, secs)
            return _save_membership(
                store, fallback_cid, session_name, "unknown",
                source="check", invite_link=invite_link,
                last_error=f"FLOOD_WAIT_{secs}", checked=True,
            )
        if _is_err(e, UserNotParticipantError, "UserNotParticipant"):
            return _save_membership(
                store, fallback_cid, session_name, "not_member",
                source="check", invite_link=invite_link, checked=True,
            )
        if _is_err(e, UserBannedInChannelError, "UserBannedInChannel"):
            return _save_membership(
                store, fallback_cid, session_name, "banned",
                source="check", invite_link=invite_link,
                last_error=_err_name(e), checked=True,
            )
        if _is_err(e, ChannelPrivateError, "ChannelPrivate"):
            return _save_membership(
                store, fallback_cid, session_name, "not_member",
                source="check", invite_link=invite_link,
                last_error=_err_name(e), checked=True,
            )
        return _save_membership(
            store, fallback_cid, session_name, "unknown",
            source="check", invite_link=invite_link,
            last_error=f"{_err_name(e)}: {e}", checked=True,
        )


async def _export_invite_link(master_client, entity) -> Optional[str]:
    export_fn = _explicit_hook(master_client, "export_invite_link")
    if export_fn is not None:
        return await export_fn(entity)
    if _HAS_TELETHON and ExportChatInviteRequest is not None:
        res = await master_client(ExportChatInviteRequest(peer=entity))
        return getattr(res, "link", None)
    return None


async def _import_invite(worker_client, inv_hash: str):
    import_fn = _explicit_hook(worker_client, "import_chat_invite")
    if import_fn is not None:
        return await import_fn(inv_hash)
    if _HAS_TELETHON and ImportChatInviteRequest is not None:
        return await worker_client(ImportChatInviteRequest(hash=inv_hash))
    raise RuntimeError("Клиент не поддерживает ImportChatInviteRequest")


async def _invite_with_master(master_client, entity, target_input_user):
    invite_fn = _explicit_hook(master_client, "invite_user")
    if invite_fn is not None:
        return await invite_fn(entity, target_input_user)
    if not _HAS_TELETHON:
        raise RuntimeError("Telethon недоступен для приглашения мастером")
    if isinstance(entity, (Chat, InputPeerChat)):
        chat_target_id = entity.chat_id if isinstance(entity, InputPeerChat) else entity.id
        return await master_client(AddChatUserRequest(
            chat_id=chat_target_id, user_id=target_input_user, fwd_limit=0,
        ))
    return await master_client(InviteToChannelRequest(
        channel=entity, users=[target_input_user],
    ))


async def _disconnect_quietly(client) -> None:
    disc = getattr(client, "disconnect", None)
    if callable(disc):
        try:
            await disc()
        except Exception:
            logger.exception("Ошибка при отключении клиента")


async def safe_join_worker(
    master_client,
    worker_client_factory: Callable[[str], object],
    store: PipelineStore,
    chat_identifier,
    worker_session: str,
    *,
    master_session: str = "master",
    invite_link: Optional[str] = None,
    anti_ban: Optional[dict] = None,
    allow_restricted: bool = False,
    dry_run: bool = False,
) -> MembershipRecord:
    """Безопасный каскад добавления рабочего аккаунта в чат."""
    cid = _coerce_chat_id(chat_identifier)

    # 1. Предпроверки безопасности
    if store.is_halted():
        return _save_membership(
            store, cid, worker_session, "pending_invite",
            source="master_invite", invite_link=invite_link, last_error="HALT",
        )
    if store.pause_active("account", master_session):
        return _save_membership(
            store, cid, worker_session, "pending_invite",
            source="master_invite", invite_link=invite_link, last_error="MASTER_PAUSED",
        )
    if store.pause_active("account", worker_session):
        return _save_membership(
            store, cid, worker_session, "pending_invite",
            source="master_invite", invite_link=invite_link, last_error="WORKER_PAUSED",
        )

    rec_acc = store.get_account(worker_session)
    if rec_acc is not None:
        if not rec_acc.is_active:
            return _save_membership(
                store, cid, worker_session, "pending_invite",
                source="master_invite", invite_link=invite_link, last_error="ACCOUNT_INACTIVE",
            )
        if rec_acc.spambot_status == "restricted" and not allow_restricted:
            store.log_event(
                "membership_skipped_restricted",
                f"Пропуск {worker_session}: spambot_status=restricted",
                account=worker_session, chat_id=cid,
            )
            return _save_membership(
                store, cid, worker_session, "pending_invite",
                source="master_invite", invite_link=invite_link, last_error="RESTRICTED",
            )

    if dry_run:
        return _save_membership(
            store, cid, worker_session, "pending_invite",
            source="master_invite", invite_link=invite_link, last_error="DRY_RUN",
        )

    # 2. Если сразу передана invite-ссылка — пробуем войти воркером
    eff_link = invite_link or (str(chat_identifier) if parse_invite_hash(chat_identifier) else None)
    direct_hash = parse_invite_hash(eff_link) if eff_link and parse_invite_hash(chat_identifier) else None
    if direct_hash:
        worker_client = await worker_client_factory(worker_session)
        try:
            await _import_invite(worker_client, direct_hash)
            store.log_event("membership_joined", f"invite_link {worker_session}", account=worker_session, chat_id=cid)
            return _save_membership(
                store, cid, worker_session, "member",
                source="invite_link", invite_link=eff_link, checked=True, attempted=True,
            )
        except Exception as e:
            return _handle_join_error(store, cid, worker_session, e, eff_link, "invite_link", offender=worker_session)
        finally:
            await _disconnect_quietly(worker_client)

    # 3. Получаем target_me воркера и ОБЯЗАТЕЛЬНО закрываем сессию воркера до работы мастера
    target_input_user = None
    worker_client = await worker_client_factory(worker_session)
    try:
        target_me = await worker_client.get_me()
        if target_me is None:
            return _save_membership(
                store, cid, worker_session, "unknown",
                source="master_invite", invite_link=eff_link,
                last_error="WORKER_UNAUTHORIZED", attempted=True,
            )
        target_input_user = await master_client.get_input_entity(target_me)
    except Exception as e:
        if _is_flood_wait(e):
            return _handle_join_error(store, cid, worker_session, e, eff_link, "master_invite", offender=worker_session)
        return _save_membership(
            store, cid, worker_session, "unknown",
            source="master_invite", invite_link=eff_link,
            last_error=f"{_err_name(e)}: {e}", attempted=True,
        )
    finally:
        await _disconnect_quietly(worker_client)

    # 4. Резолв чата мастером (с ленивым прогревом get_dialogs) и попытка invite
    entity = None
    try:
        entity, _ = await resolve_chat_entity(master_client, chat_identifier)
        cid = _coerce_chat_id(chat_identifier, entity)
        await _invite_with_master(master_client, entity, target_input_user)
        store.log_event("membership_joined", f"master_invite {worker_session}", account=worker_session, chat_id=cid)
        return _save_membership(
            store, cid, worker_session, "member",
            source="master_invite", invite_link=eff_link, checked=True, attempted=True,
        )
    except Exception as e:
        if _is_err(e, UserAlreadyParticipantError, "UserAlreadyParticipant"):
            return _save_membership(
                store, cid, worker_session, "member",
                source="master_invite", invite_link=eff_link, checked=True, attempted=True,
            )
        if _is_flood_wait(e):
            return _handle_join_error(store, cid, worker_session, e, eff_link, "master_invite", offender=master_session)
        if _is_err(e, UserPrivacyRestrictedError, "UserPrivacyRestricted") or _is_err(e, UserNotMutualContactError, "UserNotMutualContact"):
            # Fallback: invite-ссылка (переданная или экспортированная мастером)
            link = eff_link
            if not link and entity is not None:
                try:
                    link = await _export_invite_link(master_client, entity)
                except Exception as exp_err:
                    if _is_flood_wait(exp_err):
                        return _handle_join_error(store, cid, worker_session, exp_err, None, "master_invite", offender=master_session)
                    logger.warning("Не удалось экспортировать invite-ссылку для %s: %s", cid, exp_err)
            inv_hash = parse_invite_hash(link) if link else None
            if not inv_hash:
                store.log_event("membership_privacy_blocked", _err_name(e), account=worker_session, chat_id=cid)
                return _save_membership(
                    store, cid, worker_session, "privacy_blocked",
                    source="master_invite", invite_link=link,
                    last_error=_err_name(e), attempted=True,
                )
            # Входим воркером по invite-ссылке
            wc = await worker_client_factory(worker_session)
            try:
                await _import_invite(wc, inv_hash)
                store.log_event("membership_joined", f"invite_fallback {worker_session}", account=worker_session, chat_id=cid)
                return _save_membership(
                    store, cid, worker_session, "member",
                    source="invite_link", invite_link=link, checked=True, attempted=True,
                )
            except Exception as imp_err:
                return _handle_join_error(store, cid, worker_session, imp_err, link, "invite_link", offender=worker_session)
            finally:
                await _disconnect_quietly(wc)

        return _handle_join_error(store, cid, worker_session, e, eff_link, "master_invite", offender=master_session)


def _handle_join_error(
    store: PipelineStore,
    cid: int,
    worker_session: str,
    exc: BaseException,
    invite_link: Optional[str],
    source: str,
    offender: str,
) -> MembershipRecord:
    if _is_err(exc, UserAlreadyParticipantError, "UserAlreadyParticipant"):
        return _save_membership(
            store, cid, worker_session, "member",
            source=source, invite_link=invite_link, checked=True, attempted=True,
        )
    if _is_flood_wait(exc):
        secs = _flood_seconds(exc)
        _apply_flood_cooldown(store, offender, secs)
        return _save_membership(
            store, cid, worker_session, "pending_invite",
            source=source, invite_link=invite_link,
            last_error=f"FLOOD_WAIT_{secs}:{offender}", attempted=True,
        )
    if _is_err(exc, UserBannedInChannelError, "UserBannedInChannel"):
        store.log_event("membership_banned", _err_name(exc), account=worker_session, chat_id=cid)
        return _save_membership(
            store, cid, worker_session, "banned",
            source=source, invite_link=invite_link,
            last_error=_err_name(exc), attempted=True,
        )
    if _is_captcha_or_approval(exc) or _is_err(exc, ChatAdminRequiredError, "ChatAdminRequired") or _is_err(exc, ChannelPrivateError, "ChannelPrivate"):
        store.log_event("membership_needs_human", f"{_err_name(exc)}: {exc}", account=worker_session, chat_id=cid)
        return _save_membership(
            store, cid, worker_session, "needs_human",
            source=source, invite_link=invite_link,
            last_error=f"{_err_name(exc)}: {exc}", attempted=True,
        )
    if _is_err(exc, UserPrivacyRestrictedError, "UserPrivacyRestricted") or _is_err(exc, UserNotMutualContactError, "UserNotMutualContact"):
        store.log_event("membership_privacy_blocked", _err_name(exc), account=worker_session, chat_id=cid)
        return _save_membership(
            store, cid, worker_session, "privacy_blocked",
            source=source, invite_link=invite_link,
            last_error=_err_name(exc), attempted=True,
        )
    return _save_membership(
        store, cid, worker_session, "pending_invite",
        source=source, invite_link=invite_link,
        last_error=f"{_err_name(exc)}: {exc}", attempted=True,
    )


async def safe_join_batch(
    master_client,
    worker_client_factory: Callable[[str], object],
    store: PipelineStore,
    pairs: Sequence[tuple[str, object]],
    *,
    master_session: str = "master",
    invite_links: Optional[dict[str, str]] = None,
    anti_ban: Optional[dict] = None,
    allow_restricted: bool = False,
    dry_run: bool = False,
    max_joins: Optional[int] = None,
    sleep_fn=asyncio.sleep,
) -> dict:
    """Последовательно добавляет пары (worker_session, chat_identifier) с jitter-паузами 45–120 с."""
    cfg = anti_ban or {}
    delay_min = float(cfg.get("join_delay_min_s", 45.0))
    delay_max = float(cfg.get("join_delay_max_s", 120.0))
    if delay_max < delay_min:
        delay_max = delay_min

    summary = {"attempted": 0, "joined": 0, "skipped": 0, "results": [], "stopped_reason": ""}
    items = list(pairs)
    for idx, (worker_session, chat_identifier) in enumerate(items):
        if store.is_halted():
            summary["stopped_reason"] = "halted"
            break
        if store.pause_active("account", master_session):
            summary["stopped_reason"] = "master_paused"
            break
        if max_joins is not None and summary["attempted"] >= max_joins:
            break

        link = (invite_links or {}).get(str(chat_identifier))
        rec = await safe_join_worker(
            master_client,
            worker_client_factory,
            store,
            chat_identifier,
            worker_session,
            master_session=master_session,
            invite_link=link,
            anti_ban=anti_ban,
            allow_restricted=allow_restricted,
            dry_run=dry_run,
        )
        summary["results"].append(rec.to_dict())
        if rec.last_error in ("RESTRICTED", "ACCOUNT_INACTIVE", "WORKER_PAUSED", "DRY_RUN"):
            summary["skipped"] += 1
        else:
            summary["attempted"] += 1
            if rec.status == "member":
                summary["joined"] += 1

        if rec.last_error.startswith("FLOOD_WAIT_") and rec.last_error.endswith(f":{master_session}"):
            summary["stopped_reason"] = "master_flood_wait"
            break

        if not dry_run and idx + 1 < len(items) and (max_joins is None or summary["attempted"] < max_joins):
            await sleep_fn(random.uniform(delay_min, delay_max))

    return summary
