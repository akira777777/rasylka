import json
import os
import tempfile

from config_loader import load_config, save_config


def test_load_config_returns_dict(tmp_path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text('{"interval_hours": 3, "chat_ids": ["-1001"]}', encoding="utf-8")
    cfg = load_config(str(cfg_file))
    assert cfg["interval_hours"] == 3
    assert cfg["chat_ids"] == ["-1001"]


def test_load_config_missing_file_returns_empty(tmp_path):
    missing = tmp_path / "nope.json"
    assert load_config(str(missing)) == {}


def test_save_config_roundtrip(tmp_path):
    cfg_file = tmp_path / "config.json"
    config = {"interval_hours": 5, "chat_ids": ["-1002"], "stealth_mode": False}
    assert save_config(config, str(cfg_file)) is True
    loaded = load_config(str(cfg_file))
    assert loaded == config


def test_save_config_preserves_file_on_encoding_failure(tmp_path):
    cfg_file = tmp_path / "config.json"
    previous_bytes = b'{"interval_hours": 3}'
    cfg_file.write_bytes(previous_bytes)

    assert save_config({"interval_hours": 5, "invalid": object()}, cfg_file) is False
    assert cfg_file.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [cfg_file]
