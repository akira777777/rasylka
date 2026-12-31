import os
os.chdir(r"C:\Users\fear7\OneDrive\Desktop\Рассылка")

from web_manager import app

if __name__ == "__main__":
    print("Starting Web Manager on http://127.0.0.1:8080 ...")
    app.run(host="127.0.0.1", port=8080, debug=False, use_reloader=False)