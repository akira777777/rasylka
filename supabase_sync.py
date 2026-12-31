"""
Синхронизация реестра аккаунтов (AccountRecord) с Supabase (таблица tg_accounts).
Работает через PostgREST API без дополнительных зависимостей.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import List, Optional

from domain import AccountRecord


def _get_supabase_config() -> tuple[str, str]:
    url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    key = (os.getenv("SUPABASE_KEY") or "").strip()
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

    def upsert_account(self, acc: AccountRecord) -> None:
        """Сохраняет или обновляет AccountRecord в таблице tg_accounts."""
        row = {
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
        self._request(
            "POST",
            "/rest/v1/tg_accounts?on_conflict=session_name",
            payload=row,
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def fetch_accounts(self) -> List[AccountRecord]:
        """Загружает все аккаунты из таблицы tg_accounts."""
        rows = self._request("GET", "/rest/v1/tg_accounts?select=*")
        return [AccountRecord.from_dict(r) for r in rows] if isinstance(rows, list) else []

    def push_store_accounts(self, store) -> int:
        """Выгружает все AccountRecord из локального PipelineStore в Supabase."""
        accounts = store.list_accounts()
        for acc in accounts:
            self.upsert_account(acc)
        return len(accounts)

    def pull_to_store(self, store) -> int:
        """Загружает аккаунты из Supabase в локальный PipelineStore."""
        rows = self.fetch_accounts()
        for acc in rows:
            store.upsert_account(acc)
        return len(rows)
