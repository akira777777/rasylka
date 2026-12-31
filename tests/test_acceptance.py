"""
Тесты приёмки конвейера «Рассылка» на имитации MTProto-клиента.

Проверяются сценарии из ТЗ:
1. найденный чат без разрешения остаётся кандидатом и не получает сообщений;
2. аккаунт B не может отправить публикацию, согласованную для аккаунта A;
3. отзыв разрешения после постановки в очередь блокирует отправку;
4. два воркера не отправляют одно задание дважды;
5. FLOOD_WAIT переживает рестарт, отправитель остаётся прежним;
6. SLOWMODE_WAIT останавливает отправку в затронутый чат на указанный срок;
7. неизвестный результат не приводит к автоматической повторной публикации;
8. отозванная сессия или аварийная остановка блокирует новые запросы;
9. изменение утверждённого текста, площадки или аккаунта возвращает задание
   на повторное утверждение.

Реальный Telegram не вызывается: используется FakeClient.
"""

import asyncio
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain import AccountRecord, Campaign, Permission, Task, make_publish_key
from pipeline import approve_campaign, build_queue, update_campaign_fields
from sender import execute_task, run_queue
from store import PipelineStore

CHAT_ID = -1001234567890
ACCOUNT_A = "accA"
ACCOUNT_B = "accB"


class FakeClient:
    """Имитация MTProto-клиента: пишет вызовы, может воспроизводить ошибки."""

    def __init__(self, error=None):
        self.calls = []          # список (chat_id, text, random_id)
        self.error = error

    async def send_message(self, chat_id, text, random_id=None):
        self.calls.append((chat_id, text, random_id))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(id=555001)


def make_store(tmp_path) -> PipelineStore:
    return PipelineStore(data_dir=str(tmp_path / "data"), halt_file=str(tmp_path / "HALT"))


def seed_full(store: PipelineStore, account: str = ACCOUNT_A, text: str = "Привет из теста"):
    """Полностью легальная цепочка: аккаунт+согласие, разрешение, утверждённая кампания, задание."""
    store.upsert_account(AccountRecord(session_name=account, owner_name="Владелец", owner_consent=True))
    store.upsert_permission(Permission(chat_id=CHAT_ID, account_session=account,
                                       admin_confirmation="подтверждение администратора",
                                       frequency_per_day=5))
    camp = Campaign(title="Тест", text=text, chat_ids=[CHAT_ID],
                    assignments={str(CHAT_ID): account})
    store.save_campaign(camp)
    approve_campaign(store, camp.id)
    tasks = build_queue(store, camp.id, slot="2026-12-30")
    return camp, tasks[0]


async def _provider(client):
    async def provider(session_name):
        return client
    return provider
# ----------------------------------------------------------------------
# 1. Кандидат без разрешения не получает сообщений
# ----------------------------------------------------------------------
def test_candidate_without_permission_never_receives_messages(tmp_path):
    store = make_store(tmp_path)
    added = store.add_candidates([{"chat_id": CHAT_ID, "title": "Найденный чат",
                                   "username": "found"}], source="web-search",
                                 relevance_basis="тема: тест")
    assert len(added) == 1
    # Поиск не создал ни заданий, ни записей в очереди
    assert store.list_tasks() == []
    # Кампания на этот чат без разрешения не может уйти в отправку
    camp = Campaign(title="c", text="t", chat_ids=[CHAT_ID], assignments={str(CHAT_ID): ACCOUNT_A})
    store.save_campaign(camp)
    approve_campaign(store, camp.id)
    task = Task(campaign_id=camp.id, chat_id=CHAT_ID, account_session=ACCOUNT_A,
                publish_key=make_publish_key(camp.id, CHAT_ID, ACCOUNT_A, "s"),
                slot="s", text="t")
    store.add_task(task)
    store.upsert_account(AccountRecord(session_name=ACCOUNT_A, owner_consent=True))

    client = FakeClient()
    result = asyncio.run(execute_task(store, task, client, live=True))
    assert result.status == "blocked"
    assert "разрешени" in result.reason.lower()
    assert client.calls == []  # в Telegram ничего не ушло
    # Кандидат так и остался кандидатом
    assert store.list_candidates()[0].status == "candidate"


