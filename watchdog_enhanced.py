#!/usr/bin/env python3
"""
🛡️ ENHANCED WATCHDOG — непрерывная защита от сбоев процесса main.py.

Функции:
• Мониторинг процесса бота + авто-перезапуск
• Уважает аварийную остановку (файл HALT — не перезапускает остановленного оператора)
• Контроль TCP-доступности Telegram DC (если сеть недоступна — не перезапускаем мгновенно)
• Анализ логов broadcast_bot.log на ошибки сети, FloodWait и авторизации
• Плавный restart с рандомными задержками

Запуск (в отдельном терминале):
    python watchdog_enhanced.py
"""

import os
import random
import platform
import socket
import subprocess
import sys
import time
from datetime import datetime
from threading import Event

try:
    import psutil
except ImportError:
    psutil = None

# Файлы для мониторинга
MAIN_SCRIPT = "main.py"
LOG_FILE = "bot_watchdog.log"
MAIN_LOG_FILE = "broadcast_bot.log"
PID_FILE = "bot_running.pid"
HALT_FILE = "HALT"

# Стандартные Telegram DC (TCP 443)
TELEGRAM_DCS = (
    ("149.154.167.51", 443),  # DC2 (Europe)
    ("149.154.167.91", 443),  # DC4 (Europe)
    ("149.154.175.53", 443),  # DC1 (US)
)

STOP_EVENT = Event()


def log(msg):
    """Записать сообщение в консоль и лог (UTF-8)."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] 📺 {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"Не удалось записать лог: {e}")


def is_halted(halt_file: str = HALT_FILE) -> bool:
    """Проверяет, включена ли аварийная остановка оператором (файл HALT)."""
    return os.path.exists(halt_file)


def get_pid():
    """Получить PID из файла."""
    try:
        with open(PID_FILE, "r", encoding="utf-8") as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def check_process_alive(pid):
    """Проверить, жив ли процесс с указанным PID (кроссплатформенно)."""
    if pid is None:
        return False
    if psutil is not None:
        try:
            return psutil.pid_exists(pid)
        except Exception:
            pass
    # Fallback без psutil
    system = platform.system().lower()
    try:
        if system == "windows":
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"],
                capture_output=True, text=True, timeout=5,
            )
            return str(pid) in result.stdout
        else:
            return os.path.exists(f"/proc/{pid}")
    except Exception:
        return False


def check_network(endpoints=TELEGRAM_DCS, timeout: float = 5.0):
    """Проверка TCP-доступности Telegram DC вместо ping google.com."""
    start = time.monotonic()
    for host, port in endpoints:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, time.monotonic() - start
        except OSError:
            continue
    return False, time.monotonic() - start


def parse_main_loop_log(log_path):
    """Анализ логов на ошибки сети/FloodWait/авторизации (последние 50 строк)."""
    last_error = None
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-50:]
        for line in reversed(lines):
            low = line.lower()
            if "flood_wait" in low or "floodwait" in low:
                last_error = ("flood_wait", line.strip())
                break
            if "unauthorized" in low or "authkey" in low:
                last_error = ("auth", line.strip())
                break
            if "network" in low or "timedout" in low or "connectionerror" in low:
                last_error = ("network", line.strip())
                break
    except Exception:
        pass
    return last_error


def smart_restart(delay_min=30, delay_max=180):
    """Умный перезапуск с рандомной задержкой."""
    delay = random.randint(delay_min, delay_max)
    log(f"⏳ Smart restart через {delay} секунд...")
    try:
        STOP_EVENT.wait(delay)
    except Exception:
        time.sleep(delay)
    if is_halted():
        log("🛑 Обнаружен HALT — перезапуск отменён.")
        return False
    log("🚀 Перезапуск main.py...")
    return True


def analyze_last_run(log_path):
    """Анализ последнего запуска на ошибки."""
    issues = []
    if not os.path.exists(log_path):
        return issues
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-30:]
        for line in reversed(lines):
            text = line.strip().lower()
            if "flood_wait" in text or "floodwait" in text:
                issues.append(("flood_wait", line.strip()[:80]))
            elif "unauthorized" in text or "authkey" in text:
                issues.append(("auth_error", line.strip()[:80]))
            elif "network" in text or "timedout" in text or "connectionerror" in text:
                issues.append(("slow_network", line.strip()[:80]))
    except Exception as e:
        log(f"Ошибка разбора лога: {e}")
    return issues


def main():
    log("🛡️ Enhanced Watchdog started! Monitoring main.py...")
    halt_logged = False

    while not STOP_EVENT.is_set():
        try:
            if is_halted():
                if not halt_logged:
                    log("🛑 Обнаружен файл HALT — перезапуск main.py приостановлен до снятия HALT.")
                    halt_logged = True
                STOP_EVENT.wait(60)
                continue
            halt_logged = False

            pid = get_pid()

            if pid is not None and check_process_alive(pid):
                # Бот жив — проверяем доступность Telegram DC и логи
                network_ok, latency = check_network()

                last_error = parse_main_loop_log(MAIN_LOG_FILE)
                if last_error:
                    error_type, msg = last_error
                    log(f"📊 Последнее состояние: {error_type} — {msg[:60]}")

                if not network_ok:
                    wait_time = random.randint(180, 900)  # 3–15 минут при недоступности Telegram DC
                    log(f"🌐 Telegram DC недоступны ({latency:.1f}s), ждём {wait_time // 60} мин...")
                    STOP_EVENT.wait(wait_time)
                else:
                    STOP_EVENT.wait(60)  # обычная проверка раз в минуту
            else:
                # Бот остановился
                if pid is not None:
                    log("🔴 Процесс остановлен или не найден! Анализируем последний запуск...")
                else:
                    log("🔴 PID-файл отсутствует. Запускаем бота впервые...")

                issues = analyze_last_run(MAIN_LOG_FILE)
                for issue_type, msg in issues[:3]:
                    emoji = "⚠️" if issue_type == "slow_network" else "⛔"
                    log(f"{emoji} {issue_type}: {msg}")

                if not smart_restart(30, 180):
                    continue

                # Перезапускаем main.py
                try:
                    subprocess.Popen([sys.executable, MAIN_SCRIPT], cwd=os.getcwd())
                    log("✅ main.py запущен.")
                except Exception as e:
                    log(f"❌ Не удалось запустить main.py: {e}")

        except KeyboardInterrupt:
            log("👋 Watchdog остановлен пользователем.")
            break
        except Exception as e:
            log(f"❌ Ошибка watchdog: {str(e)[:80]}...")
            STOP_EVENT.wait(30)

    log("🛑 Watchdog завершил работу.")


if __name__ == "__main__":
    main()
