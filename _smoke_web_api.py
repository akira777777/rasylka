"""Смоук веб-API: проверяет ключевые эндпоинты работающего сервера на :8081."""
import json
import os
import urllib.request

BASE = os.getenv("WEB_SMOKE_BASE", "http://127.0.0.1:8081")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        raw = r.read().decode("utf-8")
    try:
        return r.status, json.loads(raw)
    except json.JSONDecodeError:
        return r.status, raw


checks = []
status, body = get("/")
checks.append(("GET / (дашборд)", status == 200 and "Конвейер" in str(body)))

for path, key in (
    ("/api/status", "accountsCount"),
    ("/api/pipeline/candidates", "candidates"),
    ("/api/pipeline/registry", "accounts"),
    ("/api/pipeline/campaigns", "campaigns"),
    ("/api/pipeline/queue", "tasks"),
    ("/api/pipeline/results?limit=5", "events"),
    ("/api/orchestrator/stats", "total_chats_assigned"),
    ("/api/sessions/list", "sessions"),
):
    try:
        status, data = get(path)
        ok = status == 200 and (key in data if isinstance(data, dict) else True)
        checks.append((f"GET {path}", ok))
    except Exception as e:
        checks.append((f"GET {path}", f"ОШИБКА: {e}"))

failed = 0
for name, ok in checks:
    mark = "OK " if ok is True else "FAIL"
    if ok is not True:
        failed += 1
    print(f"[{mark}] {name}" + ("" if ok is True else f" -> {ok}"))
print(f"итого: {len(checks) - failed}/{len(checks)}")