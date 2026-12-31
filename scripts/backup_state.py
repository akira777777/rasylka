#!/usr/bin/env python3
"""Создание согласованного резервного архива состояния (data/, config.json, sessions/).

Примеры:
  python scripts/backup_state.py
  python scripts/backup_state.py --out C:/Backups/telegram-broadcast --keep 14
  python scripts/backup_state.py --no-sessions
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sqlite_snapshot(src: Path, dst: Path) -> None:
    """Делает консистентный снимок SQLite .session через backup API и закрывает дескрипторы."""
    sconn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=10)
    try:
        dconn = sqlite3.connect(str(dst))
        try:
            sconn.backup(dconn)
        finally:
            dconn.close()
    finally:
        sconn.close()


def create_backup(out_dir: Path, include_sessions: bool = True, keep: int = 14) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive = out_dir / f"backup_{stamp}.zip"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            cfg = ROOT / "config.json"
            if cfg.is_file():
                zf.write(cfg, arcname="config.json")

            data_dir = ROOT / "data"
            if data_dir.is_dir():
                for f in sorted(data_dir.rglob("*")):
                    if f.is_file() and f.suffix not in (".lock", ".tmp"):
                        zf.write(f, arcname=str(f.relative_to(ROOT)))

            if include_sessions:
                sessions_dir = ROOT / "sessions"
                if sessions_dir.is_dir():
                    for sf in sorted(sessions_dir.glob("*.session")):
                        snap = tmp_dir / sf.name
                        try:
                            _sqlite_snapshot(sf, snap)
                            zf.write(snap, arcname=f"sessions/{sf.name}")
                        except sqlite3.Error:
                            # Fallback на прямое копирование, если файл не SQLite
                            zf.write(sf, arcname=f"sessions/{sf.name}")

    if keep > 0:
        archives = sorted(out_dir.glob("backup_*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in archives[keep:]:
            old.unlink(missing_ok=True)

    return archive


def main() -> int:
    p = argparse.ArgumentParser(description="Резервное копирование состояния рассылки")
    p.add_argument("--out", default=str(ROOT / "backups"), help="каталог для архивов")
    p.add_argument("--no-sessions", action="store_true", help="не включать sessions/*.session")
    p.add_argument("--keep", type=int, default=14, help="сколько последних архивов хранить (0 = все)")
    args = p.parse_args()

    archive = create_backup(Path(args.out), include_sessions=not args.no_sessions, keep=args.keep)
    size_kb = archive.stat().st_size / 1024
    print(f"[OK] Бэкап создан: {archive} ({size_kb:.1f} KB)")
    if not args.no_sessions:
        print("[WARN] Архив содержит Telethon .session — храните его в защищённом месте вне облаков и Git.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