# ----------------------------------------------------------------------
# 2. Аккаунт B не отправляет согласованное для аккаунта A
# ----------------------------------------------------------------------
def test_account_b_cannot_send_for_account_a(tmp_path):
    store = make_store(tmp_path)
    camp, _ = seed_full(store, account=ACCOUNT_A)
    # Аккаунт B есть в реестре с согласием, но разрешения для чата нет
    store.upsert_account(AccountRecord(session_name=ACCOUNT_B, owner_consent=True))
    task_b = Task(campaign_id=camp.id, chat_id=CHAT_ID, account_session=ACCOUNT_B,
                  publish_key=make_publish_key(camp.id, CHAT_ID, ACCOUNT_B, "2026-12-30"),
                  slot="2026-12-30", text=camp.text)
    store.add_task(task_b)

    client_b = FakeClient()
    result = asyncio.run(execute_task(store, task_b, client_b, live=True))
    assert result.status == "blocked"
    assert client_b.calls == []


# ----------------------------------------------------------------------
# 3. Отзыв разрешения после постановки в очередь блокирует отправку
# ----------------------------------------------------------------------
def test_permission_revoked_after_queuing_blocks_send(tmp_path):
    store = make_store(tmp_path)
    camp, task = seed_full(store)
    perm = store.list_permissions(chat_id=CHAT_ID, account_session=ACCOUNT_A)[0]
    store.revoke_permission(perm.id)

    client = FakeClient()
    result = asyncio.run(execute_task(store, task, client, live=True))
    assert result.status == "blocked"
    assert "отозвано" in result.reason or "разрешени" in result.reason.lower()
    assert client.calls == []


# ----------------------------------------------------------------------
# 4. Два воркера не отправляют одно задание дважды
# ----------------------------------------------------------------------
def test_two_workers_do_not_double_send(tmp_path):
    store = make_store(tmp_path)
    camp, task = seed_full(store)

    # Прямая проверка эксклюзивности claim на первом задании
    t1 = store.claim_task("worker-1")
    t2 = store.claim_task("worker-2")
    assert t1 is not None and t1.id == task.id
    assert t2 is None

    # Полная проверка на двух параллельных воркерах очереди — второе задание
    build_queue(store, camp.id, slot="2026-12-31")
    task2 = store.list_tasks(status="queued")[0]
    client = FakeClient()

    async def scenario():
        provider = await _provider(client)
        w1 = asyncio.create_task(run_queue(store, provider, live=True, worker_id="w1",
                                           poll_seconds=0.01))
        w2 = asyncio.create_task(run_queue(store, provider, live=True, worker_id="w2",
                                           poll_seconds=0.01))
        await asyncio.sleep(0.4)
        w1.cancel()
        w2.cancel()
        await asyncio.gather(w1, w2, return_exceptions=True)

    asyncio.run(scenario())
    sent = store.list_tasks(status="sent")
    assert len(sent) == 1
    assert len(client.calls) == 1
# ----------------------------------------------------------------------
# 5. FLOOD_WAIT переживает рестарт, отправитель остаётся прежним
# ----------------------------------------------------------------------
def test_flood_wait_survives_restart_same_sender(tmp_path, monkeypatch):
    import sender as sender_module

    class FakeFloodWait(Exception):
        def __init__(self, seconds):
            super().__init__(f"FLOOD_WAIT_{seconds}")
            self.seconds = seconds

    monkeypatch.setattr(sender_module, "FloodWaitError", FakeFloodWait)

    store = make_store(tmp_path)
    camp, task = seed_full(store)
    original_account = task.account_session

    client = FakeClient(error=FakeFloodWait(120))
    result = asyncio.run(execute_task(store, task, client, live=True))
    assert result.status == "queued"
    assert client.calls and client.calls[0][0] == CHAT_ID

    # «Рестарт»: новое хранилище поверх тех же файлов
    store2 = make_store(tmp_path)
    task2 = store2.get_task(task.id)
    assert task2.status == "queued"
    assert task2.account_session == original_account          # отправитель прежний
    assert task2.run_after > time.time() + 100                # ждём указанное время
    assert store2.pause_active("account", ACCOUNT_A)          # пауза переживает рестарт
    # Пока пауза не истекла, воркер не забирает задание
    assert store2.claim_task("worker-x") is None


# ----------------------------------------------------------------------
# 6. SLOWMODE_WAIT останавливает чат на указанный срок
# ----------------------------------------------------------------------
def test_slowmode_wait_pauses_chat_for_specified_duration(tmp_path):
    store = make_store(tmp_path)
    camp, task = seed_full(store)

    class SlowModeError(Exception):
        pass

    client = FakeClient(error=SlowModeError("chat has SLOWMODE_WAIT_300 limit"))
    before = time.time()
    result = asyncio.run(execute_task(store, task, client, live=True))

    assert result.status == "queued"
    assert result.reason == "SLOWMODE_WAIT_300"
    assert store.pause_active("chat", str(CHAT_ID)) is True
    assert store.get_pause("chat", str(CHAT_ID)) >= before + 295

    saved = store.get_task(task.id)
    assert saved.status == "queued"
    assert saved.run_after >= before + 300
    assert saved.last_error == "SLOWMODE_WAIT_300"
