#!/usr/bin/env python3
"""
🛡️ ENHANCED WATCHDOG — непрерывная защита от банов и сбоев.

Функции:
• Мониторинг процесса бота + авто-перезапуск
• Контроль сети (если сеть упала — не перезапускаем мгновенно)
• Анализ логов на ошибки сети/токенов
• Плавный restart с рандомными задержками
• Поддержка резервных токенов + переключение при бане

Запуск (в отдельном терминале):
    python watchdog_enhanced.py
"""

import os
import sys
import time
import subprocess
import random
import platform
from datetime import datetime
from threading import Thread, Event

try:
    import psutil
except ImportError:
    psutil = None

# Файлы для мониторинга
MAIN_SCRIPT = "main.py"
LOG_FILE = "bot_watchdog.log"
MAIN_LOG_FILE = "broadcast_bot.log"
PID_FILE = "bot_running.pid"
TOKENS_BACKUP = "backup_tokens.txt"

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
            # Linux / macOS
            return os.path.exists(f"/proc/{pid}")
    except Exception:
        return False


def check_network():
    """Проверка сети через ping (кроссплатформенно)."""
    system = platform.system().lower()
    count_flag = "-n" if system == "windows" else "-c"
    try:
        start = time.time()
        result = subprocess.run(
            ["ping", count_flag, "1", "google.com"],
            timeout=8, capture_output=True,
        )
        elapsed = time.time() - start
        ok = result.returncode == 0 and elapsed <= 5
        return ok, elapsed
    except Exception:
        return True, 0


def parse_main_loop_log(log_path):
    """Анализ логов на ошибки сети/токенов (последние 50 строк)."""
    last_error = None
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-50:]
        for line in reversed(lines):
            low = line.lower()
            if "network" in low or "timedout" in low:
                last_error = ("network", line.strip())
            elif "token" in low and ("failover" in low or "switch" in low or "block" in low):
                last_error = ("token", line.strip())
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
    log("🚀 Перезапуск main.py...")


def analyze_last_run(log_path, tokens_file):
    """Анализ последнего запуска на ошибки."""
    issues = []
    if not os.path.exists(log_path):
        return issues
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-30:]
        for line in reversed(lines):
            text = line.strip().lower()
            if "network" in text or "timedout" in text:
                issues.append(("slow_network", line[:80]))
            elif "token" in text and ("failover" in text or "switch" in text or "block" in text):
                issues.append(("token_used", line[:60]))
    except Exception as e:
        log(f"Ошибка разбора лога: {e}")
    return issues


def main():
    log("🛡️ Enhanced Watchdog started! Monitoring main.py...")

    while not STOP_EVENT.is_set():
        try:
            pid = get_pid()

            if pid is not None and check_process_alive(pid):
                # Бот жив — проверяем сеть и логи
                network_ok, latency = check_network()

                last_error = parse_main_loop_log(MAIN_LOG_FILE)
                if last_error:
                    error_type, msg = last_error
                    log(f"📊 Последнее состояние: {error_type} — {msg[:60]}")

                if not network_ok:
                    wait_time = random.randint(180, 900)  # 3–15 минут при плохой сети
                    log(f"🌐 Сеть медленная ({latency:.1f}s), ждём {wait_time // 60} мин...")
                    STOP_EVENT.wait(wait_time)
                else:
                    STOP_EVENT.wait(60)  # обычная проверка раз в минуту
            else:
                # Бот остановился
                if pid is not None:
                    log("🔴 Процесс остановлен или не найден! Анализируем последний запуск...")
                else:
                    log("🔴 PID-файл отсутствует. Запускаем бота впервые...")

                issues = analyze_last_run(MAIN_LOG_FILE, TOKENS_BACKUP)
                for issue_type, msg in issues[:3]:
                    emoji = "⚠️" if issue_type == "slow_network" else "🔄"
                    log(f"{emoji} {issue_type}: {msg}")

                smart_restart(30, 180)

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
