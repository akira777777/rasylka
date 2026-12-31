import json
import logging
from logging.handlers import RotatingFileHandler
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Europe/Belgrade"
_missing_tz_warned: set[str] = set()


def get_current_hour(tz_name: str | None = None) -> int:
    """Возвращает текущий час в указанной таймзоне (по умолчанию Europe/Belgrade)."""
    name = (tz_name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return datetime.now(ZoneInfo(name)).hour
    except ZoneInfoNotFoundError:
        if name not in _missing_tz_warned:
            _missing_tz_warned.add(name)
            logging.warning(
                "Таймзона %s не найдена (установите tzdata) — используется локальное время машины",
                name,
            )
        return datetime.now().hour


def load_config(file_path="config.json", *, strict=False):
    """Загружает и возвращает конфигурацию из JSON-файла."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        logging.error("Файл конфигурации %s не найден!", file_path)
        return {}
    except json.JSONDecodeError as e:
        if strict:
            raise
        logging.error("Ошибка JSON в %s: %s", file_path, e)
        return {}


def save_config(config, file_path="config.json"):
    """Сохраняет конфигурацию в JSON-файл (используется веб-интерфейсом)."""
    temp_path = None
    try:
        target = Path(file_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(target.parent), delete=False
        ) as f:
            temp_path = Path(f.name)
            json.dump(config, f, indent=4, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        delay = 0.02
        for attempt in range(6):
            try:
                os.replace(temp_path, target)
                break
            except PermissionError:
                if attempt + 1 >= 6:
                    raise
                time.sleep(delay)
                delay = min(0.5, delay * 2)
        temp_path = None
        return True
    except Exception as e:
        logging.error("Не удалось сохранить конфигурацию %s: %s", file_path, e)
        return False
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                logging.warning("Не удалось удалить временный файл конфигурации %s", temp_path)


def resolve_session_path(session_name=None, config=None) -> str:
    """Возвращает путь к Telethon-сессии (без суффикса .session) внутри sessions_dir."""
    cfg = load_config() if config is None else config
    name = (session_name or cfg.get("master_session") or "tg_session").strip()
    p = Path(name)
    if p.suffix == ".session":
        p = p.with_suffix("")
    # Если передан явный путь с каталогом или абсолютный путь — уважаем его
    if p.is_absolute() or len(p.parts) > 1:
        return str(p)
    raw_dir = cfg.get("sessions_dir")
    sessions_dir = Path(raw_dir) if raw_dir else Path("sessions")
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return str(sessions_dir / p.name)


def setup_logging(log_file="broadcast_bot.log", max_bytes=10 * 1024 * 1024, backup_count=5):
    """Настраивает ротируемое логирование в файл и консоль (единый root logger)."""
    console_formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s", datefmt="%H:%M:%S"
    )
    file_formatter = logging.Formatter(
        "[%(asctime)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    target_path = str(Path(log_file).resolve())
    has_file = any(
        isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == target_path
        for h in root_logger.handlers
    )
    has_console = any(
        type(h) is logging.StreamHandler for h in root_logger.handlers
    )

    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(console_formatter)
        root_logger.addHandler(console_handler)

    if not has_file:
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(file_formatter)
        root_logger.addHandler(file_handler)

    # Подавляем избыточный шум от Telethon
    logging.getLogger("telethon").setLevel(logging.WARNING)

    logger = logging.getLogger("broadcast_bot")
    logger.setLevel(logging.INFO)
    return logger
