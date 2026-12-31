import logging
import os
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)

from config_loader import setup_logging
from web_manager import app, check_auth_config

setup_logging()
logger = logging.getLogger("run_web")

if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    try:
        port = int(os.getenv("WEB_PORT", "8081"))
    except ValueError:
        raise SystemExit("Некорректный WEB_PORT: ожидается целое число.")
    check_auth_config(host)
    try:
        from waitress import serve
        logger.info("Starting Web Manager (waitress) on http://%s:%d ...", host, port)
        serve(app, host=host, port=port, threads=8)
    except ImportError:
        logger.warning(
            "waitress не установлен — запуск через встроенный сервер Flask "
            "(для продакшена установите waitress: pip install waitress)."
        )
        app.run(host=host, port=port, debug=False, use_reloader=False)
