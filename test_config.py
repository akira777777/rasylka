#!/usr/bin/env python3
"""
Быстрая проверка конфигурации перед запуском бота.
Выполните: python test_config.py
"""

import json
import os
import sys

from config_loader import load_config


def check_setup():
    print("[CHECK] Проверка настройки бота для рассылки...")
    print("=" * 50)

    errors = []
    warnings = []

    # 1. Проверяем config.json (Telethon использует .session файлы, не bot_token.txt)
    if os.path.exists("config.json"):
        try:
            config = load_config()
            print("[OK] config.json загружен корректно!")

            required_keys = ["interval_hours", "chat_ids"]
            for key in required_keys:
                if key not in config:
                    errors.append(f"[ERR] В config.json отсутствует ключ: {key}")

            if "chat_ids" in config and len(config["chat_ids"]) > 0:
                print(f"[OK] Чаты для рассылки найдены ({len(config['chat_ids'])} шт.)")
                clean_count = 0
                for i, cid in enumerate(config["chat_ids"]):
                    clean_cid = str(cid).replace("#", "").strip().replace('"', "").replace("'", "")
                    if len(clean_cid) > 3:
                        print(f"   Чат {i+1}: {clean_cid[:20]}...")
                        clean_count += 1
                if clean_count < len(config["chat_ids"]):
                    warnings.append(
                        f"[WARN] Из {len(config['chat_ids'])} чатов только {clean_count} имеют корректный формат!"
                    )
            elif "chat_ids" in config and len(config["chat_ids"]) == 0:
                errors.append("[ERR] chat_ids пуст! Добавьте хотя бы одну группу.")

            # Проверяем anti_ban секцию (нужна оркестратору)
            if "anti_ban" not in config:
                warnings.append("[WARN] В config.json отсутствует секция anti_ban (используются дефолты)")

        except json.JSONDecodeError as e:
            errors.append(f"[ERR] Ошибка JSON в config.json: {e}")
    else:
        errors.append("[ERR] Файл config.json не найден!")

    # 2. Проверяем .session файлы
    print("\n[DIR] Проверка .session файлов:")
    session_files = [f for f in os.listdir(".") if f.endswith(".session")]
    if session_files:
        print(f"[OK] Найдено {len(session_files)} .session файлов:")
        for f in session_files[:10]:
            print(f"      - {f}")
        if len(session_files) > 10:
            print(f"      ... и ещё {len(session_files) - 10}")
    else:
        warnings.append("[WARN] .session файлы не найдены! Создайте их через Telethon (см. QUICK_START.md)")

    # 3. Проверяем папку content/ и медиафайлы
    print("\n[DIR] Проверка медиафайлов:")
    if os.path.exists("./content"):
        print("[OK] Папка content/ существует!")
        files = [f for f in os.listdir("./content") if os.path.isfile(os.path.join("./content", f))]
        if len(files) > 0:
            print(f"   Найдено {len(files)} файлов:")
            for f in files[:5]:
                full = os.path.join("./content", f)
                size_mb = os.path.getsize(full) / (1024 * 1024)
                print(f"      - {f} ({size_mb:.2f} MB)")
        else:
            warnings.append("[WARN] Папка content/ пуста! Добавьте медиафайлы.")
    else:
        warnings.append("[WARN] Папка content/ не найдена! Будет создана автоматически.")

    # 4. Проверяем переменные окружения (API_ID, API_HASH)
    print("\n[ENV] Проверка переменных окружения:")
    api_id = os.getenv("TELETHON_API_ID") or os.getenv("API_ID")
    api_hash = os.getenv("TELETHON_API_HASH") or os.getenv("API_HASH")
    if api_id and api_hash:
        print("[OK] TELETHON_API_ID и TELETHON_API_HASH заданы!")
    else:
        errors.append("[ERR] TELETHON_API_ID и/или TELETHON_API_HASH не заданы в .env или окружении!")

    # 5. Проверяем зависимости (pip)
    print("\n[PKG] Проверка зависимостей:")
    try:
        import telethon  # noqa: F401
        print("[OK] telethon установлен!")
    except ImportError:
        errors.append("[ERR] telethon не найден. Выполните: pip install -r requirements.txt")

    try:
        import flask  # noqa: F401
        print("[OK] Flask установлен!")
    except ImportError:
        warnings.append("[WARN] Flask не найден (нужен только для веб-дашборда).")

    try:
        import psutil  # noqa: F401
        print("[OK] psutil установлен!")
    except ImportError:
        warnings.append("[WARN] psutil не найден (нужен для watchdog).")

    # Итоговый вывод
    print("\n" + "=" * 50)
    if errors:
        print(f"[ERR] ОШИБКИ ({len(errors)}):")
        for err in errors:
            print(f"   {err}")
        if warnings:
            print(f"\n[WARN] ПРЕДУПРЕЖДЕНИЯ ({len(warnings)}):")
            for warn in warnings:
                print(f"   {warn}")
        print("\n>>> Исправьте ошибки и запустите снова!")
        return 1

    if warnings and not errors:
        print(f"[OK] Всё готово к запуску! ({len(warnings)} предупреждений)")

    print(">>> Запуск бота:")
    print("   python main.py")
    return 0


if __name__ == "__main__":
    exit_code = check_setup()
    sys.exit(exit_code)
