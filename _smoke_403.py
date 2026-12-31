import urllib.request
import urllib.error

req = urllib.request.Request(
    "http://127.0.0.1:8081/api/broadcast/start",
    data=b"{}",
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    r = urllib.request.urlopen(req, timeout=10)
    print("status:", r.status, "- ПЛОХО: запуск прошёл без live-подтверждения")
except urllib.error.HTTPError as e:
    print("status:", e.code, "-", e.read().decode("utf-8")[:200])