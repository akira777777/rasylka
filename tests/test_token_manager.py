import json
import os
import tempfile

from token_manager import TokenManager


def test_loads_main_token_from_file(tmp_path, monkeypatch):
    token_file = tmp_path / "bot_token.txt"
    token_file.write_text("1234567890:AAFakeTokenForTesting", encoding="utf-8")

    tm = TokenManager(main_token_file=str(token_file), backup_tokens_file=str(tmp_path / "backup.txt"))
    assert tm.main_token == "1234567890:AAFakeTokenForTesting"


def test_loads_backup_tokens_from_file(tmp_path):
    backup_file = tmp_path / "backup_tokens.txt"
    backup_file.write_text("tok1\ntok2\n", encoding="utf-8")

    tm = TokenManager(main_token_file=str(tmp_path / "main.txt"), backup_tokens_file=str(backup_file))
    # main.txt не существует -> main_token пустой
    assert tm.main_token == ""
    assert tm.backup_tokens == ["tok1", "tok2"]


def test_get_all_tokens(tmp_path):
    main_file = tmp_path / "main.txt"
    main_file.write_text("MAIN_TOKEN", encoding="utf-8")
    backup_file = tmp_path / "backup.txt"
    backup_file.write_text("B1\nB2", encoding="utf-8")

    tm = TokenManager(main_token_file=str(main_file), backup_tokens_file=str(backup_file))
    assert tm.get_all_tokens() == ["MAIN_TOKEN", "B1", "B2"]


def test_get_token_for_chat_returns_correct_index(tmp_path):
    main_file = tmp_path / "main.txt"
    main_file.write_text("T0", encoding="utf-8")
    backup_file = tmp_path / "backup.txt"
    backup_file.write_text("T1\nT2", encoding="utf-8")

    tm = TokenManager(main_token_file=str(main_file), backup_tokens_file=str(backup_file))
    states = {"-1001": 0}
    token, nxt = tm.get_token_for_chat("-1001", states)
    assert token == "T0"
    assert nxt == 1


def test_get_token_for_chat_exhausted(tmp_path):
    main_file = tmp_path / "main.txt"
    main_file.write_text("T0", encoding="utf-8")
    backup_file = tmp_path / "backup.txt"
    backup_file.write_text("T1", encoding="utf-8")

    tm = TokenManager(main_token_file=str(main_file), backup_tokens_file=str(backup_file))
    # Индекс 2 > len(tokens)=2 -> исчерпаны
    token, nxt = tm.get_token_for_chat("-1001", {"-1001": 2})
    assert token is None
    assert nxt == -1


def test_failure_state_persistence(tmp_path):
    state_file = tmp_path / "state.json"
    main_file = tmp_path / "main.txt"
    main_file.write_text("T0", encoding="utf-8")
    backup_file = tmp_path / "backup.txt"
    backup_file.write_text("T1", encoding="utf-8")

    tm = TokenManager(
        main_token_file=str(main_file),
        backup_tokens_file=str(backup_file),
        state_file=str(state_file),
    )
    tm.save_failure_state("-1001", 1)
    # Новый экземпляр должен загрузить состояние из файла
    tm2 = TokenManager(
        main_token_file=str(main_file),
        backup_tokens_file=str(backup_file),
        state_file=str(state_file),
    )
    assert tm2.failure_states.get("-1001") == 1
