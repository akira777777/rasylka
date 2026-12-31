"""
Идемпотентный отправитель заданий очереди.

Ключевые правила:
• random_id вычисляется из стабильного publish_key и сохраняется в задании
  ДО вызова MTProto — при восстановлении после сбоя используется тот же ключ.
• Подтверждённая отправка → status=sent + message_id.
• FLOOD_WAIT → пауза аккаунта на время, указанное Telegram; задание возвращается
  в очередь с тем же отправителем (переназначение запрещено).
• SLOWMODE_WAIT → пауза чата на указанное время; задание в очередь после паузы.
• Блокировка / отзыв сессии / потеря прав → status=blocked с причиной оператору.
• Таймаут или падение без подтверждения → status=unknown; авто-повтор запрещён.
• dry-run (live=False) не вызывает Telegram и помечает задание как dry_run.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import random
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

from domain import Task, make_random_id
from guards import apply_guard_result, pre_send_check
from store import PipelineStore

logger = logging.getLogger("sender")

# Ошибки, означающие отзыв/потерю сессии, спам-ограничение или блокировку аккаунта
_SESSION_BLOCK_ERRORS: tuple = ()
_SPAM_RESTRICT_ERRORS: tuple = ()
_PERMISSION_BLOCK_ERRORS: tuple = ()
_AMBIGUOUS_RPC_ERRORS: tuple = ()
_FLOOD_ERRORS: tuple = ()
try:  # telethon может быть отсутствует в тестовом окружении — не падаем
    from telethon.errors import (
        ChatWriteForbiddenError, ChannelPrivateError, ChatAdminRequiredError,
        UserBannedInChannelError, UserNotParticipantError, ChatRestrictedError,
        PeerIdInvalidError, ChannelInvalidError,
        ChatSendPlainForbiddenError, ChatSendMediaForbiddenError,
        PeerFloodError, PhoneNumberBannedError, UserRestrictedError,
        FloodPremiumWaitError, FloodTestPhoneWaitError,
        TimedOutError, ServerError,
        UserDeactivatedBanError,
        UnauthorizedError as _TelethonUnauthorized,
        FloodWaitError as _TelethonFloodWait,
    )
    # UnauthorizedError — базовый класс AuthKeyUnregisteredError, AuthKeyDropped и т.п.
    _SESSION_BLOCK_ERRORS = (
        _TelethonUnauthorized, UserDeactivatedBanError, PhoneNumberBannedError,
    )
    _SPAM_RESTRICT_ERRORS = (
        PeerFloodError, UserRestrictedError,
    )
    _PERMISSION_BLOCK_ERRORS = (
        ChatWriteForbiddenError, ChannelPrivateError, ChatAdminRequiredError,
        UserBannedInChannelError, UserNotParticipantError, ChatRestrictedError,
        PeerIdInvalidError, ChannelInvalidError,
        ChatSendPlainForbiddenError, ChatSendMediaForbiddenError,
    )
    _AMBIGUOUS_RPC_ERRORS = (TimedOutError, ServerError)
    _FLOOD_ERRORS = (_TelethonFloodWait, FloodPremiumWaitError, FloodTestPhoneWaitError)
    FloodWaitError = _TelethonFloodWait
except ImportError:  # pragma: no cover
    class FloodWaitError(Exception):
        """Тип-заглушка, если telethon не установлен."""

        def __init__(self, seconds: int = 0):
            super().__init__(f"FLOOD_WAIT_{seconds}")
            self.seconds = seconds
    _FLOOD_ERRORS = (FloodWaitError,)


def _is_slowmode_error(exc: BaseException) -> bool:
    """SLOWMODE_WAIT приходит как RPC-ошибка с этим маркером в сообщении."""
    name = type(exc).__name__
    if "SlowMode" in name:
        return True
    return "SLOWMODE_WAIT" in str(exc).upper()


def _slowmode_seconds(exc: BaseException) -> int:
    import re
    m = re.search(r"SLOWMODE_WAIT_(\d+)", str(exc), re.IGNORECASE)
    if m:
        return int(m.group(1))
    return int(getattr(exc, "seconds", 0) or 0) or 30

async def execute_task(store: PipelineStore, task: Task, client, live: bool = True,
                       anti_ban: Optional[dict] = None) -> SendResult:
    """Выполняет одно задание: проверки → (dry-run | вызов Telegram) → статус.

    client — объект с async-методом send_message(chat_id, text, random_id=...)
    (Telethon или имитация в тестах).
    """
    # Повторные проверки непосредственно перед вызовом Telegram
    guard = pre_send_check(store, task, anti_ban=anti_ban)
    if not guard.ok:
        apply_guard_result(store, task, guard)
        return SendResult(guard.new_status or "blocked", guard.reason)

    # random_id фиксируется ДО отправки и переживает перезапуск
    if not task.random_id:
        task.random_id = make_random_id(task.publish_key)
        task.status = "sending"
        store.update_task(task)

    if not live:
        # Dry-run: не трогаем Telegram, результат помечаем как симулированный
        task.status = "sent"
        task.dry_run = True
        task.sent_at = time.time()
        task.worker_id = None
        store.update_task(task)
        store.log_event("task_sent_dry", "", task_id=task.id, chat_id=task.chat_id,
                        account=task.account_session, publish_key=task.publish_key)
        logger.info("[dry-run] Задание %s для чата %s через %s — имитация отправки",
                    task.id, task.chat_id, task.account_session)
        return SendResult("sent", "dry-run")

    try:
        message_id = await _mtproto_send(client, task)
    except (asyncio.CancelledError, KeyboardInterrupt, SystemExit) as e:
        # Прерывание во время live-отправки: результат нельзя подтвердить — помечаем unknown
        # и обязательно пробрасываем исключение дальше, чтобы процесс корректно завершился.
        task.status = "unknown"
        task.block_reason = f"отправка прервана: {type(e).__name__}"
        task.worker_id = None
        try:
            store.update_task(task)
            store.log_event("task_unknown", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id,
                            publish_key=task.publish_key)
        except Exception:
            logger.exception("Не удалось сохранить статус unknown при прерывании задания %s", task.id)
        raise
    except (FloodWaitError,) + _FLOOD_ERRORS as e:
        seconds = int(getattr(e, "seconds", 0) or 0) or 60
        cooldown = int(seconds * 1.5) + 10
        store.set_pause("account", task.account_session, cooldown)
        acc = store.get_account(task.account_session)
        if acc is not None:
            acc.flood_cooldown_until = time.time() + 86400
            store.upsert_account(acc)
        task.status = "queued"
        task.run_after = time.time() + cooldown
        task.worker_id = None
        task.last_error = f"FLOOD_WAIT_{seconds}"
        store.update_task(task)
        store.log_event("flood_wait", f"FLOOD_WAIT_{seconds} (cooldown {cooldown}s)", task_id=task.id,
                        account=task.account_session, chat_id=task.chat_id)
        logger.warning("FLOOD_WAIT %d сек для аккаунта %s — пауза %d сек и снижение лимита на 24ч",
                       seconds, task.account_session, cooldown)
        return SendResult("queued", f"FLOOD_WAIT_{seconds}")

    except Exception as e:  # noqa: BLE001 — разбираем типы ниже
        if _is_slowmode_error(e):
            seconds = _slowmode_seconds(e)
            store.set_pause("chat", str(task.chat_id), seconds)
            task.status = "queued"
            task.run_after = time.time() + seconds + 5
            task.worker_id = None
            task.last_error = f"SLOWMODE_WAIT_{seconds}"
            store.update_task(task)
            store.log_event("slowmode_wait", f"SLOWMODE_WAIT_{seconds}", task_id=task.id,
                            chat_id=task.chat_id, account=task.account_session)
            logger.warning("SLOWMODE_WAIT %d сек для чата %s — отправка остановлена на срок",
                           seconds, task.chat_id)
            return SendResult("queued", f"SLOWMODE_WAIT_{seconds}")

        if _SESSION_BLOCK_ERRORS and isinstance(e, _SESSION_BLOCK_ERRORS):
            # Блокировка/отзыв сессии: гасим аккаунт в реестре и блокируем задание
            acc = store.get_account(task.account_session)
            if acc is not None:
                acc.is_active = False
                store.upsert_account(acc)
            task.status = "blocked"
            task.block_reason = f"проблема сессии/блокировка аккаунта: {type(e).__name__}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("session_blocked", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        if _SPAM_RESTRICT_ERRORS and isinstance(e, _SPAM_RESTRICT_ERRORS):
            # Спам-ограничение Telegram: помечаем restricted и ставим паузу 24ч
            acc = store.get_account(task.account_session)
            if acc is not None:
                acc.spambot_status = "restricted"
                acc.spambot_note = f"auto-blocked on {type(e).__name__}"
                store.upsert_account(acc)
            store.set_pause("account", task.account_session, 86400)
            task.status = "blocked"
            task.block_reason = f"спам-ограничение аккаунта: {type(e).__name__}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("account_restricted", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        err_name = type(e).__name__
        err_text = str(e)

        if "ALLOW_PAYMENT_REQUIRED" in err_text or "AllowPaymentRequired" in err_name:
            task.status = "blocked"
            task.block_reason = f"чат требует оплату звёздами (ALLOW_PAYMENT_REQUIRED): {err_name}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("payment_required", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        if "ChatSendPhotosForbidden" in err_name or "CHAT_SEND_PHOTOS_FORBIDDEN" in err_text:
            task.status = "blocked"
            task.block_reason = (
                f"в чате запрещены фото ({err_name}) — включите text_only=True в разрешении"
            )
            task.worker_id = None
            store.update_task(task)
            store.log_event("media_forbidden", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        if _PERMISSION_BLOCK_ERRORS and isinstance(e, _PERMISSION_BLOCK_ERRORS):
            task.status = "blocked"
            task.block_reason = f"потеря прав в чате: {type(e).__name__}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("permission_blocked", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        if isinstance(e, FileNotFoundError):
            # Медиа отсутствует локально — вызов SendMediaRequest не выполнялся
            task.status = "blocked"
            task.block_reason = f"утверждённый медиафайл не найден: {e}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("media_missing", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id)
            return SendResult("blocked", task.block_reason)

        if isinstance(e, (asyncio.TimeoutError, ConnectionError, OSError, asyncio.IncompleteReadError) + _AMBIGUOUS_RPC_ERRORS):
            # Результат нельзя подтвердить — unknown, авто-повтор запрещён
            task.status = "unknown"
            task.block_reason = f"результат неподтверждён: {type(e).__name__}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("task_unknown", task.block_reason, task_id=task.id,
                            account=task.account_session, chat_id=task.chat_id,
                            publish_key=task.publish_key)
            logger.error("Задание %s: результат неизвестен — авто-повтор остановлен", task.id)
            return SendResult("unknown", task.block_reason)

        # Прочие ошибки — failed, авто-повтора нет без решения оператора
        task.status = "failed"
        task.last_error = f"{type(e).__name__}: {e}"
        task.worker_id = None
        store.update_task(task)
        store.log_event("task_failed", task.last_error, task_id=task.id,
                        account=task.account_session, chat_id=task.chat_id)
        return SendResult("failed", task.last_error)

    # Подтверждённая отправка
    task.status = "sent"
    task.message_id = message_id
    task.sent_at = time.time()
    task.worker_id = None
    store.update_task(task)
    store.log_event("task_sent", "", task_id=task.id, chat_id=task.chat_id,
                    account=task.account_session, publish_key=task.publish_key,
                    message_id=task.message_id)
    logger.info("Задание %s отправлено в чат %s через %s (message_id=%s)",
                task.id, task.chat_id, task.account_session, task.message_id)
    return SendResult("sent", "", task.message_id)


async def run_queue(store: PipelineStore,
                    client_provider: Callable[[str], Awaitable],
                    live: bool = False,
                    worker_id: Optional[str] = None,
                    max_tasks: Optional[int] = None,
                    poll_seconds: float = 2.0,
                    inter_task_delay: float = 0.0,
                    jitter_seconds: float = 0.0,
                    anti_ban: Optional[dict] = None,
                    stop_check: Optional[Callable[[], bool]] = None) -> int:
    """Воркер очереди: забирает задания через claim_task и выполняет их.

    client_provider(account_session) -> клиент с send_message (или None,
    если аккаунт недоступен — тогда задание остаётся в очереди).
    """
    worker_id = worker_id or f"worker_{uuid.uuid4().hex[:8]}"
    processed = 0
    while True:
        if max_tasks is not None and processed >= max_tasks:
            break
        if stop_check is not None and stop_check():
            break
        if store.is_halted():
            logger.warning("Аварийная остановка — воркер %s прекращает работу", worker_id)
            break
        task = store.claim_task(worker_id)
        if task is None:
            if max_tasks is not None:
                # Ограниченный прогон: очередь пуста (или всё занято/на паузе) — стоп
                break
            await asyncio.sleep(poll_seconds)
            continue

        # Подключение клиента отделено от отправки: ошибка connect() НЕ должна
        # переводить задание в unknown, так как вызов Telegram send не выполнялся.
        client = None
        if live:
            try:
                client = await client_provider(task.account_session)
            except Exception as e:
                logger.warning("Не удалось подключить клиент %s для задания %s: %s",
                               task.account_session, task.id, e)
                task.status = "queued"
                task.run_after = time.time() + 30
                task.worker_id = None
                task.last_error = f"connect error: {type(e).__name__}: {e}"
                task.block_reason = "ошибка подключения клиента аккаунта"
                store.update_task(task)
                continue
            if client is None:
                # Аккаунт недоступен — возвращаем задание в очередь без смены отправителя
                task.status = "queued"
                task.run_after = time.time() + 30
                task.worker_id = None
                task.block_reason = "клиент аккаунта недоступен"
                store.update_task(task)
                continue

        last_result: Optional[SendResult] = None
        try:
            last_result = await execute_task(store, task, client, live=live, anti_ban=anti_ban)
            processed += 1
        except Exception as e:  # защита воркера от падения на одном задании
            logger.exception("Воркер %s упал на задании %s: %s", worker_id, task.id, e)
            task.status = "unknown"
            task.block_reason = f"сбой воркера: {type(e).__name__}"
            task.worker_id = None
            store.update_task(task)
            store.log_event("task_unknown", task.block_reason, task_id=task.id)
            processed += 1
        if max_tasks is not None and processed >= max_tasks:
            break
        should_sleep = (
            inter_task_delay > 0
            and live
            and (last_result is None or last_result.status not in ("blocked", "paused", "needs_approval"))
        )
        if should_sleep and (stop_check is None or not stop_check()):
            delay = (
                max(0.0, inter_task_delay + random.uniform(-jitter_seconds, jitter_seconds))
                if jitter_seconds > 0
                else inter_task_delay
            )
            slept = 0.0
            while slept < delay and (stop_check is None or not stop_check()) and not store.is_halted():
                chunk = min(5.0, delay - slept)
                await asyncio.sleep(chunk)
                slept += chunk
    return processed


def _is_telethon_client(client) -> bool:
    try:
        from telethon import TelegramClient
        return isinstance(client, TelegramClient)
    except ImportError:
        return False


async def _mtproto_send(client, task: Task) -> Optional[int]:
    """Вызов MTProto с явным random_id (требование идемпотентности).

    Telethon не принимает random_id в send_message, поэтому для реального
    клиента используется низкоуровневый SendMessageRequest. Имитации клиентов
    в тестах работают через обычный send_message.
    """
    if _is_telethon_client(client):
        from telethon.tl.functions.messages import SendMediaRequest, SendMessageRequest
        from telethon.tl.types import (
            DocumentAttributeFilename,
            InputMediaUploadedDocument,
            InputMediaUploadedPhoto,
        )
        media = None
        if task.media_filename:
            filename = task.media_filename.strip()
            content_dir = Path("content").resolve()
            if (
                not filename
                or Path(filename).name != filename
                or "/" in filename
                or "\\" in filename
            ):
                raise ValueError(f"Недопустимое имя медиафайла: {task.media_filename!r}")
            media_path = (content_dir / filename).resolve()
            if media_path.parent != content_dir:
                raise ValueError(f"Путь к медиафайлу выходит за пределы content/: {task.media_filename!r}")
        entity = await client.get_entity(task.chat_id)
        if task.media_filename:
            if not media_path.exists():
                raise FileNotFoundError(f"Медиафайл не найден: content/{media_path.name}")
            uploaded = await client.upload_file(str(media_path))
            ext = media_path.suffix.lower()
            # Фото — InputMediaUploadedPhoto, всё остальное (PDF, DOC, ZIP и т.д.) — документ.
            if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
                media = InputMediaUploadedPhoto(file=uploaded)
            else:
                mime_type = mimetypes.guess_type(media_path.name)[0] or "application/octet-stream"
                media = InputMediaUploadedDocument(
                    file=uploaded,
                    mime_type=mime_type,
                    attributes=[DocumentAttributeFilename(file_name=media_path.name)],
                )
        if media is not None:
            send_kwargs = dict(peer=entity, media=media, message=task.text, random_id=task.random_id)
            if task.topic_id is not None:
                send_kwargs["reply_to"] = task.topic_id
            result = await client(SendMediaRequest(**send_kwargs))
        else:
            send_kwargs = dict(
                peer=entity,
                message=task.text,
                random_id=task.random_id,
                no_webpage=bool(task.no_webpage),
            )
            if task.topic_id is not None:
                send_kwargs["reply_to"] = task.topic_id
            result = await client(SendMessageRequest(**send_kwargs))
        # UpdateShortSentMessage возвращает id напрямую без массива updates
        direct_id = getattr(result, "id", None)
        if direct_id is not None:
            return int(direct_id)
        for upd in getattr(result, "updates", []):
            msg = getattr(upd, "message", None)
            mid = getattr(msg, "id", None)
            if mid is not None:
                return int(mid)
            mid = getattr(upd, "id", None)
            if mid is not None and type(upd).__name__ == "UpdateMessageID":
                return int(mid)
        return None
    msg = await client.send_message(task.chat_id, task.text, random_id=task.random_id)
    return getattr(msg, "id", None)


class SendResult:
    def __init__(self, status: str, reason: str = "", message_id: Optional[int] = None):
        self.status = status
        self.reason = reason
        self.message_id = message_id

    def __repr__(self):
        return f"SendResult(status={self.status!r}, reason={self.reason!r})"