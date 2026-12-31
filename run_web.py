import os

os.chdir(r"C:\Users\fear7\OneDrive\Desktop\Рассылка")

from web_manager import app

if __name__ == "__main__":
    host = os.getenv("WEB_HOST", "127.0.0.1")
    port = int(os.getenv("WEB_PORT", "8081"))
    print(f"Starting Web Manager on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=False, use_reloader=False)
