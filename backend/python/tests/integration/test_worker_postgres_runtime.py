import asyncio
import os

import pytest

from graph_service.db.postgres_repository import PostgresWorkerRepository
from graph_service.config import StorageSettings
from graph_service.db.connection import create_pool
from tests.integration.test_worker_storage_postgres import storage_pool
from tests.worker_storage_support import exercise_worker_roundtrip
from tests.worker_recovery_support import RECOVERY_SCENARIOS, replay_after_crash
from tests.storage_contract import start, result

pytestmark = pytest.mark.postgres


def test_worker_stores_before_send_and_replays_both_transports(storage_pool):
    asyncio.run(exercise_worker_roundtrip(PostgresWorkerRepository(storage_pool)))


@pytest.mark.parametrize("scenario", RECOVERY_SCENARIOS, ids=lambda fn: fn.__name__)
def test_postgres_worker_recovery(storage_pool, scenario):
    asyncio.run(scenario(PostgresWorkerRepository(storage_pool),
                         reopen=lambda: PostgresWorkerRepository(storage_pool)))


def test_saved_events_survive_closing_and_reopening_the_pool(storage_pool):
    repository = PostgresWorkerRepository(storage_pool)
    command = start()
    repository.accept_start(command)
    saved_ids = set()
    for mode in ("road", "rail"):
        repository.start_branch(command.job_id, mode, command.message_id)
        saved = repository.complete_branch(result(command, mode), command.message_id)
        saved_ids.add(saved.message_id)
    storage_pool.close()
    settings = StorageSettings(dsn=os.environ["WORKER_TEST_DATABASE_DSN"], pool_min_size=1, pool_max_size=1)
    with create_pool(settings) as fresh_pool:
        fresh_pool.wait(timeout=5)
        fresh_repository = PostgresWorkerRepository(fresh_pool)
        asyncio.run(replay_after_crash(fresh_repository, command, saved_ids, reopen=None))
