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
    print("🔍 Проверка настройки бота для рассылки...")
    print("=" * 50)

    errors = []
    warnings = []

    # 1. Проверяем bot_token.txt
    if os.path.exists("bot_token.txt"):
        with open("bot_token.txt", "r", encoding="utf-8") as f:
            content = f.read().strip()

        lines = [line.strip() for line in content.split("\n") if line.strip()]
        token = lines[0] if lines else None

        if token and len(token) > 10 and token != "BOT_TOKEN_PLACEHOLDER":
            print(f"✅ bot_token.txt найден и содержит токен!")
            parts = token.split(":")
            if len(parts) == 2 and len(parts[0]) >= 9:
                print("   Формат токена корректен!")
            else:
                warnings.append("⚠️ Токен может быть коротким (проверьте формат)")
        elif token:
            errors.append(
                f"❌ bot_token.txt содержит placeholder или слишком короткий токен: {token[:20]}..."
            )
        else:
            errors.append("❌ bot_token.txt пуст или некорректно заполнен!")
    else:
        errors.append("❌ Файл bot_token.txt не найден!")

    # 2. Проверяем config.json
    if os.path.exists("config.json"):
        try:
            config = load_config()
            print("✅ config.json загружен корректно!")

            required_keys = ["interval_hours", "chat_ids"]
            for key in required_keys:
                if key not in config:
                    errors.append(f"❌ В config.json отсутствует ключ: {key}")

            if "chat_ids" in config and len(config["chat_ids"]) > 0:
                print(f"✅ Чаты для рассылки найдены ({len(config['chat_ids'])} шт.)")
                clean_count = 0
                for i, cid in enumerate(config["chat_ids"]):
                    clean_cid = str(cid).replace("#", "").strip().replace('"', "").replace("'", "")
                    if len(clean_cid) > 3:
                        print(f"   Чат {i+1}: {clean_cid[:20]}...")
                        clean_count += 1
                if clean_count < len(config["chat_ids"]):
                    warnings.append(
                        f"⚠️ Из {len(config['chat_ids'])} чатов только {clean_count} имеют корректный формат!"
                    )
            elif "chat_ids" in config and len(config["chat_ids"]) == 0:
                errors.append("❌ chat_ids пуст! Добавьте хотя бы одну группу.")

        except json.JSONDecodeError as e:
            errors.append(f"❌ Ошибка JSON в config.json: {e}")
    else:
        errors.append("❌ Файл config.json не найден!")

    # 3. Проверяем папку content/ и медиафайлы
    print("\n📁 Проверка медиафайлов:")
    if os.path.exists("./content"):
        print("✅ Папка content/ существует!")
        files = [f for f in os.listdir("./content") if os.path.isfile(os.path.join("./content", f))]
        if len(files) > 0:
            print(f"   Найдено {len(files)} файлов:")
            for f in files[:5]:
                full = os.path.join("./content", f)
                size_mb = os.path.getsize(full) / (1024 * 1024)
                print(f"      - {f} ({size_mb:.2f} MB)")
        else:
            warnings.append("⚠️ Папка content/ пуста! Добавьте медиафайлы.")
    else:
        errors.append("❌ Папка content/ не найдена!")

    # 4. Проверяем зависимости (pip)
    print("\n📦 Проверка зависимостей:")
    try:
        import telegram  # noqa: F401
        print("✅ python-telegram-bot установлен!")
    except ImportError:
        warnings.append("⚠️ python-telegram-bot не найден. Выполните: pip install -r requirements.txt")

    try:
        import flask  # noqa: F401
        print("✅ Flask установлен!")
    except ImportError:
        warnings.append("⚠️ Flask не найден (нужен только для веб-дашборда).")

    try:
        import psutil  # noqa: F401
        print("✅ psutil установлен!")
    except ImportError:
        warnings.append("⚠️ psutil не найден (нужен для watchdog).")

    # Итоговый вывод
    print("\n" + "=" * 50)
    if errors:
        print(f"❌ ОШИБКИ ({len(errors)}):")
        for err in errors:
            print(f"   {err}")
        if warnings:
            print(f"\n⚠️ ПРЕДУПРЕЖДЕНИЯ ({len(warnings)}):")
            for warn in warnings:
                print(f"   {warn}")
        print("\n👉 Исправьте ошибки и запустите снова!")
        return 1

    if warnings and not errors:
        print(f"✅ Всё готово к запуску! ({len(warnings)} предупреждений)")

    print("🚀 Запуск бота:")
    print("   python main.py")
    return 0


if __name__ == "__main__":
    exit_code = check_setup()
    sys.exit(exit_code)
