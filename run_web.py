import os
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)

from web_manager import app, check_auth_config

if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    port = int(os.getenv("WEB_PORT", "8081"))
    check_auth_config(host)
    print(f"Starting Web Manager on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=False, use_reloader=False)
