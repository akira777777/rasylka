import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

BASE = os.getenv("WEB_SMOKE_BASE", "http://127.0.0.1:8081")
headers = {"Content-Type": "application/json"}
token = os.getenv("WEB_ADMIN_TOKEN", "").strip()
if token:
    headers["X-API-Key"] = token

req = urllib.request.Request(
    BASE + "/api/broadcast/start",
    data=b"{}",
    headers=headers,
    method="POST",
)
try:
    r = urllib.request.urlopen(req, timeout=10)
    print("status:", r.status, "- ПЛОХО: запуск прошёл без live-подтверждения")
    sys.exit(1)
except urllib.error.HTTPError as e:
    body = e.read().decode("utf-8")[:200]
    print("status:", e.code, "-", body)
    if e.code != 403:
        print(f"ПЛОХО: ожидался 403, получен {e.code}")
        sys.exit(1)
