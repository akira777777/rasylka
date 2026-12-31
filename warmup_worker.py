"""
Воркер прогрева и автоответов для защиты аккаунтов Telegram.

Функции:
1. Чтение непрочитанных диалогов и редкие реакции в группах/каналах.
2. Автоответы на входящие личные сообщения с имитацией набора текста (typing).
3. Перекрёстная переписка между своими аккаунтами (cross-warmup).
4. Периодическая проверка @SpamBot.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Callable, List, Optional, Sequence, Tuple

from account_manager import check_spambot
from guards import _is_night_hour

logger = logging.getLogger("warmup_worker")

DEFAULT_REACTIONS = ("👍", "🔥", "❤️", "👏")

CROSS_CHAT_PHRASES = (
    "Привет! Как дела?",
    "Да всё отлично, работаю потихоньку. У тебя как?",
    "Тоже нормально, сегодня много задач.",
    "Видел новости сегодня? Интересно получилось.",
    "Да, читал мельком, вечером подробнее посмотрю.",
    "Окей, на связи тогда!",
    "Кстати, ты не знаешь, в Белграде сейчас есть хорошие площадки для занятий с собакой?",
    "Да, видел программу тренировок в Белграде и Нови-Саде, там и базовое послушание, и фаст-трек есть.",
    "О, звучит круто, особенно игровой формат!",
    "Согласен, для собаки это намного интереснее обычной рутины.",
)


def load_campaign_message(path: str = "content/message.txt") -> str:
    """Читает текст рекламного сообщения из файла."""
    from pathlib import Path
    p = Path(path)
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""

AUTO_REPLY_FALLBACKS = (
    "Привет! Сейчас немного занят, отвечу чуть позже.",
    "Здравствуйте! Получил ваше сообщение, скоро вернусь с ответом.",
    "Добрый день! Спасибо за сообщение, посмотрю и отпишусь.",
)


async def _simulate_typing(client, peer, seconds: float) -> None:
    """Имитирует набор текста перед отправкой сообщения."""
    action_fn = getattr(client, "action", None)
    if callable(action_fn):
        try:
            async with action_fn(peer, "typing"):
                await asyncio.sleep(seconds)
            return
        except Exception:
            pass
    await asyncio.sleep(seconds)


async def process_incoming_dms(
    client,
    store,
    session_name: str,
    reply_fn: Optional[Callable[[str], str]] = None,
    max_replies: int = 3,
    typing_delay: Tuple[float, float] = (1.5, 4.0),
) -> int:
    """Читает непрочитанные личные сообщения и отвечает на них."""
    if store.is_halted():
        return 0
    replied = 0
    try:
        dialogs = await client.get_dialogs(limit=15)
    except Exception as e:
        logger.warning("Не удалось получить диалоги для %s: %s", session_name, e)
        return 0

    for dlg in dialogs:
        if replied >= max_replies or store.is_halted():
            break
        unread = int(getattr(dlg, "unread_count", 0) or 0)
        is_user = bool(getattr(dlg, "is_user", False))
        entity = getattr(dlg, "entity", None)
        if not is_user or unread <= 0 or getattr(entity, "bot", False):
            continue

        try:
            ack_fn = getattr(client, "send_read_acknowledge", None)
            if callable(ack_fn):
                await ack_fn(entity)
            msg_text = getattr(getattr(dlg, "message", None), "message", "") or ""
            answer = reply_fn(msg_text) if callable(reply_fn) else random.choice(AUTO_REPLY_FALLBACKS)
            delay = random.uniform(*typing_delay)
            await _simulate_typing(client, entity, delay)
            await client.send_message(entity, answer)
            replied += 1
            store.log_event("warmup_dm_reply", f"auto-reply sent ({len(answer)} chars)", account=session_name)
        except Exception as e:
            logger.warning("Ошибка автоответа для %s: %s", session_name, e)
    return replied


async def react_to_recent_posts(client, store, session_name: str, max_reactions: int = 2) -> int:
    """Читает каналы/группы из подписок и ставит редкие реакции."""
    if store.is_halted():
        return 0
    sent = 0
    try:
        dialogs = await client.get_dialogs(limit=20)
    except Exception:
        return 0

    candidates = [d for d in dialogs if getattr(d, "is_channel", False) or getattr(d, "is_group", False)]
    random.shuffle(candidates)
    for dlg in candidates:
        if sent >= max_reactions or store.is_halted():
            break
        entity = getattr(dlg, "entity", None)
        msg = getattr(dlg, "message", None)
        if entity is None or msg is None:
            continue
        try:
            ack_fn = getattr(client, "send_read_acknowledge", None)
            if callable(ack_fn):
                await ack_fn(entity)
            react_fn = getattr(client, "send_reaction", None)
            if callable(react_fn):
                await react_fn(entity, msg.id, random.choice(DEFAULT_REACTIONS))
                sent += 1
                store.log_event("warmup_reaction", "reaction sent", account=session_name)
        except Exception:
            continue
    return sent


async def cross_account_chat(
    accounts: Sequence[Tuple[str, object]],
    store,
    phrases: Sequence[str] = CROSS_CHAT_PHRASES,
    typing_delay: Tuple[float, float] = (1.0, 2.5),
) -> int:
    """Проводит короткую переписку между парой аккаунтов из пула."""
    if store.is_halted() or len(accounts) < 2:
        return 0
    (name_a, client_a), (name_b, client_b) = random.sample(list(accounts), 2)
    try:
        me_b = await client_b.get_me()
        me_a = await client_a.get_me()
        target_b = getattr(me_b, "username", None) or getattr(me_b, "id", None)
        target_a = getattr(me_a, "username", None) or getattr(me_a, "id", None)
        if not target_b or not target_a:
            return 0

        msg1 = random.choice(phrases)
        await _simulate_typing(client_a, target_b, random.uniform(*typing_delay))
        await client_a.send_message(target_b, msg1)

        await asyncio.sleep(random.uniform(1.0, 3.0))
        msg2 = random.choice(phrases)
        await _simulate_typing(client_b, target_a, random.uniform(*typing_delay))
        await client_b.send_message(target_a, msg2)

        store.log_event("warmup_cross_chat", f"{name_a} <-> {name_b}", account=name_a)
        return 2
    except Exception as e:
        logger.warning("Ошибка перекрёстного прогрева %s <-> %s: %s", name_a, name_b, e)
        return 0


async def run_warmup_cycle(
    accounts: Sequence[Tuple[str, object]],
    store,
    anti_ban: Optional[dict] = None,
    check_spambot_flag: bool = False,
) -> dict:
    """Один цикл прогрева: автоответы, реакции, перекрёстный чат и @SpamBot."""
    if store.is_halted():
        return {"skipped": "halted"}
    if anti_ban and _is_night_hour(anti_ban):
        return {"skipped": "night_hours"}

    stats = {"dm_replies": 0, "reactions": 0, "cross_messages": 0, "spambot_checked": 0}
    for name, client in accounts:
        if store.is_halted():
            break
        stats["dm_replies"] += await process_incoming_dms(client, store, name)
        stats["reactions"] += await react_to_recent_posts(client, store, name)
        if check_spambot_flag:
            await check_spambot(client, store, name)
            stats["spambot_checked"] += 1

    stats["cross_messages"] += await cross_account_chat(accounts, store)
    return stats
