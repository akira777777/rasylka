import json
import logging
from pathlib import Path


def load_config(file_path="config.json"):
    """Загружает и возвращает конфигурацию из JSON-файла."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        logging.error("Файл конфигурации %s не найден!", file_path)
        return {}
    except json.JSONDecodeError as e:
        logging.error("Ошибка JSON в %s: %s", file_path, e)
        return {}


def save_config(config, file_path="config.json"):
    """Сохраняет конфигурацию в JSON-файл (используется веб-интерфейсом)."""
    try:
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        return True
    except Exception as e:
        logging.error("Не удалось сохранить конфигурацию %s: %s", file_path, e)
        return False


def setup_logging(log_file="broadcast_bot.log"):
    """Настраивает логирование в файл и консоль."""
    import logging

    console_formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s", datefmt="%H:%M:%S"
    )
    file_formatter = logging.Formatter(
        "[%(asctime)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(console_formatter)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(file_formatter)

    logger = logging.getLogger("broadcast_bot")
    logger.setLevel(logging.INFO)

    # Избегаем дублирования обработчиков при повторном вызове
    if not logger.handlers:
        logger.addHandler(console_handler)
        logger.addHandler(file_handler)

    return logger
