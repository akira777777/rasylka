import asyncio
from unittest.mock import AsyncMock, MagicMock

from broadcast_engine import BroadcastEngine


def _make_engine():
    tm = MagicMock()
    tm.get_token_for_chat.return_value = ("TEST_TOKEN", 1)
    tm.failure_states = {}
    config = {"stealth_mode": False, "pause_between_messages": 0}
    engine = BroadcastEngine(tm, config, ["-1001"], {})
    return engine, tm


def test_send_with_stealth_success(tmp_path, monkeypatch):
    engine, tm = _make_engine()

    # Мокаем бота и send_message
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock(return_value=True)
    engine._get_bot = MagicMock(return_value=fake_bot)

    result = asyncio.get_event_loop().run_until_complete(
        engine.send_with_stealth("-1001", "Hello")
    )
    assert result is True
    fake_bot.send_message.assert_awaited_once_with(chat_id="-1001", text="Hello")


def test_send_with_stealth_media(tmp_path, monkeypatch):
    engine, tm = _make_engine()

    # Создаём тестовый медиафайл
    media_file = tmp_path / "sample_image.jpg"
    media_file.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")

    fake_bot = MagicMock()
    fake_bot.send_photo = AsyncMock(return_value=True)
    engine._get_bot = MagicMock(return_value=fake_bot)

    result = asyncio.get_event_loop().run_until_complete(
        engine.send_with_stealth("-1001", "Caption", media_path=str(tmp_path), media_filename="sample_image.jpg")
    )
    assert result is True
    fake_bot.send_photo.assert_awaited_once()
