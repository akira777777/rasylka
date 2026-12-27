import json
import logging
import os
from pathlib import Path


class TokenManager:
    """Управляет основным и резервными токенами Telegram бота.

    Токены загружаются в порядке приоритета:
    1. Переменные окружения (BOT_TOKEN, BACKUP_TOKENS) — для безопасности.
    2. Локальные файлы (bot_token.txt, backup_tokens.txt) — для локальной разработки.
    """

    def __init__(
        self,
        main_token_file="bot_token.txt",
        backup_tokens_file="backup_tokens.txt",
        state_file="broadcast_state.json",
    ):
        self.main_token_file = main_token_file
        self.backup_tokens_file = backup_tokens_file
        self.state_file = state_file

        self.main_token = self._load_main_token()
        self.backup_tokens = self._load_backup_tokens()

        # failure_states: {chat_id: token_index} — персистентное состояние
        self.failure_states = self._load_state()

        logging.info(
            "Токены загружены: основной=%s, резервных=%d, чатов в состоянии=%d",
            "установлен" if self.main_token else "НЕТ",
            len(self.backup_tokens),
            len(self.failure_states),
        )

    def _load_main_token(self):
        # Сначала переменная окружения
        token = os.getenv("BOT_TOKEN", "").strip()
        if token:
            return token
        # Fallback на файл
        try:
            with open(self.main_token_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            logging.warning("Файл %s не найден и переменная BOT_TOKEN не задана.", self.main_token_file)
            return ""
        except Exception as e:
            logging.error("Ошибка чтения основного токена: %s", e)
            return ""

    def _load_backup_tokens(self):
        # Сначала переменная окружения (через запятую)
        env_tokens = os.getenv("BACKUP_TOKENS", "").strip()
        if env_tokens:
            return [t.strip() for t in env_tokens.split(",") if t.strip()]
        # Fallback на файл
        try:
            with open(self.backup_tokens_file, "r", encoding="utf-8") as f:
                return [line.strip() for line in f if line.strip()]
        except FileNotFoundError:
            logging.warning("Файл %s не найден и переменная BACKUP_TOKENS не задана.", self.backup_tokens_file)
            return []
        except Exception as e:
            logging.error("Ошибка чтения резервных токенов: %s", e)
            return []

    def get_all_tokens(self):
        """Возвращает список всех токенов (основной + резервные)."""
        tokens = []
        if self.main_token:
            tokens.append(self.main_token)
        tokens.extend(self.backup_tokens)
        return tokens

    def get_token_for_chat(self, chat_id, external_failure_states=None):
        """
        Получает токен для конкретного чата на основе состояния сбоев.
        failure_states: словарь {chat_id: index}
        Возвращает (token, next_index) или (None, -1), если токены исчерпаны.
        """
        states = external_failure_states if external_failure_states is not None else self.failure_states
        current_index = states.get(str(chat_id), 0)
        all_tokens = self.get_all_tokens()

        if current_index < len(all_tokens):
            return all_tokens[current_index], current_index + 1
        else:
            logging.error("Все токены исчерпаны для чата %s.", chat_id)
            return None, -1

    def save_failure_state(self, chat_id, new_index):
        """Сохраняет индекс следующего токена для чата в персистентное хранилище."""
        self.failure_states[str(chat_id)] = new_index
        self._persist_state()
        return new_index

    def reset_chat_state(self, chat_id):
        """Сбрасывает состояние чата на первый токен."""
        self.failure_states.pop(str(chat_id), None)
        self._persist_state()

    def _load_state(self):
        """Загружает состояние сбоев из JSON-файла."""
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except FileNotFoundError:
            pass
        except Exception as e:
            logging.warning("Не удалось загрузить состояние из %s: %s", self.state_file, e)
        return {}

    def _persist_state(self):
        """Сохраняет состояние сбоев в JSON-файл."""
        try:
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(self.failure_states, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logging.error("Не удалось сохранить состояние в %s: %s", self.state_file, e)


# Глобальный экземпляр для удобства импорта
token_manager = TokenManager()
