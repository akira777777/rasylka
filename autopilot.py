"""
Единая автономная точка входа (autopilot) для управления всеми аккаунтами.

Одним запуском:
1. Загружает .env и config.json, настраивает логирование.
2. Обнаруживает все сессии из sessions/ в AccountPool.
3. Синхронизирует реестр аккаунтов с Supabase (pull -> sync -> push).
4. Проверяет/присваивает уникальные device_profile, прокси, warmup_started_at
   и прогрессивные дневные лимиты (с учётом охлаждения после FloodWait).
5. Проверяет HALT и ночной режим (Europe/Belgrade).
6. Одновременно выполняет:
   - прогрев и защиту (чтение диалогов, автоответы на входящие ЛС с typing,
     редкие реакции, перекрёстную переписку между аккаунтами, периодическую
     проверку @SpamBot);
   - обработку очереди рассылки с проверками guards.pre_send_check и
     авто-охлаждением при FloodWait.
7. Опционально поднимает веб-панель управления (--with-web).

Примеры:
  python autopilot.py --once                  # безопасная проверка всех модулей (dry-run)
  python autopilot.py --once --live           # один реальный цикл
  python autopilot.py --live --with-web       # полный автономный режим + веб-панель
  python autopilot.py --live --check-spambot  # с принудительной проверкой @SpamBot
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from account_manager import AccountPool, account_pool, check_spambot
from config_loader import load_config, setup_logging
from guards import _is_night_hour
from membership_manager import safe_join_batch
from sender import run_queue
from store import PipelineStore
from supabase_sync import SupabaseAccountSync, _load_dotenv_if_present
from warmup_worker import load_campaign_message, run_warmup_cycle

logger = logging.getLogger("autopilot")


def _start_web_in_background() -> threading.Thread:
    """Запускает веб-панель run_web (waitress / Flask) в daemon-потоке."""
    def _serve() -> None:
        from web_manager import app, check_auth_config

        host = os.getenv("WEB_HOST", "127.0.0.1")
        port = int(os.getenv("WEB_PORT", "8081"))
        check_auth_config(host)
        try:
            from waitress import serve
            logger.info("Web Manager запущен на http://%s:%d", host, port)
            serve(app, host=host, port=port, threads=8)
        except ImportError:
            app.run(host=host, port=port, debug=False, use_reloader=False)

    t = threading.Thread(target=_serve, name="web-manager", daemon=True)
    t.start()
    return t


def _should_check_spambot(rec, now: float, spambot_every: float, force: bool) -> bool:
    if force:
        return True
    if rec is None:
        return False
    if rec.spambot_status == "unchecked" or rec.spambot_checked_at is None:
        return True
    return (now - rec.spambot_checked_at) >= spambot_every


def _is_account_eligible_for_warmup(store: PipelineStore, acc, allow_spambot_recheck: bool) -> bool:
    if not acc.is_active:
        return False
    if store.pause_active("account", acc.session_name):
        return False
    rec = store.get_account(acc.session_name)
    if rec is not None and not rec.is_active:
        return False
    if rec is not None and rec.spambot_status == "restricted" and not allow_spambot_recheck:
        return False
    return True


async def run_cycle(
    store: PipelineStore,
    pool: AccountPool,
    *,
    config: Optional[dict] = None,
    live: bool = False,
    message_path: str = "content/message.txt",
    max_tasks: int = 10,
    force_spambot: bool = False,
    spambot_every: float = 21600.0,
    join_missing: bool = False,
    max_joins_per_cycle: int = 2,
    supabase: Optional[SupabaseAccountSync] = None,
    skip_supabase: bool = False,
    client_provider: Optional[Callable[[str], object]] = None,
) -> dict:
    """Выполняет один полный автономный цикл проверки, синхронизации, прогрева и рассылки."""
    cfg = config if config is not None else load_config()
    anti_ban = cfg.get("anti_ban") or {}
    now = time.time()

    report: dict = {
        "mode": "live" if live else "dry-run",
        "halted": False,
        "night_mode": False,
        "accounts_total": 0,
        "accounts_clean": 0,
        "accounts_restricted": 0,
        "accounts_connected": 0,
        "message_chars": len(load_campaign_message(message_path)),
        "supabase_pulled": 0,
        "supabase_pushed": 0,
        "memberships_pulled": 0,
        "memberships_pushed": 0,
        "join_summary": {},
        "queue_processed": 0,
        "warmup": {},
        "spambot_checked": 0,
    }

    # 1. Supabase pull (до локальной синхронизации, не затирая заполненные поля)
    sb = supabase if supabase is not None else (None if skip_supabase else SupabaseAccountSync())
    if sb is not None and sb.is_configured:
        try:
            report["supabase_pulled"] = sb.pull_to_store(store, preserve_local_defaults=True)
        except Exception as e:
            logger.warning("Supabase pull (accounts) не удался: %s", e)
        try:
            report["memberships_pulled"] = sb.pull_memberships(store, preserve_local_defaults=True)
        except Exception as e:
            logger.warning("Supabase pull (memberships) не удался: %s", e)

    # 2. Обнаружение сессий и синхронизация профилей устройств / прокси / лимитов
    pool.discover_sessions()
    pool.sync_with_store(store)

    all_records = store.list_accounts()
    report["accounts_total"] = len(pool.accounts)
    report["accounts_clean"] = sum(1 for r in all_records if r.spambot_status == "clean")
    report["accounts_restricted"] = sum(1 for r in all_records if r.spambot_status == "restricted")

    # 3. Проверка HALT и ночного режима
    if store.is_halted():
        report["halted"] = True
        report["skipped"] = "halted"
        logger.warning("HALT активен (%s) — цикл пропущен", store.get_halt_reason())
        return report

    if _is_night_hour(anti_ban):
        report["night_mode"] = True
        report["skipped"] = "night_hours"
        logger.info("Ночной режим (avoid_night_sending) — активные действия отложены")
        if sb is not None and sb.is_configured:
            try:
                report["supabase_pushed"] = sb.push_store_accounts(store)
            except Exception as e:
                logger.warning("Supabase push не удался: %s", e)
        return report

    # 4. Подключение клиентов и одновременный запуск прогрева + очереди
    accounts_by_name = {a.session_name: a for a in pool.accounts}
    connected_map: dict[str, object] = {}

    async def _get_or_connect(session_name: str):
        if session_name in connected_map:
            return connected_map[session_name]
        if client_provider is not None:
            cli = await client_provider(session_name)
            if cli is not None:
                connected_map[session_name] = cli
            return cli
        acc = accounts_by_name.get(session_name)
        if acc is None:
            return None
        cli = await acc.connect()
        connected_map[session_name] = cli
        return cli

    spambot_targets: list[tuple[str, object]] = []
    warmup_targets: list[tuple[str, object]] = []

    if live:
        for acc in pool.accounts:
            rec = store.get_account(acc.session_name)
            need_sb = _should_check_spambot(rec, now, spambot_every, force_spambot)
            if not _is_account_eligible_for_warmup(store, acc, allow_spambot_recheck=need_sb):
                continue
            try:
                cli = await _get_or_connect(acc.session_name)
            except Exception as e:
                logger.warning("Не удалось подключить %s: %s", acc.session_name, e)
                continue
            if cli is None:
                continue
            if need_sb:
                spambot_targets.append((acc.session_name, cli))
            warmup_targets.append((acc.session_name, cli))

    report["accounts_connected"] = len(connected_map)

    if live and spambot_targets:
        for name, cli in spambot_targets:
            if store.is_halted():
                break
            await check_spambot(cli, store, name)
            report["spambot_checked"] += 1
        refreshed = store.list_accounts()
        report["accounts_clean"] = sum(1 for r in refreshed if r.spambot_status == "clean")
        report["accounts_restricted"] = sum(1 for r in refreshed if r.spambot_status == "restricted")

    if live and warmup_targets:
        warmup_targets = [
            (n, c) for (n, c) in warmup_targets
            if (store.get_account(n) is None or store.get_account(n).spambot_status != "restricted")
        ]

    # Одновременный запуск очереди и прогрева/переписки
    inter_delay = float(cfg.get("pause_between_messages", 0) or 0) if live else 0.0
    jitter = float(anti_ban.get("random_jitter_seconds", 0) or 0) if live else 0.0

    queue_coro = run_queue(
        store,
        _get_or_connect,
        live=live,
        max_tasks=max_tasks,
        inter_task_delay=inter_delay,
        jitter_seconds=jitter,
        anti_ban=anti_ban,
    )

    if live and warmup_targets:
        warmup_coro = run_warmup_cycle(
            warmup_targets,
            store,
            anti_ban=anti_ban,
            check_spambot_flag=False,
        )
        queue_res, warmup_res = await asyncio.gather(queue_coro, warmup_coro)
        report["queue_processed"] = queue_res
        report["warmup"] = warmup_res
    else:
        report["queue_processed"] = await queue_coro
        report["warmup"] = {"skipped": "dry_run" if not live else "no_connected_accounts"}

    # Безопасный добор clean-воркеров в недостающие чаты (по флагу --join-missing)
    if live and join_missing and not store.is_halted():
        master_acc = pool.get_master_account()
        if master_acc is not None:
            pending_pairs = [
                (m.account_session, m.chat_id)
                for m in store.list_memberships()
                if m.status in ("not_member", "pending_invite")
                and m.account_session != master_acc.session_name
                and (store.get_account(m.account_session) is not None
                     and store.get_account(m.account_session).spambot_status == "clean")
            ]
            if pending_pairs:
                try:
                    m_cli = await _get_or_connect(master_acc.session_name)
                    if m_cli is not None:
                        report["join_summary"] = await safe_join_batch(
                            m_cli,
                            _get_or_connect,
                            store,
                            pending_pairs,
                            master_session=master_acc.session_name,
                            anti_ban=anti_ban,
                            max_joins=max_joins_per_cycle,
                        )
                except Exception as e:
                    logger.warning("Ошибка safe_join_batch в autopilot: %s", e)

    # 5. Supabase push после цикла
    if sb is not None and sb.is_configured:
        try:
            report["supabase_pushed"] = sb.push_store_accounts(store)
        except Exception as e:
            logger.warning("Supabase push (accounts) не удался: %s", e)
        try:
            report["memberships_pushed"] = sb.push_memberships(store)
        except Exception as e:
            logger.warning("Supabase push (memberships) не удался: %s", e)

    store.log_event(
        "autopilot_cycle",
        f"mode={report['mode']} queue={report['queue_processed']} connected={report['accounts_connected']}",
    )
    return report


async def run_forever(args: argparse.Namespace) -> int:
    _load_dotenv_if_present()
    os.chdir(Path(__file__).resolve().parent)
    setup_logging()

    if args.with_web:
        _start_web_in_background()

    store = PipelineStore()
    first = True
    try:
        while True:
            report = await run_cycle(
                store,
                account_pool,
                live=args.live,
                message_path=args.message,
                max_tasks=args.max_tasks,
                force_spambot=(args.check_spambot and first),
                spambot_every=args.spambot_every,
                join_missing=args.join_missing,
                skip_supabase=args.skip_supabase,
            )
            first = False
            logger.info("Autopilot цикл завершён: %s", report)
            print(f"[autopilot] {report}", flush=True)

            if args.once:
                return 0

            base = max(10.0, float(args.interval))
            sleep_for = random.uniform(base * 0.8, base * 1.2)
            logger.info("Следующий цикл через %.0f сек...", sleep_for)
            await asyncio.sleep(sleep_for)
    except KeyboardInterrupt:
        logger.info("Autopilot остановлен пользователем (Ctrl+C)")
        return 0
    finally:
        for acc in account_pool.accounts:
            if acc.client is not None:
                try:
                    await acc.disconnect()
                except Exception:
                    pass


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Единый автономный запуск защиты, прогрева, очереди и Supabase")
    p.add_argument("--once", action="store_true", help="Выполнить один цикл и выйти")
    p.add_argument("--live", action="store_true", help="Выполнять реальные действия в Telegram (иначе dry-run)")
    p.add_argument("--check-spambot", action="store_true", help="Принудительно проверить @SpamBot в первом цикле")
    p.add_argument("--interval", type=float, default=900.0, help="Базовый интервал между циклами в сек (по умолчанию 900)")
    p.add_argument("--spambot-every", type=float, default=21600.0, help="Период проверки @SpamBot в сек (по умолчанию 21600 = 6ч)")
    p.add_argument("--with-web", action="store_true", help="Запустить веб-панель управления в фоне")
    p.add_argument("--message", default="content/message.txt", help="Путь к файлу сообщения кампании")
    p.add_argument("--max-tasks", type=int, default=10, help="Максимум задач очереди за один цикл")
    p.add_argument("--join-missing", action="store_true", help="Безопасно добавлять clean-воркеров в недостающие чаты (до 2/цикл)")
    p.add_argument("--skip-supabase", action="store_true", help="Отключить синхронизацию с Supabase")
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    return asyncio.run(run_forever(_parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