# ----------------------------------------------------------------------
# 7. Неизвестный результат — без авто-повтора
# ----------------------------------------------------------------------
def test_unknown_result_is_not_resent_automatically(tmp_path):
    store = make_store(tmp_path)
    _, task = seed_full(store)

    client = FakeClient(error=asyncio.TimeoutError())
    result = asyncio.run(execute_task(store, task, client, live=True))
    assert result.status == "unknown"
    assert len(client.calls) == 1

    # Повторный прогон воркера не приводит к повторной публикации
    client2 = FakeClient()

    async def scenario():
        provider = await _provider(client2)
        await run_queue(store, provider, live=True, max_tasks=5, poll_seconds=0.01)

    asyncio.run(scenario())
    assert client2.calls == []
    assert store.get_task(task.id).status == "unknown"


# ----------------------------------------------------------------------
# 8. Отозванная сессия и аварийная остановка блокируют новые запросы
# ----------------------------------------------------------------------
def test_session_revocation_and_halt_block_new_requests(tmp_path, monkeypatch):
    import sender as sender_module

    class FakeAuthRevoked(Exception):
        pass

    monkeypatch.setattr(sender_module, "_SESSION_BLOCK_ERRORS", (FakeAuthRevoked,))

    store = make_store(tmp_path)
    camp, task = seed_full(store)
    client = FakeClient(error=FakeAuthRevoked())
    result = asyncio.run(execute_task(store, task, client, live=True))
    assert result.status == "blocked"
    # Аккаунт деактивирован в реестре — новые задания на него блокируются
    assert store.get_account(ACCOUNT_A).is_active is False

    # Аварийная остановка блокирует всё, даже полностью легальное задание
    store2 = make_store(tmp_path / "halt")
    _, task2 = seed_full(store2)
    store2.set_halt("спам-сигнал от Telegram")
    client2 = FakeClient()
    result2 = asyncio.run(execute_task(store2, task2, client2, live=True))
    assert result2.status == "blocked"
    assert "HALT" in result2.reason or "остановка" in result2.reason.lower()
    assert client2.calls == []


# ----------------------------------------------------------------------
# 9. Изменение утверждённого содержания — на повторное утверждение
# ----------------------------------------------------------------------
def test_change_after_approval_requires_reapproval(tmp_path):
    store = make_store(tmp_path)
    camp, task = seed_full(store)

    # Меняем утверждённый текст после постановки в очередь
    updated = update_campaign_fields(store, camp.id, text="Другой текст")
    assert updated.status == "needs_reapproval"
    task_q = store.get_task(task.id)
    assert task_q.status == "needs_approval"

    # Отправка блокируется до повторного утверждения
    client = FakeClient()
    result = asyncio.run(execute_task(store, task_q, client, live=True))
    assert result.status == "needs_approval"
    assert client.calls == []

    # Смена отправителя тоже возвращает на утверждение
    camp2, task2 = seed_full(store, account=ACCOUNT_A, text="v2")
    updated2 = update_campaign_fields(store, camp2.id,
                                      assignments={str(CHAT_ID): ACCOUNT_B})
    assert updated2.status == "needs_reapproval"
    assert store.get_task(task2.id).status == "needs_approval"


# ----------------------------------------------------------------------
# Регрессия: при установленном telethon кортежи ошибок не пустые
# ----------------------------------------------------------------------
def test_telethon_error_tuples_not_empty():
    import sender as sender_module
    try:
        import telethon  # noqa: F401
    except ImportError:
        pytest.skip("telethon не установлен")
    assert sender_module._SESSION_BLOCK_ERRORS, "_SESSION_BLOCK_ERRORS пуст — импорт ошибок сломан"
    assert sender_module._PERMISSION_BLOCK_ERRORS, "_PERMISSION_BLOCK_ERRORS пуст — импорт ошибок сломан"
    from telethon.errors import AuthKeyUnregisteredError
    assert issubclass(AuthKeyUnregisteredError, sender_module._SESSION_BLOCK_ERRORS)


# ----------------------------------------------------------------------
# Дополнительно: dry-run по умолчанию не трогает «Telegram»
# ----------------------------------------------------------------------
def test_dry_run_does_not_call_client(tmp_path):
    store = make_store(tmp_path)
    _, task = seed_full(store)
    client = FakeClient()
    result = asyncio.run(execute_task(store, task, client, live=False))
    assert result.status == "sent"
    assert client.calls == []
    assert store.get_task(task.id).dry_run is True