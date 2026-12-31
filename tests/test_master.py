import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, call, patch

import pytest
from telethon.tl.functions.channels import InviteToChannelRequest, JoinChannelRequest
from telethon.tl.types import InputPeerChannel


@pytest.fixture
def master_setup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.json").write_text(
        '{"anti_ban": {"avoid_night_sending": false}}', encoding="utf-8"
    )

    import orchestrator
    from account_manager import AccountPool

    pool = AccountPool(state_file=tmp_path / "pool-state.json")
    pool.add_account("tg_session", "tg_session.session", name="Master", is_master=True)
    pool.add_account("worker1", "worker1.session")
    pool.add_account("worker2", "worker2.session")
    monkeypatch.setattr(orchestrator, "account_pool", pool)

    return pool, orchestrator.AccountOrchestrator(state_file=tmp_path / "orchestrator-state.json")


def test_pick_account_excludes_master(master_setup):
    _, orch = master_setup

    account = orch.pick_account()

    assert account is not None
    assert not account.is_master
    assert account.session_name in ("worker1", "worker2")


def test_pick_account_returns_none_when_only_master_available(master_setup):
    pool, orch = master_setup
    pool.accounts[:] = [pool.get_master_account()]

    assert orch.pick_account() is None


def test_pick_account_prefers_assigned_worker(master_setup):
    _, orch = master_setup
    orch.assign_account_to_chat(-1001, "worker2")

    account = orch.pick_account(exclude_chat_id=-1001)

    assert account is not None
    assert account.session_name == "worker2"


def test_global_limit_excludes_master_sent(master_setup):
    pool, orch = master_setup
    pool.get_master_account().daily_sent = 999999

    account = orch.pick_account()

    assert account is not None
    assert not account.is_master


def test_rebalance_excludes_master(master_setup):
    _, orch = master_setup
    orch.chat_to_account = {-1001: "worker1", -1002: "tg_session"}

    orch.rebalance_chats()

    assert "tg_session" not in orch.chat_to_account.values()


def test_master_join_all_configured_chats_mocked(master_setup):
    pool, orch = master_setup
    master = pool.get_master_account()
    client = AsyncMock(return_value=True)
    client.get_entity = AsyncMock(side_effect=[InputPeerChannel(1001, 0), InputPeerChannel(1002, 0)])
    master.client = client
    master._connected = True

    with patch("orchestrator.asyncio.sleep", new_callable=AsyncMock):
        results = asyncio.run(orch.master_join_all_configured_chats([-1001, -1002]))

    assert results == {"-1001": True, "-1002": True}
    assert client.get_entity.await_args_list == [call(-1001), call(-1002)]
    requests = [call.args[0] for call in client.await_args_list]
    assert all(isinstance(request, JoinChannelRequest) for request in requests)
    assert [request.channel.channel_id for request in requests] == [1001, 1002]


def test_master_invite_all_workers_to_chat_mocked(master_setup):
    pool, orch = master_setup
    master = pool.get_master_account()
    client = AsyncMock(return_value=True)
    worker_user_1 = object()
    worker_user_2 = object()
    input_user_1 = object()
    input_user_2 = object()
    client.get_entity = AsyncMock(return_value=InputPeerChannel(1001, 0))
    client.get_input_entity = AsyncMock(side_effect=[input_user_1, input_user_2])
    master.client = client
    master._connected = True

    worker1 = next(a for a in pool.accounts if a.session_name == "worker1")
    worker2 = next(a for a in pool.accounts if a.session_name == "worker2")
    for worker, me in ((worker1, worker_user_1), (worker2, worker_user_2)):
        wclient = AsyncMock()
        wclient.get_me = AsyncMock(return_value=me)
        wclient.disconnect = AsyncMock()
        worker.connect = AsyncMock(return_value=wclient)
        worker.disconnect = AsyncMock()

    with patch("orchestrator.asyncio.sleep", new_callable=AsyncMock):
        results = asyncio.run(orch.master_invite_all_workers_to_chat(-1001))

    assert results == {"worker1": True, "worker2": True}
    requests = [call.args[0] for call in client.await_args_list]
    assert all(isinstance(request, InviteToChannelRequest) for request in requests)
    assert [request.users for request in requests] == [[input_user_1], [input_user_2]]
    assert worker1.disconnect.await_count == 1
    assert worker2.disconnect.await_count == 1


def test_normalize_rejects_multiple_chat_identifiers(master_setup):
    _, orch = master_setup
    with pytest.raises(ValueError, match="один"):
        orch._normalize_chat_identifier("@kuce_beograd @dogsns @novisad_ru")


def test_master_stats_structure(master_setup):
    pool, _ = master_setup
    master = pool.get_master_account()

    assert master is not None
    assert master.is_master
    workers = [account for account in pool.accounts if account.is_active and not account.is_master]
    assert len(workers) == 2


def test_default_orchestrator_state_does_not_replace_account_list(master_setup, caplog):
    from account_manager import AccountPool
    from orchestrator import AccountOrchestrator

    account_path = Path("account_state.json")
    original = '[{"session_name": "worker1", "daily_sent": 12}]'
    account_path.write_text(original, encoding="utf-8")

    orch = AccountOrchestrator()
    orch.assign_account_to_chat(-1001, "worker1")
    restored = AccountOrchestrator()
    pool = AccountPool()

    assert restored.get_account_for_chat(-1001) == "worker1"
    assert account_path.read_text(encoding="utf-8") == original
    assert pool.accounts[0].daily_sent == 12
    assert "Не удалось загрузить состояние оркестратора" not in caplog.text


def test_legacy_orchestrator_state_migrates_to_separate_file(master_setup, caplog):
    from account_manager import AccountPool
    from orchestrator import AccountOrchestrator

    legacy = {"chat_to_account": {"-1001": "worker1"}, "account_cooldowns": {"worker1": 123.0}}
    account_path = Path("account_state.json")
    account_path.write_text(json.dumps(legacy), encoding="utf-8")

    assert AccountPool().accounts == []
    orch = AccountOrchestrator()

    assert orch.get_account_for_chat(-1001) == "worker1"
    assert orch.account_cooldowns == {"worker1": 123.0}
    assert json.loads(Path("orchestrator_state.json").read_text(encoding="utf-8")) == legacy
    assert json.loads(account_path.read_text(encoding="utf-8")) == legacy
    assert "Не удалось загрузить состояние аккаунтов" not in caplog.text


def test_new_orchestrator_state_takes_precedence(master_setup):
    from orchestrator import AccountOrchestrator

    Path("account_state.json").write_text('{"chat_to_account":{"-1001":"old"}}', encoding="utf-8")
    Path("orchestrator_state.json").write_text('{"chat_to_account":{"-1001":"new"}}', encoding="utf-8")

    assert AccountOrchestrator().get_account_for_chat(-1001) == "new"


def test_discovery_uses_configured_session_path_and_preserves_counters(master_setup):
    pool, _ = master_setup
    directory = Path("sessions")
    directory.mkdir()
    (directory / "tg_session.session").touch()
    master = pool.get_master_account()
    master.daily_sent = 12

    pool.discover_sessions()

    assert Path(master.session_file) == directory / "tg_session.session"
    assert master.daily_sent == 12
