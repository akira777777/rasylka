import logging

import pytest
from telethon import TelegramClient


def pytest_configure(config):
    async def reject_telegram_connection(*args, **kwargs):
        pytest.fail("Tests must use a mock Telegram client instead of connecting to Telegram.")

    # Не даём тестам дописывать строки в рабочий broadcast_bot.log
    def _noop_setup_logging(*args, **kwargs):
        return logging.getLogger("broadcast_bot")

    import config_loader
    patch = pytest.MonkeyPatch()
    patch.setattr(TelegramClient, "connect", reject_telegram_connection)
    patch.setattr(config_loader, "setup_logging", _noop_setup_logging)
    config.add_cleanup(patch.undo)
