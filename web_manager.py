import asyncio
import hmac
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from functools import wraps
from pathlib import Path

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
_config_write_lock = threading.Lock()
_master_action_lock = threading.Lock()

# Глобальное состояние веб-менеджера
_broadcast_thread = None
_broadcast_loop = None
_broadcast_stop_event = None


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


def require_auth(f):
    """Защита API-эндпоинтов через WEB_ADMIN_TOKEN (если задан в окружении)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        expected = os.getenv("WEB_ADMIN_TOKEN", "").strip()
        if not expected:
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

    # 3. Статистика аккаунтов (Telethon sessions)
    accounts_stats = account_pool.get_stats()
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
    Настоящий запуск выполняется через main.py; здесь只是 ставим флаг/записываем запрос.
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
    if data.get("media_filename") is not None and not isinstance(data["media_filename"], str):
        raise ValueError("Имя медиафайла должно быть текстом.")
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
    message = data.get("message", "")
    media_path = data.get("media_path", "./content/")
    media_filename = data.get("media_filename", None)
    interval_hours = float(data.get("interval_hours", config.get("interval_hours", 4)))
    stealth_mode = bool(data.get("stealth_mode", config.get("stealth_mode", True)))
    pause_between_messages = float(data.get("pause_between_messages", config.get("pause_between_messages", 60.0)))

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

    if _broadcast_stop_event is None:
        return jsonify({"message": "Рассылка не запущена."}), 400

    _broadcast_stop_event.set()
    logger.info("Запрошена остановка рассылки через веб-интерфейс")
    return jsonify({"message": "Остановка рассылки запрошена."}), 200


@app.route("/api/accounts", methods=["GET"])
@require_auth
def get_accounts():
    """Возвращает статистику по всем аккаунтам в пуле."""
    try:
        return jsonify({"accounts": account_pool.get_stats()}), 200
    except Exception as e:
        logger.exception("Ошибка получения аккаунтов")
        return jsonify({"error": str(e)}), 500


@app.route("/api/accounts/reset", methods=["POST"])
@require_auth
def reset_accounts():
    """Сбрасывает все аккаунты в активное состояние."""
    data = request.get_json(silent=True) or {}
    session_name = data.get("session_name", "")
    try:
        if session_name:
            account_pool.reset_account(session_name)
            orchestrator.clear_cooldown(session_name)
            return jsonify({"message": f"Аккаунт {session_name} сброшен."}), 200
        else:
            for acc in account_pool.accounts:
                acc.is_active = True
                acc.failure_count = 0
                acc.banned_in_chats.clear()
                orchestrator.clear_cooldown(acc.session_name)
            account_pool._persist_state()
            return jsonify({"message": "Все аккаунты сброшены."}), 200
    except Exception as e:
        logger.exception("Ошибка сброса аккаунтов")
        return jsonify({"error": str(e)}), 500


@app.route("/api/logs", methods=["GET"])
@require_auth
def get_logs():
    """Возвращает последние строки из лог-файла."""
    try:
        lines = int(request.args.get("lines", 50))
        log_file = "broadcast_bot.log"
        if not os.path.exists(log_file):
            return jsonify({"logs": []}), 200
        with open(log_file, "r", encoding="utf-8") as f:
            all_lines = f.readlines()
        return jsonify({"logs": all_lines[-lines:]}), 200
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
    """Запуск поиска сербских чатов (Белград / Нови-Сад) и добавление в config.json.
    Опционально заставляет все аккаунты вступить в найденные чаты (join_accounts=true)."""
    data = request.get_json(silent=True) or {}
    limit_per_keyword = int(data.get("limit_per_keyword", 8))
    join_accounts = bool(data.get("join_accounts", False))

    async def run():
        from serbian_discovery import SerbianDiscovery
        discovery = SerbianDiscovery()
        try:
            await discovery.connect()
            chats = await discovery.discover_all(limit_per_keyword=limit_per_keyword)
            added = await discovery.save_to_config(chats)
            join_results = {}
            if join_accounts and chats:
                join_results = await discovery.join_all_accounts_to_chats(chats)
            return chats, added, join_results
        finally:
            await discovery.disconnect()

    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        chats, added, join_results = loop.run_until_complete(run())
        loop.close()
        return jsonify({
            "message": (f"Поиск завершён. Найдено {len(chats)}, новых кандидатов: {added}. "
                        "Кандидаты не получают сообщений без утверждённой кампании."),
            "found": len(chats),
            "added": added,
            "joined": join_results,
            "chats": chats[:50],
        }), 200
    except Exception as e:
        logger.exception("Ошибка поиска сербских чатов")
        return jsonify({"error": str(e)}), 500


@app.route("/api/accounts/join_chats", methods=["POST"])
@require_auth
def accounts_join_chats():
    """Заставляет все активные аккаунты вступить в указанные чаты (по username или ID)."""
    data = request.get_json(silent=True) or {}
    chat_identifiers = data.get("chat_ids", [])
    if not chat_identifiers:
        return jsonify({"error": "Не указаны chat_ids"}), 400

    async def run():
        from account_manager import account_pool
        return await account_pool.join_all_chats(chat_identifiers)

    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        results = loop.run_until_complete(run())
        loop.close()
        return jsonify({
            "message": f"Обработано {len(results)} попыток вступления.",
            "results": results,
        }), 200
    except Exception as e:
        logger.exception("Ошибка вступления аккаунтов в чаты")
        return jsonify({"error": str(e)}), 500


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
            return jsonify({"error": f"Сначала удалите сессию {session_name} из пула (POST /api/accounts/reset с session_name)"}), 400

    try:
        resolved.unlink()
        return jsonify({"message": f"Файл сессии {resolved.name} удалён"}), 200
    except FileNotFoundError:
        return jsonify({"error": "Файл не найден"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/sessions/create", methods=["POST"])
@require_auth
def create_session():
    """
    Создаёт новую .session через Telethon.
    ВНИМАНИЕ: Это запускает интерактивный процесс авторизации в консоли сервера!
    Пользователь должен ввести номер телефона и код в терминале, где запущен web_manager.py.
    """
    data = request.get_json(silent=True) or {}
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "Не указано имя сессии"}), 400
    if not name.replace("-", "").replace("_", "").isalnum():
        return jsonify({"error": "Имя сессии: только буквы, цифры, _ и -"}), 400

    try:
        resolved = _resolve_session_file(name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if resolved.exists():
        return jsonify({"error": f"Файл {resolved.name} уже существует"}), 400

    api_id = os.getenv("TELETHON_API_ID") or os.getenv("API_ID")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH")
    if not api_id or not api_hash:
        return jsonify({"error": "TELETHON_API_ID / TELETHON_API_HASH не заданы в окружении"}), 400

    # Telethon session path is without .session suffix
    session_path = str(resolved.with_suffix(""))

    # Запускаем создание сессии в фоне (неблокирующе)
    def _create():
        try:
            from telethon import TelegramClient
            import asyncio
            client = TelegramClient(session_path, int(api_id), api_hash)
            asyncio.run(client.start())
            logger.info(f"Создана новая сессия: {resolved.name}")
        except Exception as e:
            logger.exception(f"Ошибка создания сессии {name}: {e}")

    thread = threading.Thread(target=_create, daemon=True)
    thread.start()

    return jsonify({"message": f"Создание сессии {name} запущено. Введите номер телефона и код в консоли сервера."}), 200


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
    title = (data.get("title") or "").strip()
    text = data.get("text", "")
    chat_ids = [int(x) for x in data.get("chat_ids", [])]
    if not title or not chat_ids:
        return jsonify({"error": "Нужны title и chat_ids"}), 400
    camp = Campaign(title=title, text=text,
                    chat_ids=chat_ids,
                    assignments={str(k): v for k, v in (data.get("assignments") or {}).items()})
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


@app.route("/api/pipeline/pause", methods=["POST"])
@require_auth
def pipeline_pause():
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    kind = data.get("kind")
    key = str(data.get("key", ""))
    seconds = float(data.get("seconds", 0))
    if kind not in ("account", "chat", "campaign") or not key or seconds <= 0:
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
    limit = int(request.args.get("limit", 100))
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
    rec = AccountRecord(
        session_name=session,
        owner_name=data.get("owner_name", ""),
        owner_consent=bool(data.get("owner_consent", False)),
        consent_at=_time.time() if data.get("owner_consent") else None,
        is_active=bool(data.get("is_active", True)),
    )
    PipelineStore().upsert_account(rec)
    return jsonify({"account": rec.to_dict()}), 200


@app.route("/api/pipeline/permissions", methods=["POST"])
@require_auth
def pipeline_permission_add():
    from domain import Permission
    from store import PipelineStore
    data = request.get_json(silent=True) or {}
    try:
        chat_id = int(data.get("chat_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "chat_id должен быть целым числом"}), 400
    account = (data.get("account_session") or "").strip()
    if not account:
        return jsonify({"error": "Не указан account_session"}), 400
    perm = Permission(
        chat_id=chat_id,
        account_session=account,
        topic=data.get("topic", ""),
        frequency_per_day=int(data.get("frequency_per_day", 1)),
        admin_confirmation=data.get("admin_confirmation", ""),
        valid_until=data.get("valid_until"),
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


if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    port = int(os.getenv("WEB_PORT", "8081"))
    debug = os.getenv("WEB_DEBUG", "").strip() == "1"
    print(f"Starting Web Manager on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=debug)
