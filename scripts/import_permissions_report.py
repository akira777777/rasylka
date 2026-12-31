"""Импорт статусов @SpamBot и матрицы прав из docs/telegram-permissions-report.md в data/registry.json.

Идемпотентный запуск:
  python scripts/import_permissions_report.py --dry-run   # предпросмотр без записи
  python scripts/import_permissions_report.py             # запись в data/registry.json

Правила безопасности:
- Не проставляет owner_consent=True (согласие владельца фиксируется отдельно оператором).
- Для всех 221 пары ставит human_check_status="unchecked" (как указано в отчёте).
- Статусы матрицы «Отказ», «Запрет», «Вне», «Недоступен», «?» сохраняются с status="revoked".
- Статус «Право» сохраняется с status="active", но блокируется guard'ом из-за human_check_status="unchecked".
- При повторном запуске обновляет существующие записи по session_name и (chat_id, account_session).
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from domain import AccountRecord, Permission
from store import PipelineStore

DEFAULT_REPORT = ROOT / "docs" / "telegram-permissions-report.md"
REPORT_DATE_TAG = "2026-12-31"


def _parse_iso_utc(value: str) -> float | None:
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _session_files_sorted(sessions_dir: Path) -> list[Path]:
    return sorted(
        [p for p in sessions_dir.glob("*.session") if p.is_file()],
        key=lambda p: p.name.lower(),
    )


def _resolve_session_name(label: str, sorted_sessions: list[Path]) -> str:
    clean = label.strip()
    if clean == "tg_session":
        match = [p for p in sorted_sessions if p.stem == "tg_session"]
        if not match:
            raise ValueError("Файл sessions/tg_session.session не найден")
        return match[0].stem
    m = re.match(r"^Сессия\s+(\d+)\b", clean)
    if not m:
        raise ValueError(f"Не распознан ярлык сессии в отчёте: {label!r}")
    idx = int(m.group(1))
    if idx < 1 or idx > len(sorted_sessions):
        raise ValueError(f"Индекс сессии вне диапазона: {idx} (всего {len(sorted_sessions)})")
    return sorted_sessions[idx - 1].stem


def parse_report(report_path: Path, sessions_dir: Path) -> tuple[list[dict], list[dict], list[dict]]:
    text = report_path.read_text(encoding="utf-8")
    sorted_sessions = _session_files_sorted(sessions_dir)
    if not sorted_sessions:
        raise ValueError(f"В {sessions_dir} не найдено ни одного .session файла")

    spambot_rows: list[dict] = []
    chats: list[dict] = []
    matrix_rows: list[dict] = []

    section = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            if "Антиспам-ограничения" in line:
                section = "spambot"
            elif "Чаты в порядке" in line:
                section = "chats"
            elif "Матрица прав" in line:
                section = "matrix"
            else:
                section = None
            continue

        if not line.startswith("|") or line.startswith("|---") or line.startswith("| ---:"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]

        if section == "spambot":
            if cells[0] == "Сессия" or len(cells) < 4:
                continue
            label, restricted_raw, answer, ts_raw = cells[:4]
            session_name = _resolve_session_name(label, sorted_sessions)
            if restricted_raw == "Есть":
                spambot_status = "restricted"
            elif restricted_raw == "Нет":
                spambot_status = "clean"
            else:
                spambot_status = "unchecked"
            spambot_rows.append({
                "label": label,
                "session_name": session_name,
                "spambot_status": spambot_status,
                "spambot_checked_at": _parse_iso_utc(ts_raw),
                "spambot_note": answer,
            })

        elif section == "chats":
            if cells[0] in ("№", "**Итого**") or len(cells) < 3:
                continue
            num = int(cells[0])
            title = cells[1]
            chat_id = int(cells[2])
            chats.append({"num": num, "title": title, "chat_id": chat_id})

        elif section == "matrix":
            if cells[0] == "Сессия" or len(cells) < 3:
                continue
            label = cells[0]
            auth = cells[1]
            statuses = cells[2:]
            session_name = _resolve_session_name(label, sorted_sessions)
            matrix_rows.append({
                "label": label,
                "session_name": session_name,
                "auth": auth,
                "statuses": statuses,
            })

    if not spambot_rows:
        raise ValueError("Не найдены строки @SpamBot в отчёте")
    if not chats:
        raise ValueError("Не найдены чаты в отчёте")
    if not matrix_rows:
        raise ValueError("Не найдены строки матрицы прав в отчёте")
    for row in matrix_rows:
        if len(row["statuses"]) != len(chats):
            raise ValueError(
                f"Несовпадение числа столбцов у {row['label']}: "
                f"{len(row['statuses'])} != {len(chats)}"
            )

    return spambot_rows, chats, matrix_rows


def sync_registry(
    store: PipelineStore,
    spambot_rows: list[dict],
    chats: list[dict],
    matrix_rows: list[dict],
    *,
    dry_run: bool = False,
) -> dict:
    acc_stats = {"restricted": 0, "clean": 0, "unchecked": 0}
    perm_stats = {"active": 0, "revoked": 0, "unchecked_human": 0}

    with store._locks["registry"]:
        raw = store._read("registry")
        existing_accounts = {
            d["session_name"]: AccountRecord.from_dict(d)
            for d in raw
            if d.get("kind") == "account" and "session_name" in d
        }
        existing_perms = {
            (d["chat_id"], d["account_session"]): Permission.from_dict(d)
            for d in raw
            if d.get("kind") == "permission" and "chat_id" in d and "account_session" in d
        }
        other_items = [d for d in raw if d.get("kind") not in ("account", "permission")]

        for row in spambot_rows:
            sname = row["session_name"]
            acc_stats[row["spambot_status"]] = acc_stats.get(row["spambot_status"], 0) + 1
            prev = existing_accounts.get(sname)
            note_parts = [f"отчёт {REPORT_DATE_TAG}: {row['label']}"]
            if prev and prev.note and REPORT_DATE_TAG not in prev.note:
                note_parts.append(prev.note)
            rec = AccountRecord(
                session_name=sname,
                owner_name=prev.owner_name if prev else "",
                owner_consent=prev.owner_consent if prev else False,
                consent_at=prev.consent_at if prev else None,
                is_active=prev.is_active if prev else True,
                spambot_status=row["spambot_status"],
                spambot_checked_at=row["spambot_checked_at"],
                spambot_note=row["spambot_note"],
                note="; ".join(note_parts),
            )
            existing_accounts[sname] = rec

        for row in matrix_rows:
            sname = row["session_name"]
            for chat, cell_status in zip(chats, row["statuses"]):
                cid = chat["chat_id"]
                prev = existing_perms.get((cid, sname))
                is_allowed_by_tg = cell_status == "Право"
                perm_status = "active" if is_allowed_by_tg else "revoked"
                human_check_status = (
                    prev.human_check_status
                    if (prev and prev.human_check_status in ("verified", "not_required"))
                    else "unchecked"
                )
                reason = f"отчёт {REPORT_DATE_TAG}: {cell_status}"
                if is_allowed_by_tg:
                    reason += " (доставка не подтверждена; требуется проверка «Я не бот» и согласие админа)"
                elif cell_status == "Отказ":
                    reason += " (UserBannedInChannelError)"

                perm_stats[perm_status] += 1
                if human_check_status == "unchecked":
                    perm_stats["unchecked_human"] += 1

                kwargs = dict(
                    chat_id=cid,
                    account_session=sname,
                    topic=prev.topic if prev else chat["title"],
                    frequency_per_day=prev.frequency_per_day if prev else 1,
                    admin_confirmation=reason,
                    human_check_status=human_check_status,
                    valid_until=prev.valid_until if prev else None,
                    status=perm_status,
                    granted_by=prev.granted_by if prev else f"report:{REPORT_DATE_TAG}",
                )
                if prev:
                    kwargs["id"] = prev.id
                    kwargs["granted_at"] = prev.granted_at
                existing_perms[(cid, sname)] = Permission(**kwargs)

        if not dry_run:
            merged = list(other_items)
            for rec in sorted(existing_accounts.values(), key=lambda a: a.session_name.lower()):
                d = rec.to_dict()
                d["kind"] = "account"
                merged.append(d)
            for perm in sorted(existing_perms.values(), key=lambda p: (p.chat_id, p.account_session.lower())):
                d = perm.to_dict()
                d["kind"] = "permission"
                merged.append(d)
            store._write("registry", merged)

    return {
        "accounts_total": len(spambot_rows),
        "accounts_by_spambot": acc_stats,
        "chats_total": len(chats),
        "permissions_total": len(matrix_rows) * len(chats),
        "permissions_by_status": perm_stats,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Импорт отчёта прав и @SpamBot в data/registry.json")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--sessions-dir", type=Path, default=ROOT / "sessions")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    spambot_rows, chats, matrix_rows = parse_report(args.report, args.sessions_dir)
    store = PipelineStore(data_dir=str(args.data_dir))
    summary = sync_registry(store, spambot_rows, chats, matrix_rows, dry_run=args.dry_run)

    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    print(f"[{mode}] Аккаунтов: {summary['accounts_total']} {summary['accounts_by_spambot']}")
    print(
        f"[{mode}] Чатов: {summary['chats_total']}, пар: {summary['permissions_total']} "
        f"{summary['permissions_by_status']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
