"""
Операторский CLI конвейера «Рассылка».

Примеры:
  python cli.py status
  python cli.py candidates                      # список кандидатов с источниками
  python cli.py candidate-settle cand_xxx approve|reject|review
  python cli.py registry-add acc1 --owner "Имя" [--no-consent]
  python cli.py registry
  python cli.py permit-add --chat -100123 --account acc1 --topic "собаки" --freq 1
  python cli.py permits
  python cli.py permit-revoke perm_xxx
  python cli.py campaign-create --title "Осенний курс" --text-file text.txt --chats -100123,-100456 --assign "-100123=acc1"
  python cli.py campaign-preview camp_xxx
  python cli.py campaign-approve camp_xxx
  python cli.py queue-build camp_xxx --slot 2026-12-30
  python cli.py queue
  python cli.py run                # DRY-RUN по умолчанию (без обращения к Telegram)
  python cli.py run --live         # реальная отправка — только по команде оператора
  python cli.py pause --kind account --key acc1 --seconds 600
  python cli.py unpause --kind account --key acc1
  python cli.py halt "причина"  /  python cli.py resume
  python cli.py results --limit 50
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()  # TELETHON_API_ID / TELETHON_API_HASH для live-отправки
except ImportError:
    pass

from domain import AccountRecord, Permission
from guards import check_global
from pipeline import approve_campaign, build_queue
from store import PipelineStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


def _fmt_ts(ts) -> str:
    if not ts:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _print_table(rows: list[dict], columns: list[str]) -> None:
    if not rows:
        print("(пусто)")
        return
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in columns}
    line = "  ".join(c.ljust(widths[c]) for c in columns)
    print(line)
    print("-" * len(line))
    for r in rows:
        print("  ".join(str(r.get(c, "")).ljust(widths[c]) for c in columns))


# ----------------------------------------------------------------------
# Команды
# ----------------------------------------------------------------------
def cmd_status(store: PipelineStore, args) -> int:
    guard = check_global(store)
    halt_info = "нет"
    if store.is_halted():
        try:
            halt_info = "ДА — " + store.halt_file.read_text(encoding="utf-8").strip()
        except OSError:
            halt_info = "ДА"
    print(f"HALT: {halt_info}")
    print(f"Кандидатов: {len(store.list_candidates())}")
    print(f"Кампаний: {len(store.list_campaigns())}")
    for status in ("queued", "sending", "sent", "failed", "unknown", "paused", "blocked", "needs_approval"):
        print(f"Заданий [{status}]: {len(store.list_tasks(status=status))}")
    print(f"Глобальная проверка: {'ок' if guard.ok else 'заблокировано: ' + guard.reason}")
    return 0


def cmd_candidates(store: PipelineStore, args) -> int:
    rows = []
    for c in store.list_candidates(status=args.status):
        rows.append({
            "id": c.id, "chat_id": c.chat_id, "title": c.title[:30], "status": c.status,
            "source": c.source[:25], "проверено": _fmt_ts(c.checked_at),
            "основание": c.relevance_basis[:40], "правила": c.publication_rules[:30],
        })
    _print_table(rows, ["id", "chat_id", "title", "status", "source", "проверено", "основание", "правила"])
    return 0


def cmd_candidate_settle(store: PipelineStore, args) -> int:
    cand = store.set_candidate_status(args.candidate_id, args.decision, note=args.note or "")
    if cand is None:
        print(f"Кандидат {args.candidate_id} не найден")
        return 1
    print(f"Кандидат {cand.id} -> {cand.status}")
    return 0


def cmd_registry_add(store: PipelineStore, args) -> int:
    existing = store.get_account(args.session)
    consent = not args.no_consent
    rec = AccountRecord(
        session_name=args.session,
        owner_name=(args.owner if args.owner else (existing.owner_name if existing else "")),
        owner_consent=consent,
        consent_at=(time.time() if consent else None),
        is_active=(existing.is_active if existing is not None else True),
        spambot_status=(existing.spambot_status if existing is not None else "unchecked"),
        spambot_checked_at=(existing.spambot_checked_at if existing is not None else None),
        spambot_note=(existing.spambot_note if existing is not None else ""),
        note=(existing.note if existing is not None else ""),
    )
    store.upsert_account(rec)
    print(f"Аккаунт {rec.session_name} сохранён (согласие владельца: {rec.owner_consent}, активен: {rec.is_active})")
    return 0


def cmd_registry(store: PipelineStore, args) -> int:
    rows = [{
        "session": a.session_name, "владелец": a.owner_name,
        "согласие": a.owner_consent, "активен": a.is_active,
    } for a in store.list_accounts()]
    _print_table(rows, ["session", "владелец", "согласие", "активен"])
    return 0


def cmd_permit_add(store: PipelineStore, args) -> int:
    perm = Permission(
        chat_id=args.chat,
        account_session=args.account,
        topic=args.topic or "",
        frequency_per_day=args.freq,
        admin_confirmation=args.confirm or "",
        valid_until=args.valid_until,
    )
    store.upsert_permission(perm)
    print(f"Разрешение {perm.id}: чат {perm.chat_id} <- аккаунт {perm.account_session} "
          f"(частота {perm.frequency_per_day}/сут, до {_fmt_ts(perm.valid_until)})")
    return 0


def cmd_permits(store: PipelineStore, args) -> int:
    rows = [{
        "id": p.id, "chat": p.chat_id, "account": p.account_session, "тема": p.topic[:20],
        "частота": p.frequency_per_day, "статус": p.status + (" (истекло)" if p.is_expired() else ""),
        "срок": _fmt_ts(p.valid_until),
    } for p in store.list_permissions()]
    _print_table(rows, ["id", "chat", "account", "тема", "частота", "статус", "срок"])
    return 0


def cmd_campaign_create(store: PipelineStore, args) -> int:
    from domain import Campaign
    if args.text_file:
        text = Path(args.text_file).read_text(encoding="utf-8")
    else:
        text = args.text or ""
    chat_ids = [int(x) for x in args.chats.split(",") if x.strip()]
    assignments = {}
    for pair in args.assign or []:
        chat, acc = pair.split("=", 1)
        assignments[chat.strip()] = acc.strip()
    media = args.media
    if media:
        media = media.strip()
        content_dir = Path("content").resolve()
        if not media or Path(media).name != media or "/" in media or "\\" in media:
            print(f"Ошибка: недопустимое имя медиафайла: {args.media!r}")
            return 1
        media_path = (content_dir / media).resolve()
        if media_path.parent != content_dir or not media_path.exists():
            print(f"Ошибка: файл media не найден в content/{media}")
            return 1
    camp = Campaign(title=args.title, text=text, chat_ids=chat_ids, assignments=assignments,
                    media_filename=media)
    store.save_campaign(camp)
    print(f"Кампания {camp.id} создана (статус: {camp.status}, медиа: {media or 'нет'})")
    return 0


def cmd_campaign_preview(store: PipelineStore, args) -> int:
    camp = store.get_campaign(args.campaign_id)
    if camp is None:
        print("Не найдена")
        return 1
    print(f"=== Предпросмотр кампании {camp.id} ===")
    print(f"Заголовок: {camp.title}")
    print(f"Статус: {camp.status}")
    print(f"Чаты: {camp.chat_ids}")
    print(f"Отправители: {camp.assignments}")
    print(f"Медиа: {camp.media_filename or 'нет'}")
    print("--- Текст ---")
    print(camp.text)
    print("----------------")
    return 0


def cmd_campaign_approve(store: PipelineStore, args) -> int:
    camp = approve_campaign(store, args.campaign_id)
    if camp is None:
        print("Не найдена")
        return 1
    print(f"Кампания {camp.id} утверждена, отпечаток {camp.approved_fingerprint[:12]}…")
    return 0


def cmd_queue_build(store: PipelineStore, args) -> int:
    try:
        tasks = build_queue(store, args.campaign_id, args.slot)
    except ValueError as e:
        print(f"Ошибка: {e}")
        return 1
    print(f"Поставлено заданий: {len(tasks)}")
    for t in tasks:
        print(f"  {t.id}: чат {t.chat_id} <- {t.account_session} (ключ {t.publish_key[:10]}…)")
    return 0


def cmd_queue(store: PipelineStore, args) -> int:
    rows = [{
        "id": t.id, "chat": t.chat_id, "account": t.account_session, "статус": t.status,
        "ключ": t.publish_key[:10], "попыток": t.attempts, "причина": (t.block_reason or t.last_error)[:40],
    } for t in store.list_tasks(status=args.status)]
    _print_table(rows, ["id", "chat", "account", "статус", "ключ", "попыток", "причина"])
    return 0


def cmd_run(store: PipelineStore, args) -> int:
    from sender import run_queue

    if not args.live:
        print("Режим DRY-RUN: Telegram не вызывается (реальная отправка только с --live и только по команде оператора).")

    async def client_provider(session_name: str):
        # Реальный клиент создаётся только в live-режиме
        if not args.live:
            return None
        from account_manager import account_pool
        if not account_pool.accounts:
            account_pool.discover_sessions()
        acc = next((a for a in account_pool.accounts if a.session_name == session_name), None)
        if acc is None:
            # Пул мог загрузиться из старого состояния — перечитываем sessions/
            account_pool.discover_sessions()
            acc = next((a for a in account_pool.accounts if a.session_name == session_name), None)
        if acc is None:
            return None
        await acc.connect()
        return acc.client

    async def _run():
        from config_loader import load_config
        config = load_config(strict=args.live)
        if args.live and (not isinstance(config, dict) or not config or not config.get("anti_ban")):
            raise RuntimeError(
                "config.json отсутствует, пуст или не содержит anti_ban — live-отправка заблокирована (fail-closed)."
            )
        anti_ban = config.get("anti_ban", {}) if isinstance(config, dict) else {}
        stealth_mode = bool(config.get("stealth_mode", False)) if isinstance(config, dict) else False
        pause = float(config.get("pause_between_messages", 60)) if args.live else 0.0
        jitter = float(anti_ban.get("random_jitter_seconds", 45)) if (args.live and stealth_mode) else 0.0
        # CLI-прогон конечен: вычерпываем очередь и завершаемся
        # (бесконечный режим — это main.py / веб-панель)
        max_tasks = args.max_tasks if args.max_tasks is not None else 1_000_000
        try:
            return await run_queue(
                store,
                client_provider,
                live=args.live,
                max_tasks=max_tasks,
                inter_task_delay=pause,
                jitter_seconds=jitter,
                anti_ban=anti_ban,
            )
        finally:
            if args.live:
                try:
                    from orchestrator import orchestrator
                    await orchestrator.disconnect_all()
                except Exception:
                    logging.exception("Не удалось отключить клиенты после завершения cli run")

    try:
        processed = asyncio.run(_run())
    except Exception as e:
        print(f"Ошибка запуска: {e}")
        return 1
    print(f"Обработано заданий: {processed}")
    return 0


def cmd_pause(store: PipelineStore, args) -> int:
    until = store.set_pause(args.kind, args.key, args.seconds)
    print(f"Пауза {args.kind}:{args.key} до {_fmt_ts(until)}")
    return 0


def cmd_unpause(store: PipelineStore, args) -> int:
    store.clear_pause(args.kind, args.key)
    print("Пауза снята")
    return 0


def cmd_halt(store: PipelineStore, args) -> int:
    store.set_halt(args.reason or "аварийная остановка")
    print("АВАРИЙНАЯ ОСТАНОВКА включена — новые запросы к Telegram заблокированы")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Операторский CLI конвейера «Рассылка»")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status").set_defaults(fn=cmd_status)

    c = sub.add_parser("candidates"); c.add_argument("--status", default=None); c.set_defaults(fn=cmd_candidates)

    c = sub.add_parser("candidate-settle")
    c.add_argument("candidate_id")
    c.add_argument("decision", choices=["candidate", "needs_review", "approved", "rejected"])
    c.add_argument("--note", default=""); c.set_defaults(fn=cmd_candidate_settle)

    c = sub.add_parser("registry-add")
    c.add_argument("session"); c.add_argument("--owner", default=""); c.add_argument("--no-consent", action="store_true")
    c.set_defaults(fn=cmd_registry_add)
    sub.add_parser("registry").set_defaults(fn=cmd_registry)

    c = sub.add_parser("permit-add")
    c.add_argument("--chat", type=int, required=True); c.add_argument("--account", required=True)
    c.add_argument("--topic", default=""); c.add_argument("--freq", type=int, default=1)
    c.add_argument("--confirm", default=""); c.add_argument("--valid-until", type=float, default=None)
    c.set_defaults(fn=cmd_permit_add)
    sub.add_parser("permits").set_defaults(fn=cmd_permits)

    c = sub.add_parser("permit-revoke"); c.add_argument("permission_id"); c.set_defaults(fn=cmd_permit_revoke)

    c = sub.add_parser("campaign-create")
    c.add_argument("--title", required=True); c.add_argument("--text", default=""); c.add_argument("--text-file", default=None)
    c.add_argument("--chats", required=True); c.add_argument("--assign", action="append", default=[])
    c.add_argument("--media", default=None, help="имя файла изображения в content/")
    c.set_defaults(fn=cmd_campaign_create)

    c = sub.add_parser("campaign-preview"); c.add_argument("campaign_id"); c.set_defaults(fn=cmd_campaign_preview)
    c = sub.add_parser("campaign-approve"); c.add_argument("campaign_id"); c.set_defaults(fn=cmd_campaign_approve)

    c = sub.add_parser("queue-build")
    c.add_argument("campaign_id"); c.add_argument("--slot", default=time.strftime("%Y-%m-%d"))
    c.set_defaults(fn=cmd_queue_build)

    c = sub.add_parser("queue"); c.add_argument("--status", default=None); c.set_defaults(fn=cmd_queue)

    c = sub.add_parser("run"); c.add_argument("--live", action="store_true")
    c.add_argument("--max-tasks", type=int, default=None); c.set_defaults(fn=cmd_run)

    for name, fn in (("pause", cmd_pause), ("unpause", cmd_unpause)):
        c = sub.add_parser(name)
        c.add_argument("--kind", required=True, choices=["account", "chat", "campaign"])
        c.add_argument("--key", required=True)
        if name == "pause":
            c.add_argument("--seconds", type=float, required=True)
        c.set_defaults(fn=fn)

    c = sub.add_parser("halt"); c.add_argument("reason", nargs="?", default=""); c.set_defaults(fn=cmd_halt)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)

    c = sub.add_parser("results"); c.add_argument("--limit", type=int, default=50); c.set_defaults(fn=cmd_results)
    return p


def cmd_permit_revoke(store: PipelineStore, args) -> int:
    ok = store.revoke_permission(args.permission_id)
    print("Отозвано" if ok else "Не найдено")
    return 0 if ok else 1


def cmd_resume(store: PipelineStore, args) -> int:
    store.clear_halt()
    print("Аварийная остановка снята")
    return 0


def cmd_results(store: PipelineStore, args) -> int:
    rows = []
    for e in store.list_events(limit=args.limit):
        rows.append({
            "время": _fmt_ts(e.get("ts")), "событие": e.get("event", ""),
            "причина": (e.get("reason") or "")[:60],
            "chat": e.get("chat_id", ""), "account": e.get("account", ""),
        })
    _print_table(rows, ["время", "событие", "причина", "chat", "account"])
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    store = PipelineStore()
    return args.fn(store, args)


if __name__ == "__main__":
    sys.exit(main())