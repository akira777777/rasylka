import pytest
from telethon import TelegramClient


def pytest_configure(config):
    async def reject_telegram_connection(*args, **kwargs):
        pytest.fail("Tests must use a mock Telegram client instead of connecting to Telegram.")

    patch = pytest.MonkeyPatch()
    patch.setattr(TelegramClient, "connect", reject_telegram_connection)
    config.add_cleanup(patch.undo)
