import asyncio
import hmac
import logging
import math
import os
import re
import threading
import time
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).parent / ".env")

from flask import Flask, render_template, request, jsonify
from telethon.errors import UnauthorizedError

from config_loader import load_config, save_config
from account_manager import account_pool
from orchestrator import orchestrator

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("web_manager")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # 2 MB limit
_config_write_lock = threading.Lock()
_broadcast_lock = threading.Lock()
_master_action_lock = threading.Lock()
_pending_logins_lock = threading.Lock()
_pending_logins: dict[str, dict] = {}
_PENDING_LOGIN_TTL_SECONDS = 600
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@app.after_request
def _add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.errorhandler(404)
def _handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Не найдено"}), 404
    return err


@app.errorhandler(405)
def _handle_405(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Метод не поддерживается"}), 405
    return err


@app.errorhandler(413)
def _handle_413(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Слишком большой запрос"}), 413
    return err


@app.errorhandler(500)
def _handle_500(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Внутренняя ошибка сервера"}), 500
    return err

# Глобальное состояние веб-менеджера
_broadcast_thread = None
_broadcast_loop = None
_broadcast_stop_event = None


def check_auth_config(host: str = "127.0.0.1") -> None:
    """Проверяет WEB_ADMIN_TOKEN: предупреждает на localhost и отказывает на внешнем интерфейсе."""
    token = os.getenv("WEB_ADMIN_TOKEN", "").strip()
    if token:
        return
    normalized_host = (host or "127.0.0.1").strip().lower()
    if normalized_host not in _LOOPBACK_HOSTS:
        msg = (
            f"Отказ запуска: WEB_ADMIN_TOKEN не задан, но WEB_HOST={host!r} != 127.0.0.1. "
            "Задайте WEB_ADMIN_TOKEN в окружении или привяжите сервер к 127.0.0.1."
        )
        logger.critical(msg)
        raise RuntimeError(msg)
    logger.warning(
        "WEB_ADMIN_TOKEN не задан — API веб-панели открыто без авторизации (только localhost)."
    )


def _parse_int(value, field: str, *, min_value: int | None = None, max_value: int | None = None) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Параметр {field} должен быть целым числом.")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
        parsed = int(value.strip())
    else:
        raise ValueError(f"Параметр {field} должен быть целым числом.")
    if min_value is not None and parsed < min_value:
        raise ValueError(f"Параметр {field} должен быть не меньше {min_value}.")
    if max_value is not None and parsed > max_value:
        raise ValueError(f"Параметр {field} должен быть не больше {max_value}.")
    return parsed


def _parse_finite_float(value, field: str, *, min_value: float | None = None, strict_min: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Параметр {field} должен быть числом.")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Параметр {field} должен быть числом.") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"Параметр {field} должен быть конечным числом.")
    if min_value is not None:
        if (strict_min and parsed <= min_value) or (not strict_min and parsed < min_value):
            op = "больше" if strict_min else "не меньше"
            raise ValueError(f"Параметр {field} должен быть {op} {min_value}.")
    return parsed


def _parse_chat_ids_list(raw_ids) -> list[int]:
    if isinstance(raw_ids, str):
        raw_ids = [item.strip() for item in raw_ids.split(",") if item.strip()]
    if not isinstance(raw_ids, list):
        raise ValueError("chat_ids должен быть списком целых чисел.")
    parsed: list[int] = []
    for item in raw_ids:
        parsed.append(_parse_int(item, "chat_ids"))
    return parsed


def _validate_media_path(raw_path) -> Path:
    text = "./content/" if raw_path is None else raw_path
    if not isinstance(text, str) or not text.strip():
        raise ValueError("media_path должен быть непустой строкой.")
    root = Path.cwd().resolve()
    raw = Path(text.strip())
    if ".." in raw.parts:
        raise ValueError("Недопустимый media_path: переход вверх (..) запрещён.")
    resolved = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError("media_path должен находиться внутри каталога проекта.")
    if not resolved.is_dir():
        raise ValueError(f"Каталог media_path не найден: {text.strip()}")
    return resolved


def _validate_media_filename(media_filename, base_dir: Path | None = None) -> str | None:
    if media_filename is None:
        return None
    if not isinstance(media_filename, str):
        raise ValueError("media_filename должен быть строкой.")
    name = media_filename.strip()
    if not name:
        return None
    if name != Path(name).name or "/" in name or "\\" in name or ".." in Path(name).parts:
        raise ValueError("Недопустимый media_filename: запрещены пути и '..'.")
    content_dir = (Path("content") if base_dir is None else base_dir).resolve()
    candidate = (content_dir / name).resolve()
    if candidate.parent != content_dir:
        raise ValueError("media_filename должен находиться внутри каталога content/.")
    if not candidate.is_file():
        raise ValueError(f"Файл {name} не найден в каталоге content/.")
    return name


def _enrich_accounts_with_cooldowns(accounts_stats: list[dict]) -> list[dict]:
    """Добавляет cooldown_remaining (секунды) из orchestrator и PipelineStore."""
    now = time.time()
    orch_cooldowns = getattr(orchestrator, "account_cooldowns", None) or {}
    store = None
    try:
        from store import PipelineStore
        store = PipelineStore()
    except Exception:
        store = None

    enriched: list[dict] = []
    for item in accounts_stats:
        row = dict(item)
        session = row.get("session", "")
        remaining = 0.0
        if session:
            try:
                orch_until = float(orch_cooldowns.get(session, 0) or 0)
                remaining = max(remaining, orch_until - now)
            except (TypeError, ValueError):
                pass
            if store is not None:
                try:
                    store_until = float(store.get_pause("account", session) or 0)
                    remaining = max(remaining, store_until - now)
                except Exception:
                    pass
        row["cooldown_remaining"] = int(math.ceil(remaining)) if remaining > 0 else 0
        enriched.append(row)
    return enriched


def _consented_active_sessions() -> tuple[set[str], list[str]]:
    """Возвращает (допущенные по owner_consent активные сессии, пропущенные активные сессии)."""
    from store import PipelineStore
    store = PipelineStore()
    registry = {a.session_name: a for a in store.list_accounts()}
    allowed: set[str] = set()
    skipped: list[str] = []
    for acc in account_pool.accounts:
        if not getattr(acc, "is_active", False):
            continue
        rec = registry.get(acc.session_name)
        if rec is not None and rec.owner_consent and rec.is_active:
            allowed.add(acc.session_name)
        else:
            skipped.append(acc.session_name)
    return allowed, skipped


def _sessions_dir() -> Path:
    """Каталог .session файлов: config sessions_dir, иначе sessions/, иначе cwd (как discover_sessions)."""
    config = load_config()
    search_dir = Path(config.get("sessions_dir", "sessions"))
    if not search_dir.is_dir():
        search_dir = Path("sessions")
    if not search_dir.is_dir():
        search_dir = Path(".")
    return search_dir.resolve()


def _resolve_session_file(filename: str) -> Path:
    """
    Resolve a session filename under _sessions_dir().
    Accepts `name.session` or stem; rejects empty, wrong extension, path escape.
    """
    name = (filename or "").strip()
    if not name:
        raise ValueError("Не указано имя файла сессии")
    # Reject path components / escapes before joining under sessions dir
    if name != Path(name).name or "/" in name or "\\" in name:
        raise ValueError("Недопустимый путь к файлу сессии")
    path_name = Path(name)
    if path_name.suffix == ".session":
        final_name = path_name.name
    elif path_name.suffix == "":
        final_name = f"{path_name.name}.session"
    else:
        raise ValueError("Файл должен иметь расширение .session")
    if final_name in (".session",) or not final_name.endswith(".session"):
        raise ValueError("Недопустимое имя файла сессии")

    base = _sessions_dir()
    candidate = (base / final_name).resolve()
    if candidate.parent != base:
        raise ValueError("Недопустимый путь к файлу сессии")
    return candidate


def _init_account_pool():
    """Загружает .session файлы в пул аккаунтов при старте веб-приложения."""
    try:
        config = load_config()
        account_pool.discover_sessions(pattern=config.get("session_pattern", "*.session"))
        master = account_pool.get_master_account()
        if master:
            logger.info(f"Веб-приложение: загружено {len(account_pool.accounts)} аккаунтов, мастер={master.session_name}")
        else:
            logger.warning(f"Веб-приложение: загружено {len(account_pool.accounts)} аккаунтов, мастер не найден")
    except Exception as e:
        logger.error(f"Не удалось загрузить сессии при старте веб-приложения: {e}")


_init_account_pool()


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
        return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS
    except Exception:
        return False


def require_auth(f):
    """Защита API-эндпоинтов через WEB_ADMIN_TOKEN.

    Fail-closed при отсутствии токена для любых не-loopback клиентов
    (включая запросы через reverse proxy с X-Forwarded-For / X-Real-IP),
    а также блокировка кросс-доменных мутаций (CSRF) по заголовку Origin.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        expected = os.getenv("WEB_ADMIN_TOKEN", "").strip()
        if not expected:
            remote = (request.remote_addr or "").strip().lower()
            has_proxy_hdr = bool(
                request.headers.get("X-Forwarded-For") or request.headers.get("X-Real-IP")
            )
            if remote not in ("127.0.0.1", "::1") or has_proxy_hdr:
                return jsonify({"error": "Unauthorized: WEB_ADMIN_TOKEN is required"}), 401
            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                origin = (request.headers.get("Origin") or "").strip()
                if origin and not _is_loopback_origin(origin):
                    return jsonify({"error": "Forbidden: cross-origin request rejected"}), 403
            return f(*args, **kwargs)
        provided = (
            request.headers.get("X-API-Key", "").strip()
            or request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        if not provided or not hmac.compare_digest(provided, expected):
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated


def _run_broadcast_async(message, media_path, media_filename, stop_event, interval_hours, stealth_mode, pause_between_messages):
    """Запускает цикл рассылки через AccountOrchestrator в отдельном потоке."""
    global _broadcast_loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _broadcast_loop = loop

    try:
        from main import load_sessions_into_pool

        config = load_config()
        load_sessions_into_pool(config)

        chat_ids = config.get("chat_ids", [])
        if not chat_ids:
            logger.error("Нет chat_ids для рассылки")
            return

        loop.run_until_complete(_broadcast_cycle(
            chat_ids, message, media_path, media_filename,
            stop_event, interval_hours, stealth_mode, pause_between_messages
        ))
    except Exception as e:
        logger.exception("Ошибка в потоке рассылки: %s", e)
    finally:
        loop.close()
        _broadcast_loop = None


async def _broadcast_cycle(chat_ids, message, media_path, media_filename, stop_event,
                           interval_hours, stealth_mode, pause_between_messages):
    """Основной цикл рассылки с использованием AccountOrchestrator."""
    import random
    from store import PipelineStore
    _halt_store = PipelineStore()
    config = load_config()
    max_retries = int(config.get("max_retries", 3))
    while not stop_event.is_set():
        # Аварийная остановка блокирует новые запросы на старой точке входа
        if _halt_store.is_halted():
            logger.warning("Аварийная остановка (HALT) — цикл рассылки остановлен")
            break
        logger.info("Начинаем цикл рассылки (%d чатов)...", len(chat_ids))
        ok_count = 0
        jitter_s = int(config.get("anti_ban", {}).get("random_jitter_seconds", 45))
        for idx, chat_id in enumerate(chat_ids):
            if stop_event.is_set():
                break
            success = await orchestrator.send_to_chat(
                chat_id, message,
                media_path=media_path,
                media_filename=media_filename,
                max_retries=max_retries,
            )
            if success:
                ok_count += 1
            # stealth-пауза между чатами (кроме последнего)
            if idx + 1 < len(chat_ids) and not stop_event.is_set():
                pause = float(pause_between_messages)
                if pause > 0:
                    delay = (
                        max(1.0, pause + random.uniform(-jitter_s, jitter_s))
                        if stealth_mode
                        else pause
                    )
                    slept_msg = 0.0
                    while slept_msg < delay and not stop_event.is_set():
                        chunk = min(5.0, delay - slept_msg)
                        await asyncio.sleep(chunk)
                        slept_msg += chunk

        logger.info("Цикл завершён: успешно %d из %d.", ok_count, len(chat_ids))

        if stop_event.is_set():
            break

        wait_seconds = interval_hours * 3600
        if stealth_mode:
            cycle_jitter = max(60, jitter_s)
            wait_seconds = max(60, wait_seconds + random.randint(-cycle_jitter, cycle_jitter * 2))

        logger.info("Следующая рассылка через %.1f минут...", wait_seconds / 60)

        slept = 0
        step = 5
        while slept < wait_seconds and not stop_event.is_set():
            await asyncio.sleep(min(step, wait_seconds - slept))
            slept += step

    try:
        await orchestrator.disconnect_all()
    except Exception:
        pass


def get_bot_status():
    """Возвращает детальный статус бота, включая PID и аккаунты."""
    is_running = False
    pid = None

    # 1. Проверка PID файла
    if os.path.exists("bot_running.pid"):
        try:
            with open("bot_running.pid", "r", encoding="utf-8") as f:
                pid = int(f.read().strip())
            import psutil
            is_running = psutil.pid_exists(pid)
        except Exception:
            is_running = False
            pid = None

    # 2. Также считаем запущенным, если наш веб-поток рассылки активен
    if _broadcast_thread is not None and _broadcast_thread.is_alive():
        is_running = True

    # 3. Статистика аккаунтов (Telethon sessions) + остаток паузы
    accounts_stats = _enrich_accounts_with_cooldowns(account_pool.get_stats())
    active_accounts = [a for a in accounts_stats if a.get("is_active")]
    master_account = next((a for a in accounts_stats if a.get("is_master")), None)

    return {
        "isRunning": is_running,
        "pid": pid,
        "accountsCount": len(accounts_stats),
        "activeAccountsCount": len(active_accounts),
        "masterAccount": master_account["session"] if master_account else None,
        "accounts": accounts_stats,
    }


@app.route("/")
def index():
    """Serves the main management dashboard."""
    return render_template("dashboard.html")


@app.route("/api/health", methods=["GET"])
def health_check():
    """Лёгкая проверка доступности веб-сервера без авторизации."""
    return jsonify({"status": "ok"}), 200


@app.route("/api/status", methods=["GET"])
@require_auth
def get_status():
    """Returns current bot status (running, token count, etc.)."""
    try:
        return jsonify(get_bot_status())
    except Exception as e:
        logger.exception("Ошибка получения статуса")
        return jsonify({"error": str(e)}), 500


@app.route("/api/config", methods=["GET"])
@require_auth
def get_config():
    """Returns current configuration."""
    try:
        config = load_config()
        return jsonify(config)
    except Exception as e:
        logger.exception("Ошибка получения конфига")
        return jsonify({"error": str(e)}), 500


@app.route("/api/trigger_broadcast", methods=["POST"])
@require_auth
def trigger_broadcast():
    """
    Ручной запуск рассылки.
    Настоящий запуск выполняется через main.py; здесь просто ставим флаг/записываем запрос.
    """
    try:
        config = load_config()
        chat_ids = config.get("chat_ids", [])
        if not chat_ids:
            return jsonify({"error": "Нет настроенных chat_ids в config.json"}), 400
        return jsonify({
            "message": "Запуск рассылки возможен только через main.py. Запустите: python main.py",
            "chatsCount": len(chat_ids),
        }), 200
    except Exception as e:
        logger.exception("Ошибка при триггере рассылки")
        return jsonify({"error": str(e)}), 500


def _validate_config_update(data):
    editable_fields = {
        "main_message", "media_filename", "chat_ids", "interval_hours",
        "pause_between_messages", "stealth_mode",
    }
    if not isinstance(data, dict) or not data:
        raise ValueError("Передайте настройки в виде непустого JSON-объекта.")
    if data.keys() - editable_fields:
        raise ValueError("Запрос содержит поля, которые нельзя изменить из веб-панели.")

    if "main_message" in data and not isinstance(data["main_message"], str):
        raise ValueError("Сообщение должно быть текстом.")
    if "media_filename" in data:
        raw_media = data["media_filename"]
        if raw_media is not None:
            if not isinstance(raw_media, str):
                raise ValueError("Имя медиафайла должно быть текстом.")
            if raw_media.strip():
                _validate_media_filename(raw_media)
    if "stealth_mode" in data and not isinstance(data["stealth_mode"], bool):
        raise ValueError("Значение переключателя должно быть true или false.")

    for field in ("interval_hours", "pause_between_messages"):
        if field not in data:
            continue
        value = data[field]
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("Интервал и пауза должны быть числами.")
        if value < 0 or (field == "interval_hours" and value == 0):
            raise ValueError("Интервал должен быть больше нуля, а пауза может быть нулевой.")

    if "chat_ids" in data:
        raw_ids = data["chat_ids"]
        if isinstance(raw_ids, str):
            raw_ids = [item.strip() for item in raw_ids.split(",") if item.strip()]
        if not isinstance(raw_ids, list) or not all(
            type(item) is int or (isinstance(item, str) and re.fullmatch(r"[+-]?[0-9]+", item.strip()))
            for item in raw_ids
        ):
            raise ValueError("ID чатов должны быть целыми числами.")
        data["chat_ids"] = [int(item) for item in raw_ids]
    return data


@app.route("/api/config", methods=["POST"])
@require_auth
def save_config_api():
    """Сохраняет изменённые поля конфигурации из веб-интерфейса."""
    try:
        update = _validate_config_update(request.get_json(silent=True))
    except (ValueError, OverflowError) as e:
        return jsonify({"error": str(e)}), 400

    try:
        with _config_write_lock:
            config = load_config(strict=True)
            if not isinstance(config, dict):
                raise ValueError("Файл конфигурации должен содержать JSON-объект.")
            config.update(update)
            if not save_config(config):
                return jsonify({"error": "Не удалось записать файл настроек."}), 500
        logger.info("Конфигурация сохранена через веб-интерфейс")
        return jsonify({"message": "Конфигурация сохранена успешно."}), 200
    except (OSError, ValueError):
        logger.exception("Ошибка сохранения конфига")
        return jsonify({"error": "Не удалось прочитать текущие настройки."}), 500


@app.route("/api/broadcast/start", methods=["POST"])
@require_auth
def start_broadcast():
    """Запускает цикл рассылки в фоновом потоке."""
    global _broadcast_thread, _broadcast_stop_event

    with _broadcast_lock:
        if _broadcast_thread is not None and _broadcast_thread.is_alive():
            return jsonify({"message": "Рассылка уже запущена."}), 400

        data = request.get_json(silent=True) or {}

        # Реальная отправка — только по явной команде оператора (live=true + BROADCAST_LIVE=1)
        from guards import check_global
        from store import PipelineStore
        store = PipelineStore()
        guard = check_global(store)
        if not guard.ok:
            return jsonify({"error": f"Отправка заблокирована: {guard.reason}"}), 403
        if not data.get("live") or os.getenv("BROADCAST_LIVE", "").strip() != "1":
            return jsonify({
                "error": "Реальная отправка выключена (dry-run по умолчанию). "
                         "Установите BROADCAST_LIVE=1 в окружении и передайте live=true — "
                         "это отдельная команда оператора."
            }), 403

        config = load_config()
        raw_message = data.get("message")
        message = config.get("main_message", "") if raw_message is None else raw_message
        if not isinstance(message, str):
            return jsonify({"error": "message должен быть строкой."}), 400
        try:
            interval_hours = _parse_finite_float(
                data.get("interval_hours", config.get("interval_hours", 4)),
                "interval_hours",
                min_value=0.0,
                strict_min=True,
            )
            pause_between_messages = _parse_finite_float(
                data.get("pause_between_messages", config.get("pause_between_messages", 60.0)),
                "pause_between_messages",
                min_value=0.0,
                strict_min=False,
            )
            media_path_obj = _validate_media_path(data.get("media_path"))
            raw_media_filename = data.get("media_filename") if "media_filename" in data else config.get("media_filename")
            media_filename = _validate_media_filename(raw_media_filename, base_dir=media_path_obj)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        media_path = str(media_path_obj)
        stealth_mode = bool(data.get("stealth_mode", config.get("stealth_mode", True)))

        chat_ids = config.get("chat_ids", [])
        if not chat_ids:
            return jsonify({"error": "Нет настроенных chat_ids в config.json"}), 400

        _broadcast_stop_event = threading.Event()
        _broadcast_thread = threading.Thread(
            target=_run_broadcast_async,
            args=(message, media_path, media_filename, _broadcast_stop_event,
                  interval_hours, stealth_mode, pause_between_messages),
            daemon=True,
        )
        _broadcast_thread.start()

    logger.info("Рассылка запущена через веб-интерфейс")
    return jsonify({
        "message": "Рассылка запущена.",
        "chatsCount": len(chat_ids),
        "intervalHours": interval_hours,
    }), 200


@app.route("/api/broadcast/stop", methods=["POST"])
@require_auth
def stop_broadcast():
    """Останавливает цикл рассылки."""
    global _broadcast_stop_event, _broadcast_thread

    with _broadcast_lock:
        if _broadcast_stop_event is None or (
            _broadcast_thread is not None and not _broadcast_thread.is_alive()
        ):
            return jsonify({"message": "Рассылка не запущена."}), 400
        _broadcast_stop_event.set()
    logger.info("Запрошена остановка рассылки через веб-интерфейс")
    return jsonify({"message": "Остановка рассылки запрошена."}), 200


@app.route("/api/accounts", methods=["GET"])
@require_auth
def get_accounts():
    """Возвращает статистику по всем аккаунтам в пуле (с остатком паузы)."""
    try:
        return jsonify({"accounts": _enrich_accounts_with_cooldowns(account_pool.get_stats())}), 200
    except Exception as e:
        logger.exception("Ошибка получения аккаунтов")
        return jsonify({"error": str(e)}), 500


@app.route("/api/accounts/remove", methods=["POST"])
@require_auth
def remove_account():
    """Удаляет аккаунт из пула (не удаляя .session файл с диска)."""
    data = request.get_json(silent=True) or {}
    session_name = (data.get("session_name") or "").strip()
    if not session_name:
        return jsonify({"error": "Не указан session_name"}), 400
    try:
        removed = account_pool.remove_account(session_name)
        if not removed:
            return jsonify({"error": f"Аккаунт {session_name} не найден в пуле"}), 404
        if orchestrator is not None and hasattr(orchestrator, "clear_cooldown"):
            orchestrator.clear_cooldown(session_name)
        return jsonify({"message": f"Аккаунт {session_name} удалён из пула."}), 200
    except Exception as e:
        logger.exception("Ошибка удаления аккаунта из пула")
        return jsonify({"error": str(e)}), 500


@app.route("/api/accounts/reset", methods=["POST"])
@require_auth
def reset_accounts():
    """Сбрасывает указанный аккаунт или все аккаунты (только при явном all=true)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Передайте JSON с session_name или all: true."}), 400
    session_name = (data.get("session_name") or "").strip() if isinstance(data.get("session_name"), str) else ""
    try:
        if session_name:
            account_pool.reset_account(session_name)
            orchestrator.clear_cooldown(session_name)
            return jsonify({"message": f"Аккаунт {session_name} сброшен."}), 200
        elif data.get("all") is True:
            for acc in account_pool.accounts:
                acc.is_active = True
                acc.failure_count = 0
                acc.banned_in_chats.clear()
                orchestrator.clear_cooldown(acc.session_name)
            account_pool._persist_state()
            return jsonify({"message": "Все аккаунты сброшены."}), 200
        else:
            return jsonify({"error": "Укажите session_name или передайте {\"all\": true} для сброса всех аккаунтов."}), 400
    except Exception as e:
        logger.exception("Ошибка сброса аккаунтов")
        return jsonify({"error": str(e)}), 500


def _read_log_tail(log_file: str, lines: int, max_bytes: int = 2 * 1024 * 1024) -> list[str]:
    """Читает последние lines строк из файла с конца без загрузки всего файла в память."""
    with open(log_file, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        read_len = min(size, max_bytes)
        f.seek(size - read_len, os.SEEK_SET)
        chunk = f.read(read_len)
    if size > read_len:
        # Отбрасываем потенциально неполную первую строку при чтении из середины
        nl = chunk.find(b"\n")
        if nl != -1:
            chunk = chunk[nl + 1:]
    text = chunk.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return text.splitlines(keepends=True)[-lines:]


@app.route("/api/logs", methods=["GET"])
@require_auth
def get_logs():
    """Возвращает последние строки из лог-файла."""
    try:
        lines = _parse_int(request.args.get("lines", "50"), "lines", min_value=1, max_value=1000)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    try:
        log_file = "broadcast_bot.log"
        if not os.path.exists(log_file):
            return jsonify({"logs": []}), 200
        return jsonify({"logs": _read_log_tail(log_file, lines)}), 200
    except Exception as e:
        logger.exception("Ошибка чтения логов")
        return jsonify({"error": str(e)}), 500


@app.route("/api/orchestrator/stats", methods=["GET"])
@require_auth
def orchestrator_stats():
    """Статистика AccountOrchestrator."""
    try:
        return jsonify(orchestrator.get_stats()), 200
    except Exception as e:
        logger.exception("Ошибка получения статистики оркестратора")
        return jsonify({"error": str(e)}), 500


@app.route("/api/discover/serbian", methods=["POST"])
@require_auth
def discover_serbian_chats():
    """Запуск поиска сербских чатов (Белград / Нови-Сад) и сохранение кандидатов в data/candidates.json.
    Опционально присоединяет аккаунты с owner_consent к найденным чатам (join_accounts=true)."""
    from guards import check_global
    from store import PipelineStore

    guard = check_global(PipelineStore())
    if not guard.ok:
        return jsonify({"error": f"Поиск заблокирован: {guard.reason}"}), 403

    data = request.get_json(silent=True) or {}
    try:
        limit_per_keyword = _parse_int(data.get("limit_per_keyword", 8), "limit_per_keyword", min_value=1, max_value=50)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    join_accounts = bool(data.get("join_accounts", False))

    allowed_sessions: set[str] | None = None
    skipped_sessions: list[str] = []
    if join_accounts:
        allowed_sessions, skipped_sessions = _consented_active_sessions()
        if not allowed_sessions:
            return jsonify({
                "error": "Вступление заблокировано: нет активных аккаунтов с согласием владельца (owner_consent)."
            }), 403

    async def run():
        from serbian_discovery import SerbianDiscovery
        discovery = SerbianDiscovery()
        try:
            await discovery.connect()
            chats = await discovery.discover_all(limit_per_keyword=limit_per_keyword)
            added = await discovery.save_as_candidates(chats)
            join_results = {}
            if join_accounts and chats:
                join_results = await discovery.join_all_accounts_to_chats(
                    chats, allowed_sessions=allowed_sessions
                )
            return chats, added, join_results
        finally:
            await discovery.disconnect()

    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        chats, added, join_results = loop.run_until_complete(run())
        return jsonify({
            "message": (f"Поиск завершён. Найдено {len(chats)}, новых кандидатов: {added}. "
                        "Кандидаты сохранены в data/candidates.json и не получают сообщений без утверждённой кампании."),
            "found": len(chats),
            "added": added,
            "joined": join_results,
            "skipped_without_consent": skipped_sessions,
            "chats": chats[:50],
        }), 200
    except Exception as e:
        logger.exception("Ошибка поиска сербских чатов")
        return jsonify({"error": str(e)}), 500
    finally:
        asyncio.set_event_loop(None)
        loop.close()


@app.route("/api/accounts/join_chats", methods=["POST"])
@require_auth
def accounts_join_chats():
    """Заставляет активные аккаунты с owner_consent вступить в указанные чаты (по username или ID)."""
    from guards import check_global
    from store import PipelineStore

    guard = check_global(PipelineStore())
    if not guard.ok:
        return jsonify({"error": f"Вступление заблокировано: {guard.reason}"}), 403

    data = request.get_json(silent=True) or {}
    chat_identifiers = data.get("chat_ids", [])
    if not isinstance(chat_identifiers, list) or not chat_identifiers:
        return jsonify({"error": "Не указаны chat_ids"}), 400

    allowed_sessions, skipped_sessions = _consented_active_sessions()
    if not allowed_sessions:
        return jsonify({
            "error": "Вступление заблокировано: нет активных аккаунтов с согласием владельца (owner_consent)."
        }), 403

    async def run():
        from account_manager import account_pool
        return await account_pool.join_all_chats(chat_identifiers, allowed_sessions=allowed_sessions)

    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        results = loop.run_until_complete(run())
        return jsonify({
            "message": f"Обработано {len(results)} попыток вступления.",
            "results": results,
            "skipped_without_consent": skipped_sessions,
        }), 200
    except Exception as e:
        logger.exception("Ошибка вступления аккаунтов в чаты")
        return jsonify({"error": str(e)}), 500
    finally:
        asyncio.set_event_loop(None)
        loop.close()


# ------------------------------------------------------------------
# Мастер-аккаунт: управление членством (не рассылает, только добавляет)
# ------------------------------------------------------------------
class MasterSessionUnavailable(RuntimeError):
    pass


def _run_master_action(operation, *args):
    async def run():
        master = account_pool.get_master_account()
        if master is None:
            raise MasterSessionUnavailable("Мастер-аккаунт не найден в пуле.")
        try:
            await master.connect()
            try:
                if await master.client.get_me() is None:
                    raise MasterSessionUnavailable("Сессия мастер-аккаунта не авторизована в Telegram.")
                return await operation(*args)
            finally:
                await master.disconnect()
        except UnauthorizedError as error:
            raise MasterSessionUnavailable("Сессия мастер-аккаунта не авторизована в Telegram.") from error

    with _master_action_lock:
        return asyncio.run(run())


@app.route("/api/master/join_chats", methods=["POST"])
@require_auth
def master_join_chats():
    """Мастер вступает во все настроенные chat_ids (членство без рассылки)."""
    config = load_config()
    chat_ids = config.get("chat_ids", [])
    if not chat_ids:
        return jsonify({"error": "Не настроены chat_ids в config.json"}), 400

    try:
        results = _run_master_action(orchestrator.master_join_all_configured_chats, chat_ids)
        ok_count = sum(1 for v in results.values() if v)
        return jsonify({
            "message": f"Мастер вступил в {ok_count} из {len(results)} чатов.",
            "ok": bool(results) and ok_count == len(results),
            "results": results,
        }), 200
    except MasterSessionUnavailable as e:
        logger.warning("Вступление мастера остановлено: %s", e)
        return jsonify({"error": str(e)}), 409
    except Exception as e:
        logger.exception("Ошибка вступления мастера в чаты")
        return jsonify({"error": str(e)}), 500


@app.route("/api/master/invite_workers", methods=["POST"])
@require_auth
def master_invite_workers():
    """Мастер добавляет все рабочие аккаунты в указанный чат.
    chat_id может быть числовым ID, username (@username), t.me ссылкой или invite ссылкой."""
    data = request.get_json(silent=True) or {}
    chat_identifier = data.get("chat_id")
    if chat_identifier is None or str(chat_identifier).strip() == "":
        return jsonify({"error": "Не указан chat_id"}), 400

    try:
        # Ранняя проверка: один ID/@username (не список через пробел/таб)
        orchestrator._normalize_chat_identifier(chat_identifier)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    try:
        results = _run_master_action(orchestrator.master_invite_all_workers_to_chat, chat_identifier)
        ok_count = sum(1 for v in results.values() if v)
        return jsonify({
            "message": f"Мастер пригласил {ok_count} из {len(results)} рабочих аккаунтов в чат {chat_identifier}.",
            "ok": bool(results) and ok_count == len(results),
            "results": results,
        }), 200
    except MasterSessionUnavailable as e:
        logger.warning("Приглашение мастером остановлено: %s", e)
        return jsonify({"error": str(e)}), 409
    except Exception as e:
        logger.exception("Ошибка приглашения рабочих аккаунтов мастером")
        return jsonify({"error": str(e)}), 500


@app.route("/api/master/stats", methods=["GET"])
@require_auth
def master_stats():
    """Статистика мастера и рабочих аккаунтов."""
    master = account_pool.get_master_account()
    workers = [a for a in account_pool.accounts if a.is_active and not a.is_master]
    return jsonify({
        "master": {
            "session": master.session_name if master else None,
            "name": master.name if master else None,
            "is_master": master.is_master if master else None,
        } if master else None,
        "workers_count": len(workers),
        "workers": account_pool.get_stats(),
    }), 200


# ------------------------------------------------------------------
# Управление .session файлами
# ------------------------------------------------------------------
@app.route("/api/sessions/list", methods=["GET"])
@require_auth
def list_sessions():
    """Список .session файлов в sessions/ (вне Git) с меткой, добавлены ли в пул."""
    try:
        sessions_dir = _sessions_dir()
        session_files = [sf for sf in sessions_dir.glob("*.session")]
        pool_sessions = {acc.session_name for acc in account_pool.accounts}
        sessions = []
        for sf in session_files:
            stat = sf.stat()
            sessions.append({
                "filename": sf.name,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "in_pool": sf.stem in pool_sessions,
            })
        return jsonify({"sessions": sessions}), 200
    except Exception as e:
        logger.exception("Ошибка получения списка сессий")
        return jsonify({"error": str(e)}), 500


@app.route("/api/sessions/add", methods=["POST"])
@require_auth
def add_session_to_pool():
    """Добавляет существующий .session файл в пул аккаунтов."""
    data = request.get_json(silent=True) or {}
    filename = data.get("filename", "").strip()
    try:
        resolved = _resolve_session_file(filename)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not resolved.exists():
        return jsonify({"error": f"Файл {resolved.name} не найден"}), 404

    session_name = resolved.stem
    config = load_config()
    daily_limit = int(config.get("anti_ban", {}).get("daily_limit_per_account", 30))
    master_session = config.get("master_session", "tg_session")
    is_master = (session_name == master_session)

    # Проверяем, не в пуле ли уже
    for acc in account_pool.accounts:
        if acc.session_name == session_name:
            return jsonify({"message": f"Сессия {session_name} уже в пуле"}), 200

    account_pool.add_account(
        session_name=session_name,
        session_file=str(resolved),
        name=session_name,
        daily_limit=daily_limit,
        is_master=is_master,
    )
    return jsonify({"message": f"Сессия {session_name} добавлена в пул"}), 200


@app.route("/api/sessions/delete", methods=["POST"])
@require_auth
def delete_session():
    """Удаляет .session файл (только если не в пуле)."""
    data = request.get_json(silent=True) or {}
    filename = data.get("filename", "").strip()
    try:
        resolved = _resolve_session_file(filename)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    session_name = resolved.stem
    # Проверяем, не в пуле ли
    for acc in account_pool.accounts:
        if acc.session_name == session_name:
            return jsonify({"error": f"Сначала удалите сессию {session_name} из пула (POST /api/accounts/remove с session_name)"}), 400

    try:
        resolved.unlink()
        return jsonify({"message": f"Файл сессии {resolved.name} удалён"}), 200
    except FileNotFoundError:
        return jsonify({"error": "Файл не найден"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _cleanup_expired_pending_logins() -> None:
    now = time.time()
    expired = [k for k, v in _pending_logins.items() if now - v.get("created_at", 0) > _PENDING_LOGIN_TTL_SECONDS]
    for k in expired:
        _pending_logins.pop(k, None)


def _validate_new_session_name(raw_name: str) -> Path:
    name = (raw_name or "").strip()
    if not name:
        raise ValueError("Не указано имя сессии")
    if not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Имя сессии: только буквы, цифры, _ и -")
    return _resolve_session_file(name)


def _get_telethon_creds() -> tuple[int, str]:
    raw_id = (os.getenv("TELETHON_API_ID") or os.getenv("API_ID") or "").strip()
    api_hash = (os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH") or "").strip()
    if not raw_id or not api_hash:
        raise ValueError("TELETHON_API_ID / TELETHON_API_HASH не заданы в окружении")
    try:
        api_id = int(raw_id)
    except ValueError as exc:
        raise ValueError("TELETHON_API_ID должен быть целым числом") from exc
    return api_id, api_hash


@app.route("/api/sessions/create", methods=["POST"])
@require_auth
def create_session():
    """Шаг 1 пошаговой авторизации Telethon: запрос кода подтверждения.

    Без поля phone возвращает инструкцию использовать пошаговый flow или CLI scripts/login.py.
    """
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    try:
        resolved = _validate_new_session_name(name)
        if not phone:
            return jsonify({
                "error": (
                    "Укажите номер телефона (phone) для пошагового входа через панель "
                    f"или запустите в терминале: python scripts/login.py {name} <phone>"
                )
            }), 400
        if not re.fullmatch(r"\+?[0-9]{7,15}", phone.replace(" ", "").replace("-", "")):
            return jsonify({"error": "Некорректный формат номера телефона (например, +381601234567)."}), 400
        phone = phone.replace(" ", "").replace("-", "")
        if resolved.exists():
            return jsonify({"error": f"Файл {resolved.name} уже существует"}), 400
        api_id, api_hash = _get_telethon_creds()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    session_path = str(resolved.with_suffix(""))

    async def _send_code():
        from telethon import TelegramClient
        client = TelegramClient(session_path, api_id, api_hash)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
            return sent.phone_code_hash
        finally:
            await client.disconnect()

    try:
        phone_code_hash = asyncio.run(_send_code())
    except Exception as e:
        logger.exception("Ошибка запроса кода для сессии %s", name)
        return jsonify({"error": f"Не удалось отправить код: {e}"}), 500

    with _pending_logins_lock:
        _cleanup_expired_pending_logins()
        _pending_logins[name] = {
            "phone": phone,
            "phone_code_hash": phone_code_hash,
            "session_path": session_path,
            "created_at": time.time(),
            "code_verified": False,
        }

    return jsonify({
        "ok": True,
        "step": "verify_code",
        "name": name,
        "message": f"Код подтверждения отправлен на {phone}. Введите код (и пароль 2FA, если включён).",
    }), 200


_MAX_LOGIN_VERIFY_ATTEMPTS = 5


def _cleanup_partial_session_file(session_path: str) -> None:
    try:
        session_file = Path(session_path + ".session")
        if session_file.exists():
            session_file.unlink()
    except OSError:
        pass


@app.route("/api/sessions/login/verify", methods=["POST"])
@require_auth
def verify_session_login():
    """Шаг 2 пошаговой авторизации Telethon: подтверждение кода и (при необходимости) 2FA."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    code = (data.get("code") or "").strip()
    password = data.get("password") or ""
    if not name:
        return jsonify({"error": "Не указано имя сессии"}), 400

    with _pending_logins_lock:
        _cleanup_expired_pending_logins()
        entry = _pending_logins.get(name)
        if not entry:
            return jsonify({"error": "Сеанс входа не найден или истёк. Запросите код заново."}), 404
        if entry.get("in_progress"):
            return jsonify({"error": "Проверка кода уже выполняется."}), 409
        if not code and not (entry.get("code_verified") and password):
            return jsonify({"error": "Введите код подтверждения из Telegram."}), 400
        entry["in_progress"] = True
        pending = dict(entry)

    try:
        api_id, api_hash = _get_telethon_creds()
    except ValueError as e:
        with _pending_logins_lock:
            if name in _pending_logins:
                _pending_logins[name]["in_progress"] = False
        return jsonify({"error": str(e)}), 400

    async def _finish_login():
        from telethon import TelegramClient
        from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError
        client = TelegramClient(pending["session_path"], api_id, api_hash)
        try:
            await client.connect()
            if not pending.get("code_verified"):
                try:
                    await client.sign_in(
                        phone=pending["phone"],
                        code=code,
                        phone_code_hash=pending["phone_code_hash"],
                    )
                except SessionPasswordNeededError:
                    if not password:
                        return {"needs_password": True}
                    await client.sign_in(password=password)
                except PhoneCodeInvalidError as exc:
                    raise ValueError("Неверный код подтверждения.") from exc
                except PhoneCodeExpiredError as exc:
                    raise ValueError("Код подтверждения истёк. Запросите новый код.") from exc
            else:
                await client.sign_in(password=password)
            me = await client.get_me()
            return {
                "needs_password": False,
                "user_id": getattr(me, "id", None),
                "username": getattr(me, "username", None) or "",
            }
        finally:
            await client.disconnect()

    try:
        result = asyncio.run(_finish_login())
    except ValueError as e:
        locked_out = False
        with _pending_logins_lock:
            cur = _pending_logins.get(name)
            if cur is not None:
                cur["in_progress"] = False
                cur["attempts"] = int(cur.get("attempts", 0)) + 1
                if cur["attempts"] >= _MAX_LOGIN_VERIFY_ATTEMPTS:
                    _pending_logins.pop(name, None)
                    locked_out = True
        if locked_out:
            _cleanup_partial_session_file(pending["session_path"])
            return jsonify({"error": "Превышено число попыток. Запросите новый код."}), 429
        return jsonify({"error": str(e)}), 400
    except Exception:
        logger.exception("Ошибка подтверждения входа для сессии %s", name)
        with _pending_logins_lock:
            cur = _pending_logins.get(name)
            if cur is not None:
                cur["in_progress"] = False
                cur["attempts"] = int(cur.get("attempts", 0)) + 1
                if cur["attempts"] >= _MAX_LOGIN_VERIFY_ATTEMPTS:
                    _pending_logins.pop(name, None)
                    _cleanup_partial_session_file(pending["session_path"])
                    return jsonify({"error": "Превышено число попыток. Запросите новый код."}), 429
        return jsonify({"error": "Ошибка авторизации. Проверьте данные и логи сервера."}), 500

    if result.get("needs_password"):
        with _pending_logins_lock:
            if name in _pending_logins:
                _pending_logins[name]["code_verified"] = True
                _pending_logins[name]["in_progress"] = False
        return jsonify({
            "ok": False,
            "needs_password": True,
            "message": "Требуется пароль двухфакторной аутентификации (2FA).",
        }), 200

    with _pending_logins_lock:
        _pending_logins.pop(name, None)

    return jsonify({
        "ok": True,
        "message": f"Сессия {name} авторизована (ID: {result.get('user_id')}).",
        "user_id": result.get("user_id"),
        "username": result.get("username"),
    }), 200


@app.route("/api/sessions/login/cancel", methods=["POST"])
@require_auth
def cancel_session_login():
    """Отменяет незавершённую пошаговую авторизацию сессии."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    with _pending_logins_lock:
        entry = _pending_logins.get(name)
        if entry and entry.get("in_progress"):
            return jsonify({"error": "Нельзя отменить вход во время проверки кода."}), 409
        pending = _pending_logins.pop(name, None)
    if pending:
        _cleanup_partial_session_file(pending["session_path"])
    return jsonify({"message": "Вход отменён."}), 200


# ----------------------------------------------------------------------
# Конвейер: кампании и очередь
# ----------------------------------------------------------------------
@app.route("/api/pipeline/campaigns", methods=["GET"])
@require_auth
def pipeline_campaigns():
    from store import PipelineStore
    camps = PipelineStore().list_campaigns()
    return jsonify({"campaigns": [c.to_dict() for c in camps]}), 200


@app.route("/api/pipeline/campaigns", methods=["POST"])
@require_auth
def pipeline_campaign_create():
    from domain import Campaign
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Нужны title и chat_ids"}), 400
    title = title.strip()
    text = data.get("text", "")
    if not isinstance(text, str):
        return jsonify({"error": "text должен быть строкой"}), 400
    try:
        chat_ids = _parse_chat_ids_list(data.get("chat_ids", []))
        media_filename = _validate_media_filename(data.get("media_filename"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not chat_ids:
        return jsonify({"error": "Нужны title и chat_ids"}), 400
    raw_assignments = data.get("assignments") or {}
    if not isinstance(raw_assignments, dict):
        return jsonify({"error": "assignments должен быть объектом"}), 400
    camp = Campaign(
        title=title,
        text=text,
        chat_ids=chat_ids,
        assignments={str(k): str(v).strip() for k, v in raw_assignments.items() if str(v).strip()},
        media_filename=media_filename,
    )
    PipelineStore().save_campaign(camp)
    return jsonify({"campaign": camp.to_dict()}), 200


@app.route("/api/pipeline/campaigns/<campaign_id>/approve", methods=["POST"])
@require_auth
def pipeline_campaign_approve(campaign_id):
    from pipeline import approve_campaign
    from store import PipelineStore
    camp = approve_campaign(PipelineStore(), campaign_id)
    if camp is None:
        return jsonify({"error": "Кампания не найдена"}), 404
    return jsonify({"campaign": camp.to_dict()}), 200


@app.route("/api/pipeline/campaigns/<campaign_id>", methods=["PATCH"])
@require_auth
def pipeline_campaign_update(campaign_id):
    """Изменение утверждённой кампании — возвращает её на повторное утверждение."""
    from pipeline import update_campaign_fields
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    allowed = {"title", "text", "chat_ids", "assignments", "media_filename"}
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        return jsonify({"error": "Нет допустимых полей для изменения"}), 400
    try:
        if "title" in fields and (not isinstance(fields["title"], str) or not fields["title"].strip()):
            raise ValueError("title должен быть непустой строкой")
        if "title" in fields:
            fields["title"] = fields["title"].strip()
        if "text" in fields and not isinstance(fields["text"], str):
            raise ValueError("text должен быть строкой")
        if "chat_ids" in fields:
            fields["chat_ids"] = _parse_chat_ids_list(fields["chat_ids"])
            if not fields["chat_ids"]:
                raise ValueError("chat_ids не может быть пустым")
        if "assignments" in fields:
            if not isinstance(fields["assignments"], dict):
                raise ValueError("assignments должен быть объектом")
            fields["assignments"] = {
                str(k): str(v).strip() for k, v in fields["assignments"].items() if str(v).strip()
            }
        if "media_filename" in fields:
            fields["media_filename"] = _validate_media_filename(fields["media_filename"])
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    camp = update_campaign_fields(PipelineStore(), campaign_id, **fields)
    if camp is None:
        return jsonify({"error": "Кампания не найдена"}), 404
    return jsonify({"campaign": camp.to_dict()}), 200


@app.route("/api/pipeline/queue/build", methods=["POST"])
@require_auth
def pipeline_queue_build():
    from pipeline import build_queue
    from store import PipelineStore
    import time as _time
    data = request.get_json(silent=True) or {}
    campaign_id = data.get("campaign_id")
    slot = data.get("slot") or _time.strftime("%Y-%m-%d")
    try:
        tasks = build_queue(PipelineStore(), campaign_id, slot)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"tasks": [t.to_dict() for t in tasks]}), 200


@app.route("/api/pipeline/queue", methods=["GET"])
@require_auth
def pipeline_queue():
    from store import PipelineStore
    store = PipelineStore()
    status = request.args.get("status")
    tasks = store.list_tasks(status=status)
    return jsonify({"tasks": [t.to_dict() for t in tasks]}), 200


@app.route("/api/pipeline/pauses", methods=["GET"])
@require_auth
def pipeline_pauses_list():
    from store import PipelineStore
    store = PipelineStore()
    return jsonify({
        "pauses": store.list_active_pauses(),
        "halted": store.is_halted(),
        "halt_reason": store.get_halt_reason(),
    }), 200


@app.route("/api/pipeline/pause", methods=["POST"])
@require_auth
def pipeline_pause():
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    kind = data.get("kind")
    key = str(data.get("key", "")).strip()
    try:
        seconds = _parse_finite_float(data.get("seconds", 0), "seconds", min_value=0.0, strict_min=True)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if kind not in ("account", "chat", "campaign") or not key:
        return jsonify({"error": "Нужны kind(account|chat|campaign), key и seconds>0"}), 400
    until = PipelineStore().set_pause(kind, key, seconds)
    return jsonify({"pause_until": until}), 200


@app.route("/api/pipeline/pause/<kind>/<key>", methods=["DELETE"])
@require_auth
def pipeline_unpause(kind, key):
    from store import PipelineStore
    if kind not in ("account", "chat", "campaign"):
        return jsonify({"error": "Неверный kind"}), 400
    PipelineStore().clear_pause(kind, key)
    return jsonify({"message": "Пауза снята"}), 200


@app.route("/api/pipeline/halt", methods=["POST"])
@require_auth
def pipeline_halt():
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    PipelineStore().set_halt(data.get("reason", "аварийная остановка из панели"))
    logger.warning("Аварийная остановка включена через панель")
    return jsonify({"message": "HALT включён"}), 200


@app.route("/api/pipeline/resume", methods=["POST"])
@require_auth
def pipeline_resume():
    from store import PipelineStore
    PipelineStore().clear_halt()
    logger.info("Аварийная остановка снята через панель")
    return jsonify({"message": "HALT снят"}), 200


@app.route("/api/pipeline/results", methods=["GET"])
@require_auth
def pipeline_results():
    from store import PipelineStore
    try:
        limit = _parse_int(request.args.get("limit", "100"), "limit", min_value=1, max_value=5000)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"events": PipelineStore().list_events(limit=limit)}), 200


# (хвост create_session восстановлен выше — дубликат удалён)


# ----------------------------------------------------------------------
# Конвейер: кандидаты, реестр, кампании, очередь, паузы, HALT, результаты
# ----------------------------------------------------------------------
@app.route("/api/pipeline/candidates", methods=["GET"])
@require_auth
def pipeline_candidates():
    """Список кандидатов с источниками, датой проверки и основаниями."""
    from store import PipelineStore
    store = PipelineStore()
    status = request.args.get("status")
    cands = store.list_candidates(status=status)
    return jsonify({"candidates": [c.to_dict() for c in cands]}), 200


@app.route("/api/pipeline/candidates/<candidate_id>/decision", methods=["POST"])
@require_auth
def pipeline_candidate_decision(candidate_id):
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    if decision not in ("candidate", "needs_review", "approved", "rejected"):
        return jsonify({"error": "decision должен быть candidate|needs_review|approved|rejected"}), 400
    store = PipelineStore()
    cand = store.set_candidate_status(candidate_id, decision, note=data.get("note", ""))
    if cand is None:
        return jsonify({"error": "Кандидат не найден"}), 404
    return jsonify({"candidate": cand.to_dict()}), 200


@app.route("/api/pipeline/registry", methods=["GET"])
@require_auth
def pipeline_registry():
    """Реестр аккаунтов (согласия владельцев) и разрешений администраторов."""
    from store import PipelineStore
    store = PipelineStore()
    return jsonify({
        "accounts": [a.to_dict() for a in store.list_accounts()],
        "permissions": [p.to_dict() for p in store.list_permissions()],
    }), 200


@app.route("/api/pipeline/registry/accounts", methods=["POST"])
@require_auth
def pipeline_registry_add_account():
    from domain import AccountRecord
    from store import PipelineStore
    import time as _time
    data = request.get_json(silent=True) or {}
    session = (data.get("session_name") or "").strip()
    if not session:
        return jsonify({"error": "Не указано session_name"}), 400
    store = PipelineStore()
    existing = store.get_account(session)
    owner_consent = bool(data.get("owner_consent", existing.owner_consent if existing else False))
    rec = AccountRecord(
        session_name=session,
        owner_name=data.get("owner_name", existing.owner_name if existing else ""),
        owner_consent=owner_consent,
        consent_at=(
            (existing.consent_at if existing and existing.consent_at else _time.time())
            if owner_consent else None
        ),
        is_active=bool(data.get("is_active", existing.is_active if existing else True)),
        spambot_status=data.get("spambot_status", existing.spambot_status if existing else "unchecked"),
        spambot_checked_at=existing.spambot_checked_at if existing else None,
        spambot_note=existing.spambot_note if existing else "",
        note=data.get("note", existing.note if existing else ""),
    )
    store.upsert_account(rec)
    return jsonify({"account": rec.to_dict()}), 200


@app.route("/api/pipeline/permissions", methods=["POST"])
@require_auth
def pipeline_permission_add():
    from domain import Permission
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    try:
        chat_id = _parse_int(data.get("chat_id"), "chat_id")
        frequency_per_day = _parse_int(data.get("frequency_per_day", 1), "frequency_per_day", min_value=1)
        raw_valid_until = data.get("valid_until")
        valid_until = None
        if raw_valid_until not in (None, ""):
            valid_until = _parse_finite_float(raw_valid_until, "valid_until", min_value=0.0, strict_min=True)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    account = (data.get("account_session") or "").strip()
    if not account:
        return jsonify({"error": "Не указан account_session"}), 400
    perm = Permission(
        chat_id=chat_id,
        account_session=account,
        topic=str(data.get("topic", "")),
        frequency_per_day=frequency_per_day,
        admin_confirmation=str(data.get("admin_confirmation", "")),
        valid_until=valid_until,
    )
    PipelineStore().upsert_permission(perm)
    return jsonify({"permission": perm.to_dict()}), 200


@app.route("/api/pipeline/permissions/<permission_id>/revoke", methods=["POST"])
@require_auth
def pipeline_permission_revoke(permission_id):
    from store import PipelineStore
    ok = PipelineStore().revoke_permission(permission_id)
    if not ok:
        return jsonify({"error": "Разрешение не найдено"}), 404
    return jsonify({"message": "Разрешение отозвано"}), 200


@app.route("/api/dashboard/summary", methods=["GET"])
@require_auth
def dashboard_summary():
    """Единая сводка состояния: аккаунты, лимиты, матрица membership, очередь, паузы."""
    from guards import effective_account_daily_limit
    from store import PipelineStore

    store = PipelineStore()
    cfg = load_config()
    anti_ban = cfg.get("anti_ban") or {}
    base_limit = int(anti_ban.get("daily_limit_per_account", 15) or 15)

    accounts_out = []
    for a in store.list_accounts():
        accounts_out.append({
            "session_name": a.session_name,
            "is_active": a.is_active,
            "spambot_status": a.spambot_status,
            "device_model": a.device_model,
            "proxy_configured": bool(a.proxy),
            "effective_daily_limit": effective_account_daily_limit(a, base_limit=base_limit),
            "sent_today": store.sent_today_by_account(a.session_name),
            "flood_cooldown_until": a.flood_cooldown_until,
            "paused": store.pause_active("account", a.session_name),
        })

    memberships = [m.to_dict() for m in store.list_memberships()]
    membership_counts: dict[str, int] = {}
    for m in memberships:
        st = m.get("status", "unknown")
        membership_counts[st] = membership_counts.get(st, 0) + 1

    tasks = store.list_tasks()
    queue_counts: dict[str, int] = {}
    for t in tasks:
        queue_counts[t.status] = queue_counts.get(t.status, 0) + 1

    return jsonify({
        "halted": store.is_halted(),
        "halt_reason": store.get_halt_reason() if store.is_halted() else "",
        "accounts": accounts_out,
        "memberships": memberships,
        "membership_counts": membership_counts,
        "queue_counts": queue_counts,
        "pauses": store.list_active_pauses(),
    }), 200


@app.route("/api/pipeline/memberships/check", methods=["POST"])
@require_auth
def pipeline_memberships_check():
    """Проверяет членство аккаунтов в указанном чате (или во всех chat_ids из config.json)."""
    from membership_manager import check_membership
    from store import PipelineStore

    data = request.get_json(silent=True) or {}
    chat_ids = data.get("chat_ids") or load_config().get("chat_ids", [])
    sessions = data.get("sessions") or [a.session_name for a in account_pool.accounts if a.is_active]
    store = PipelineStore()

    async def _run():
        results = []
        for sname in sessions:
            acc = next((a for a in account_pool.accounts if a.session_name == sname), None)
            if acc is None:
                continue
            try:
                cli = await acc.connect()
                for cid in chat_ids:
                    rec = await check_membership(cli, store, cid, sname)
                    results.append(rec.to_dict())
            except Exception as e:
                logger.warning("Ошибка check_membership для %s: %s", sname, e)
            finally:
                try:
                    await acc.disconnect()
                except Exception:
                    pass
        return results

    try:
        res = _run_master_action(_run)
        return jsonify({"results": res}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/pipeline/memberships/join", methods=["POST"])
@require_auth
def pipeline_memberships_join():
    """Запускает безопасный добор clean-воркеров в указанный чат."""
    from store import PipelineStore

    data = request.get_json(silent=True) or {}
    chat_identifier = data.get("chat_id")
    if not chat_identifier:
        return jsonify({"error": "Не указан chat_id"}), 400
    invite_link = data.get("invite_link") or None
    allow_restricted = bool(data.get("allow_restricted", False))
    store = PipelineStore()
    async def _run():
        return await orchestrator.master_invite_all_workers_to_chat(
            chat_identifier,
            store=store,
            invite_link=invite_link,
            allow_restricted=allow_restricted,
        )

    try:
        res = _run_master_action(_run)
        return jsonify({"results": res}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    try:
        port = int(os.getenv("WEB_PORT", "8081"))
    except ValueError:
        raise SystemExit("Некорректный WEB_PORT: ожидается целое число.")
    debug = os.getenv("WEB_DEBUG", "").strip() == "1"
    check_auth_config(host)
    if debug:
        logger.warning("WEB_DEBUG=1 включён — НЕ используйте в продакшене!")
        app.run(host=host, port=port, debug=True)
    else:
        try:
            from waitress import serve
            logger.info("Starting Web Manager (waitress) on http://%s:%d ...", host, port)
            serve(app, host=host, port=port, threads=8)
        except ImportError:
            logger.warning("waitress не установлен — запуск через встроенный сервер Flask.")
            app.run(host=host, port=port, debug=False, use_reloader=False)
