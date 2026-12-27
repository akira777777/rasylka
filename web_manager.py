import json
import logging
import os
import subprocess
import sys

from flask import Flask, render_template, request, jsonify

from config_loader import load_config, save_config
from token_manager import token_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("web_manager")

app = Flask(__name__)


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

    # 2. Токены (без показа самих значений — только наличие)
    all_tokens = token_manager.get_all_tokens()
    main_token_ok = bool(token_manager.main_token)

    return {
        "isRunning": is_running,
        "pid": pid,
        "availableTokensCount": len(all_tokens),
        "mainTokenStatus": "OK" if main_token_ok else "Нет главного токена",
        "backupTokensCount": len(token_manager.backup_tokens),
    }


@app.route("/")
def index():
    """Serves the main management dashboard."""
    return render_template("dashboard.html")


@app.route("/api/status", methods=["GET"])
def get_status():
    """Returns current bot status (running, token count, etc.)."""
    try:
        return jsonify(get_bot_status())
    except Exception as e:
        logger.exception("Ошибка получения статуса")
        return jsonify({"error": str(e)}), 500


@app.route("/api/config", methods=["GET"])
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


if __name__ == "__main__":
    print("Starting Web Manager...")
    app.run(host="0.0.0.0", port=8080, debug=True)
