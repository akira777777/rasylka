import asyncio
import hmac
import json
import logging
import os
import subprocess
import sys
import threading
from functools import wraps

from flask import Flask, render_template, request, jsonify

from config_loader import load_config, save_config
from token_manager import token_manager
from account_manager import account_pool
from orchestrator import orchestrator

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("web_manager")

app = Flask(__name__)

# Глобальное состояние веб-менеджера
_broadcast_thread = None
_broadcast_loop = None
_broadcast_stop_event = None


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
    while not stop_event.is_set():
        logger.info("Начинаем цикл рассылки (%d чатов)...", len(chat_ids))
        ok_count = 0
        for chat_id in chat_ids:
            if stop_event.is_set():
                break
            success = await orchestrator.send_to_chat(
                chat_id, message,
                media_path=media_path,
                media_filename=media_filename,
                max_retries=int(config.get("max_retries", 3)) if (config := load_config()) else 3,
            )
            if success:
                ok_count += 1
            # stealth-пауза между чатами
            if stealth_mode:
                pause = float(load_config().get("pause_between_messages", 1.0))
                jitter = random.uniform(0, pause)
                await asyncio.sleep(pause + jitter)

        logger.info("Цикл завершён: успешно %d из %d.", ok_count, len(chat_ids))

        if stop_event.is_set():
            break

        wait_seconds = interval_hours * 3600
        if stealth_mode:
            jitter = random.randint(-60, 300)
            wait_seconds = max(60, wait_seconds + jitter)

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
    """Возвращает детальный статус бота, включая PID и токены."""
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

    # 3. Токены (без показа самих значений — только наличие)
    all_tokens = token_manager.get_all_tokens()
    main_token_ok = bool(token_manager.main_token)

    # 4. Статистика аккаунтов
    accounts_stats = account_pool.get_stats()

    return {
        "isRunning": is_running,
        "pid": pid,
        "availableTokensCount": len(all_tokens),
        "mainTokenStatus": "OK" if main_token_ok else "Нет главного токена",
        "backupTokensCount": len(token_manager.backup_tokens),
        "accountsCount": len(accounts_stats),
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
    """Returns current configuration (tokens masked)."""
    try:
        config = load_config()
        # Маскируем токены перед отдачей в браузер
        if "backup_tokens" in config:
            config["backup_tokens"] = ["***" for _ in config["backup_tokens"]]
        return jsonify(config)
    except Exception as e:
        logger.exception("Ошибка получения конфига")
        return jsonify({"error": str(e)}), 500


@app.route("/api/update_tokens", methods=["POST"])
@require_auth
def update_tokens():
    """Сохраняет токены в bot_token.txt, backup_tokens.txt и config.json."""
    data = request.get_json(silent=True) or {}
    main_token = data.get("mainToken", "").strip()
    backup_tokens_text = data.get("backupTokens", "")

    try:
        if main_token:
            with open("bot_token.txt", "w", encoding="utf-8") as f:
                f.write(main_token)
            token_manager.main_token = main_token

        if backup_tokens_text:
            tokens = [t.strip() for t in backup_tokens_text.splitlines() if t.strip()]
            with open("backup_tokens.txt", "w", encoding="utf-8") as f:
                f.write("\n".join(tokens) + "\n")
            token_manager.backup_tokens = tokens

        # Обновляем config.json
        config = load_config()
        config["backup_tokens"] = token_manager.backup_tokens
        save_config(config)

        return jsonify({"message": "Токены сохранены успешно."}), 200
    except Exception as e:
        logger.exception("Ошибка сохранения токенов")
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


@app.route("/api/config", methods=["POST"])
@require_auth
def save_config_api():
    """Сохраняет конфигурацию из веб-интерфейса."""
    data = request.get_json(silent=True) or {}
    try:
        if "chat_ids" in data:
            raw_ids = data["chat_ids"]
            if isinstance(raw_ids, str):
                data["chat_ids"] = [int(x.strip()) for x in raw_ids.split(",") if x.strip()]
            elif isinstance(raw_ids, list):
                data["chat_ids"] = [int(x) for x in raw_ids if str(x).strip()]

        save_config(data)
        logger.info("Конфигурация сохранена через веб-интерфейс")
        return jsonify({"message": "Конфигурация сохранена успешно."}), 200
    except Exception as e:
        logger.exception("Ошибка сохранения конфига")
        return jsonify({"error": str(e)}), 500


@app.route("/api/broadcast/start", methods=["POST"])
@require_auth
def start_broadcast():
    """Запускает цикл рассылки в фоновом потоке."""
    global _broadcast_thread, _broadcast_stop_event

    if _broadcast_thread is not None and _broadcast_thread.is_alive():
        return jsonify({"message": "Рассылка уже запущена."}), 400

    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    media_path = data.get("media_path", "./content/")
    media_filename = data.get("media_filename", None)
    interval_hours = float(data.get("interval_hours", 3))
    stealth_mode = bool(data.get("stealth_mode", True))
    pause_between_messages = float(data.get("pause_between_messages", 1.0))

    config = load_config()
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
            return jsonify({"message": f"Аккаунт {session_name} сброшен."}), 200
        else:
            for acc in account_pool.accounts:
                acc.is_active = True
                acc.failure_count = 0
                acc.banned_in_chats.clear()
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
    """Запуск поиска сербских чатов (Белград / Нови-Сад) и добавление в config.json."""
    data = request.get_json(silent=True) or {}
    limit_per_keyword = int(data.get("limit_per_keyword", 8))

    async def run():
        from serbian_discovery import SerbianDiscovery
        discovery = SerbianDiscovery()
        try:
            await discovery.connect()
            chats = await discovery.discover_all(limit_per_keyword=limit_per_keyword)
            added = await discovery.save_to_config(chats)
            return chats, added
        finally:
            await discovery.disconnect()

    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        chats, added = loop.run_until_complete(run())
        loop.close()
        return jsonify({
            "message": f"Поиск завершён. Добавлено {added} новых чатов.",
            "found": len(chats),
            "added": added,
            "chats": chats[:50],
        }), 200
    except Exception as e:
        logger.exception("Ошибка поиска сербских чатов")
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    port = int(os.getenv("WEB_PORT", "8080"))
    debug = os.getenv("WEB_DEBUG", "").strip() == "1"
    print(f"Starting Web Manager on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=debug)
