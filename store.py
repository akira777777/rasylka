"""
Персистентное хранилище конвейера «Рассылка».

• Данные лежат в каталоге data/ (вне Git): candidates.json, campaigns.json,
  tasks.json, registry.json, pauses.json, events.json.
• Запись атомарная (temp + os.replace), как в config_loader.save_config.
• Эксклюзивность между процессами — через lock-файл (O_CREAT|O_EXCL) с pid
  и таймстампом; протухшие блоки (> LOCK_STALE_SECONDS) считаются сбитыми.
• claim_task гарантирует, что одно задание не возьмут два воркера одновременно.
• При загрузке задания в статусе sending считаются «упавшими»: переводятся
  в unknown и НЕ повторяются автоматически (результат нельзя подтвердить).
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from domain import Candidate, Campaign, Permission, AccountRecord, Task, MembershipRecord

try:
    import psutil
except ImportError:
    psutil = None

logger = logging.getLogger("store")

LOCK_STALE_SECONDS = 120


def _read_lock_pid(path: Path) -> Optional[int]:
    try:
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw:
        return None
    first = raw.split()[0]
    try:
        pid = int(first)
        return pid if pid > 0 else None
    except ValueError:
        return None


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is not None:
        try:
            return bool(psutil.pid_exists(pid))
        except Exception:
            pass
    if os.name == "posix":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
    return True


class StoreLockError(RuntimeError):
    """Не удалось получить эксклюзивную блокировку хранилища."""


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def _get_thread_lock(data_dir: Path, name: str) -> threading.Lock:
    key = (str(data_dir.resolve()), name)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _read_lock_token(path: Path) -> tuple[Optional[int], Optional[str]]:
    try:
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None, None
    if not raw:
        return None, None
    parts = raw.split()
    try:
        pid = int(parts[0])
        pid = pid if pid > 0 else None
    except ValueError:
        pid = None
    token = parts[1] if len(parts) >= 2 else None
    return pid, token


class _FileLock:
    """Кросс-процессный лок: data/<name>.lock с pid, токеном владельца и временем."""

    def __init__(self, data_dir: Path, name: str):
        self.path = data_dir / f"{name}.lock"
        self._thread_lock = _get_thread_lock(data_dir, name)
        self._owner_token: Optional[str] = None

    def __enter__(self):
        self._thread_lock.acquire()
        deadline = time.time() + 10
        token = uuid.uuid4().hex
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()} {token} {time.time()}".encode("ascii"))
                finally:
                    os.close(fd)
                self._owner_token = token
                return self
            except FileExistsError:
                # Сбитый лок от мёртвого процесса или протухший по таймауту — выкидываем
                try:
                    stat = os.stat(self.path)
                    lock_pid, lock_tok = _read_lock_token(self.path)
                    is_stale = time.time() - stat.st_mtime > LOCK_STALE_SECONDS
                    is_dead = lock_pid is not None and not _is_pid_alive(lock_pid)
                    if is_stale or is_dead:
                        # Перечитываем токен непосредственно перед удалением (снижаем окно гонки)
                        cur_pid, cur_tok = _read_lock_token(self.path)
                        if cur_pid == lock_pid and cur_tok == lock_tok:
                            if is_dead:
                                logger.warning("Снят устаревший лок %s (PID %d не существует)", self.path, lock_pid)
                            self.path.unlink(missing_ok=True)
                            continue
                except OSError:
                    pass
                if time.time() > deadline:
                    self._thread_lock.release()
                    raise StoreLockError(f"Хранилище занято: {self.path}")
                time.sleep(0.05)
            except OSError as e:
                self._thread_lock.release()
                raise StoreLockError(f"Не удалось захватить лок {self.path}: {e}")

    def __exit__(self, exc_type, exc, tb):
        try:
            # Удаляем только собственный lock-файл
            if self._owner_token is not None:
                _, cur_tok = _read_lock_token(self.path)
                if cur_tok == self._owner_token:
                    self.path.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            self._owner_token = None
            self._thread_lock.release()
        return False


def _replace_with_retry(tmp_name: str, target: Path, attempts: int = 6) -> None:
    """На Windows/OneDrive os.replace может кратковременно давать PermissionError."""
    delay = 0.02
    for i in range(attempts):
        try:
            os.replace(tmp_name, target)
            return
        except PermissionError:
            if i + 1 >= attempts:
                raise
            time.sleep(delay)
            delay = min(0.5, delay * 2)


def _atomic_write_json(path: Path, data) -> None:
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent), delete=False, suffix=".tmp"
        ) as f:
            tmp_name = f.name
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass


class PipelineStore:
    """Хранилище кандидатов, кампаний, заданий, реестра, пауз и журнала событий."""

    def __init__(self, data_dir: str = "data", halt_file: str = "HALT"):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.halt_file = Path(halt_file)
        self._locks = {
            name: _FileLock(self.data_dir, name)
            for name in ("candidates", "campaigns", "tasks", "registry", "pauses", "events", "memberships")
        }

    # ------------------------------------------------------------------
    # Базовые операции с коллекциями
    # ------------------------------------------------------------------
    def _path(self, name: str) -> Path:
        return self.data_dir / f"{name}.json"

    def _read(self, name: str) -> list:
        path = self._path(name)
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError(f"Файл {path} повреждён: ожидался JSON-массив")
            return data
        except json.JSONDecodeError as e:
            logger.error("Файл %s повреждён (JSON): %s — запись заблокирована, чтобы не стереть данные", path, e)
            raise ValueError(f"Повреждён файл хранилища {path}: {e}") from e
        except OSError as e:
            logger.error("Не удалось прочитать %s: %s", path, e)
            raise

    def _write(self, name: str, items: list) -> None:
        _atomic_write_json(self._path(name), items)

    # ------------------------------------------------------------------
    # Кандидаты
    # ------------------------------------------------------------------
    def add_candidates(self, chats: list[dict], source: str, relevance_basis: str = "") -> list[Candidate]:
        """Сохраняет найденные чаты как КАНДИДАТОВ. Ничего не пишет в очередь.

        Дедупликация по chat_id: существующий кандидат не дублируется,
        у него обновляется checked_at.
        """
        added: list[Candidate] = []
        with self._locks["candidates"]:
            raw = self._read("candidates")
            by_id = {c["chat_id"]: c for c in raw}
            now = time.time()
            for chat in chats:
                raw_cid = chat.get("chat_id")
                if raw_cid is None:
                    continue
                cid = int(raw_cid)
                if cid in by_id:
                    by_id[cid]["checked_at"] = now
                    continue
                cand = Candidate(
                    chat_id=cid,
                    title=chat.get("title", "") or "",
                    username=chat.get("username"),
                    is_channel=bool(chat.get("is_channel", False)),
                    members=int(chat.get("members", 0) or 0),
                    source=source,
                    found_at=now,
                    checked_at=now,
                    relevance_basis=relevance_basis or chat.get("relevance_basis", ""),
                    publication_rules=chat.get("publication_rules", ""),
                    status="candidate",
                )
                by_id[cid] = cand.to_dict()
                added.append(cand)
            self._write("candidates", list(by_id.values()))
        return added

    def list_candidates(self, status: Optional[str] = None) -> list[Candidate]:
        items = [Candidate.from_dict(d) for d in self._read("candidates")]
        if status:
            items = [c for c in items if c.status == status]
        return items

    def set_candidate_status(self, candidate_id: str, status: str, note: str = "") -> Optional[Candidate]:
        with self._locks["candidates"]:
            raw = self._read("candidates")
            for d in raw:
                if d.get("id") == candidate_id:
                    d["status"] = status
                    d["review_note"] = note
                    d["checked_at"] = time.time()
                    self._write("candidates", raw)
                    return Candidate.from_dict(d)
        return None

    # ------------------------------------------------------------------
    # Реестр аккаунтов и разрешений
    # ------------------------------------------------------------------
    def upsert_account(self, record: AccountRecord) -> AccountRecord:
        with self._locks["registry"]:
            raw = self._read("registry")
            raw = [d for d in raw if d.get("kind") != "account" or d.get("session_name") != record.session_name]
            d = record.to_dict()
            d["kind"] = "account"
            raw.append(d)
            self._write("registry", raw)
        return record

    def list_accounts(self) -> list[AccountRecord]:
        raw = self._read("registry")
        return [AccountRecord.from_dict(d) for d in raw if d.get("kind") == "account"]

    def get_account(self, session_name: str) -> Optional[AccountRecord]:
        for acc in self.list_accounts():
            if acc.session_name == session_name:
                return acc
        return None

    def upsert_permission(self, perm: Permission) -> Permission:
        with self._locks["registry"]:
            raw = self._read("registry")
            raw = [d for d in raw if not (d.get("kind") == "permission" and d.get("id") == perm.id)]
            d = perm.to_dict()
            d["kind"] = "permission"
            raw.append(d)
            self._write("registry", raw)
        return perm

    def list_permissions(self, chat_id: Optional[int] = None,
                         account_session: Optional[str] = None) -> list[Permission]:
        raw = self._read("registry")
        items = [Permission.from_dict(d) for d in raw if d.get("kind") == "permission"]
        if chat_id is not None:
            items = [p for p in items if p.chat_id == chat_id]
        if account_session is not None:
            items = [p for p in items if p.account_session == account_session]
        return items

    def revoke_permission(self, permission_id: str) -> bool:
        with self._locks["registry"]:
            raw = self._read("registry")
            for d in raw:
                if d.get("kind") == "permission" and d.get("id") == permission_id:
                    d["status"] = "revoked"
                    self._write("registry", raw)
                    return True
        return False
    # ------------------------------------------------------------------
    # Паузы и аварийная остановка
    # ------------------------------------------------------------------
    def _read_pauses(self) -> dict:
        path = self._path("pauses")
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"Файл {path} повреждён: ожидался JSON-объект")
            return data
        except json.JSONDecodeError as e:
            logger.error("Файл пауз %s повреждён (JSON): %s — fail-closed", path, e)
            raise ValueError(f"Повреждён файл пауз {path}: {e}") from e
        except OSError as e:
            logger.error("Не удалось прочитать файл пауз %s: %s", path, e)
            raise

    def set_pause(self, kind: str, key: str, seconds: float) -> float:
        """Ставит паузу (account|chat|campaign). Возвращает timestamp окончания.

        Пауза сохраняется на диск и переживает перезапуск.
        Существующую более длинную паузу не укорачивает.
        """
        until = time.time() + max(0.0, seconds)
        with self._locks["pauses"]:
            pauses = self._read_pauses()
            bucket = pauses.setdefault(kind, {})
            existing = float(bucket.get(key, 0))
            bucket[key] = max(existing, until)
            _atomic_write_json(self._path("pauses"), pauses)
        return bucket[key]

    def get_pause(self, kind: str, key: str) -> float:
        return float(self._read_pauses().get(kind, {}).get(key, 0))

    def pause_active(self, kind: str, key: str) -> bool:
        return self.get_pause(kind, key) > time.time()

    def clear_pause(self, kind: str, key: str) -> None:
        with self._locks["pauses"]:
            pauses = self._read_pauses()
            pauses.get(kind, {}).pop(key, None)
            _atomic_write_json(self._path("pauses"), pauses)

    def list_active_pauses(self) -> list[dict]:
        """Возвращает список активных пауз с остатком времени в секундах."""
        now = time.time()
        pauses = self._read_pauses()
        items: list[dict] = []
        for kind in ("account", "chat", "campaign"):
            bucket = pauses.get(kind, {})
            if not isinstance(bucket, dict):
                continue
            for key, until in bucket.items():
                try:
                    until_f = float(until)
                except (TypeError, ValueError):
                    continue
                if until_f > now:
                    items.append({
                        "kind": kind,
                        "key": str(key),
                        "pause_until": until_f,
                        "remaining_seconds": int(math.ceil(until_f - now)),
                    })
        return items

    def is_halted(self) -> bool:
        return self.halt_file.exists()

    def get_halt_reason(self) -> str:
        if not self.halt_file.exists():
            return ""
        try:
            return self.halt_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def set_halt(self, reason: str = "") -> None:
        self.halt_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=str(self.halt_file.parent), delete=False, suffix=".tmp"
            ) as f:
                tmp_name = f.name
                f.write(reason or "аварийная остановка")
                f.flush()
                os.fsync(f.fileno())
            _replace_with_retry(tmp_name, self.halt_file)
            tmp_name = None
        finally:
            if tmp_name is not None:
                try:
                    Path(tmp_name).unlink(missing_ok=True)
                except OSError:
                    pass

    def clear_halt(self) -> None:
        self.halt_file.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Задания очереди
    # ------------------------------------------------------------------
    def add_task(self, task: Task) -> Task:
        """Добавляет задание, не допуская дублей по publish_key.

        Задание в статусах sent/unknown/queued/sending/paused с тем же ключом
        блокирует повторную постановку (защита от републикации).
        """
        with self._locks["tasks"]:
            raw = self._read("tasks")
            for d in raw:
                if d.get("dry_run"):
                    continue
                status = d.get("status")
                if d.get("publish_key") == task.publish_key and status in (
                    "sent", "unknown", "queued", "sending", "paused", "failed", "blocked", "needs_approval"
                ):
                    logger.info("Задание с ключом %s уже существует (%s) — пропуск",
                                task.publish_key, status)
                    return Task.from_dict(d)
                # Защита от двойной отправки в один чат/слот при переназначении аккаунта
                if (
                    d.get("campaign_id") == task.campaign_id
                    and d.get("chat_id") == task.chat_id
                    and d.get("slot") == task.slot
                    and status in ("sent", "sending", "unknown")
                ):
                    logger.info(
                        "Слот %s для чата %s в кампании %s уже занят (%s) — пропуск",
                        task.slot, task.chat_id, task.campaign_id, status,
                    )
                    return Task.from_dict(d)
            raw.append(task.to_dict())
            self._write("tasks", raw)
        return task

    def list_tasks(self, status: Optional[str] = None) -> list[Task]:
        items = [Task.from_dict(d) for d in self._read("tasks")]
        if status:
            if isinstance(status, (list, tuple)):
                items = [t for t in items if t.status in status]
            else:
                items = [t for t in items if t.status == status]
        return items

    def get_task(self, task_id: str) -> Optional[Task]:
        for d in self._read("tasks"):
            if d.get("id") == task_id:
                return Task.from_dict(d)
        return None

    def update_task(self, task: Task) -> Task:
        """Атомарно обновляет задание по id (полная замена записи)."""
        task.updated_at = time.time()
        with self._locks["tasks"]:
            raw = self._read("tasks")
            for i, d in enumerate(raw):
                if d.get("id") == task.id:
                    raw[i] = task.to_dict()
                    break
            self._write("tasks", raw)
        return task

    def claim_task(self, worker_id: str, lease_seconds: float = 300.0) -> Optional[Task]:
        """Атомарно забирает следующее задание себе.

        Два воркера не могут получить одно задание: claim выполняется под
        локом, статус меняется на sending с lease. Если lease истёк (воркер
        упал) — задание считается с неизвестным результатом (unknown).
        """
        now = time.time()
        with self._locks["tasks"]:
            raw = self._read("tasks")
            changed = False
            for d in raw:
                # Восстановление после падения: sending с истёкшим lease -> unknown
                if d.get("status") == "sending" and float(d.get("lease_expires", 0)) < now:
                    d["status"] = "unknown"
                    d["block_reason"] = "воркер упал или истёк lease; результат неподтверждён"
                    d["updated_at"] = now
                    changed = True
                    continue
                if d.get("status") != "queued":
                    continue
                if float(d.get("run_after", 0)) > now:
                    continue
                d["status"] = "sending"
                d["worker_id"] = worker_id
                d["lease_expires"] = now + lease_seconds
                d["attempts"] = int(d.get("attempts", 0)) + 1
                d["updated_at"] = now
                changed = True
                self._write("tasks", raw)
                return Task.from_dict(d)
            if changed:
                self._write("tasks", raw)
        return None

    def sent_today_count(self, chat_id: int) -> int:
        """Сколько подтверждённых (не dry-run) публикаций в чат за последние сутки."""
        cutoff = time.time() - 86400
        count = 0
        for d in self._read("tasks"):
            if (
                d.get("chat_id") == chat_id
                and d.get("status") == "sent"
                and not d.get("dry_run")
            ):
                if float(d.get("sent_at") or 0) >= cutoff:
                    count += 1
        return count

    def sent_today_by_account(self, account_session: str) -> int:
        """Сколько подтверждённых (не dry-run) публикаций сделал аккаунт за сутки."""
        cutoff = time.time() - 86400
        count = 0
        for d in self._read("tasks"):
            if (
                d.get("account_session") == account_session
                and d.get("status") == "sent"
                and not d.get("dry_run")
                and float(d.get("sent_at") or 0) >= cutoff
            ):
                count += 1
        return count

    def sent_today_total(self) -> int:
        """Сколько подтверждённых (не dry-run) публикаций сделано всего за сутки."""
        cutoff = time.time() - 86400
        count = 0
        for d in self._read("tasks"):
            if (
                d.get("status") == "sent"
                and not d.get("dry_run")
                and float(d.get("sent_at") or 0) >= cutoff
            ):
                count += 1
        return count

    # ------------------------------------------------------------------
    # Журнал событий (результаты и причины блокировок)
    # ------------------------------------------------------------------
    def log_event(self, event: str, reason: str = "", **extra) -> dict:
        record = {
            "id": event + "_" + str(int(time.time() * 1000)),
            "ts": time.time(),
            "event": event,
            "reason": reason,
            **extra,
        }
        with self._locks["events"]:
            raw = self._read("events")
            raw.append(record)
            # Ограничиваем журнал, чтобы файл не рос бесконечно
            if len(raw) > 5000:
                raw = raw[-5000:]
            self._write("events", raw)
        return record

    def list_events(self, limit: int = 100) -> list[dict]:
        if limit <= 0:
            return []
        raw = self._read("events")
        return raw[-limit:]
    # ------------------------------------------------------------------
    # Кампании
    # ------------------------------------------------------------------
    def save_campaign(self, campaign: Campaign) -> Campaign:
        with self._locks["campaigns"]:
            raw = self._read("campaigns")
            raw = [d for d in raw if d.get("id") != campaign.id]
            raw.append(campaign.to_dict())
            self._write("campaigns", raw)
        return campaign

    def get_campaign(self, campaign_id: str) -> Optional[Campaign]:
        for d in self._read("campaigns"):
            if d.get("id") == campaign_id:
                return Campaign.from_dict(d)
        return None

    def list_campaigns(self) -> list[Campaign]:
        return [Campaign.from_dict(d) for d in self._read("campaigns")]

    # ------------------------------------------------------------------
    # Членство аккаунтов в чатах (матрица account × chat)
    # ------------------------------------------------------------------
    def upsert_membership(self, record: MembershipRecord) -> MembershipRecord:
        with self._locks["memberships"]:
            raw = self._read("memberships")
            raw = [
                d for d in raw
                if not (int(d.get("chat_id", 0)) == int(record.chat_id)
                        and d.get("account_session") == record.account_session)
            ]
            raw.append(record.to_dict())
            self._write("memberships", raw)
        return record

    def list_memberships(
        self,
        chat_id: Optional[int] = None,
        account_session: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[MembershipRecord]:
        items = [MembershipRecord.from_dict(d) for d in self._read("memberships")]
        if chat_id is not None:
            items = [m for m in items if int(m.chat_id) == int(chat_id)]
        if account_session is not None:
            items = [m for m in items if m.account_session == account_session]
        if status is not None:
            items = [m for m in items if m.status == status]
        return items

    def get_membership(self, chat_id: int, account_session: str) -> Optional[MembershipRecord]:
        matches = self.list_memberships(chat_id=chat_id, account_session=account_session)
        return matches[0] if matches else None