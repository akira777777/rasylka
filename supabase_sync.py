"""
Синхронизация реестра аккаунтов (AccountRecord) с Supabase (таблица tg_accounts).
Работает через PostgREST API без дополнительных зависимостей.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

from domain import AccountRecord


def _load_dotenv_if_present() -> None:
    """Подгружает .env без перезаписи уже заданных переменных окружения."""
    try:
        from dotenv import load_dotenv
        load_dotenv(override=False)
        return
    except ImportError:
        pass
    env_path = Path(".env")
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _get_supabase_config() -> tuple[str, str]:
    _load_dotenv_if_present()
    url = (
        os.getenv("SUPABASE_URL")
        or os.getenv("NEXT_PUBLIC_SUPABASE_URL")
        or ""
    ).strip().rstrip("/")
    key = (
        os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_SECRET_KEY")
        or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or os.getenv("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip()
    return url, key


class SupabaseAccountSync:
    """Клиент синхронизации AccountRecord <-> Supabase tg_accounts."""

    def __init__(self, url: Optional[str] = None, key: Optional[str] = None):
        env_url, env_key = _get_supabase_config()
        self.url = (url or env_url).rstrip("/")
        self.key = key or env_key

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.key)

    def _request(self, method: str, path: str, payload: Optional[object] = None,
                 extra_headers: Optional[dict] = None) -> object:
        if not self.is_configured:
            raise RuntimeError("SUPABASE_URL / SUPABASE_KEY не заданы")
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(f"{self.url}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else []

    @staticmethod
    def _to_row(acc: AccountRecord) -> dict:
        return {
            "session_name": acc.session_name,
            "owner_name": acc.owner_name,
            "owner_consent": acc.owner_consent,
            "is_active": acc.is_active,
            "spambot_status": acc.spambot_status,
            "spambot_checked_at": acc.spambot_checked_at,
            "spambot_note": acc.spambot_note,
            "proxy": acc.proxy,
            "device_model": acc.device_model,
            "system_version": acc.system_version,
            "app_version": acc.app_version,
            "lang_code": acc.lang_code,
            "system_lang_code": acc.system_lang_code,
            "warmup_started_at": acc.warmup_started_at,
            "daily_limit_override": acc.daily_limit_override,
            "flood_cooldown_until": acc.flood_cooldown_until,
        }

    def upsert_account(self, acc: AccountRecord) -> None:
        """Сохраняет или обновляет AccountRecord в таблице tg_accounts."""
        self._request(
            "POST",
            "/rest/v1/tg_accounts?on_conflict=session_name",
            payload=self._to_row(acc),
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def fetch_accounts(self) -> List[AccountRecord]:
        """Загружает все аккаунты из таблицы tg_accounts."""
        rows = self._request("GET", "/rest/v1/tg_accounts?select=*")
        return [AccountRecord.from_dict(r) for r in rows] if isinstance(rows, list) else []

    def push_store_accounts(self, store) -> int:
        """Выгружает все AccountRecord из локального PipelineStore в Supabase."""
        accounts = store.list_accounts()
        if not accounts:
            return 0
        self._request(
            "POST",
            "/rest/v1/tg_accounts?on_conflict=session_name",
            payload=[self._to_row(a) for a in accounts],
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )
        return len(accounts)

    def pull_to_store(self, store, preserve_local_defaults: bool = True) -> int:
        """Загружает аккаунты из Supabase в локальный PipelineStore.

        Если preserve_local_defaults=True, не затирает заполненные локальные
        device_model / system_version / app_version / warmup_started_at /
        owner_consent пустыми значениями с сервера.
        """
        rows = self.fetch_accounts()
        for remote in rows:
            local = store.get_account(remote.session_name) if preserve_local_defaults else None
            if local is not None:
                if not remote.device_model and local.device_model:
                    remote.device_model = local.device_model
                if not remote.system_version and local.system_version:
                    remote.system_version = local.system_version
                if not remote.app_version and local.app_version:
                    remote.app_version = local.app_version
                if remote.warmup_started_at is None and local.warmup_started_at is not None:
                    remote.warmup_started_at = local.warmup_started_at
                if remote.proxy is None and local.proxy:
                    remote.proxy = local.proxy
                if not remote.owner_name and local.owner_name:
                    remote.owner_name = local.owner_name
                if not remote.owner_consent and local.owner_consent:
                    remote.owner_consent = local.owner_consent
                    remote.consent_at = local.consent_at
                if not remote.note and local.note:
                    remote.note = local.note
                if remote.spambot_status == "unchecked" and local.spambot_status != "unchecked":
                    remote.spambot_status = local.spambot_status
                    remote.spambot_checked_at = local.spambot_checked_at
                    remote.spambot_note = local.spambot_note
            store.upsert_account(remote)
        return len(rows)
