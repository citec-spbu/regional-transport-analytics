import asyncio

import pytest

from graph_service.db.postgres_repository import PostgresWorkerRepository
from tests.integration.test_worker_storage_postgres import storage_pool
from tests.worker_storage_support import exercise_worker_roundtrip

pytestmark = pytest.mark.postgres


def test_worker_stores_before_send_and_replays_both_transports(storage_pool):
    asyncio.run(exercise_worker_roundtrip(PostgresWorkerRepository(storage_pool)))
