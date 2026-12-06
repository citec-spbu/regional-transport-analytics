import asyncio

import pytest

from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from tests.worker_recovery_support import RECOVERY_SCENARIOS


@pytest.mark.parametrize("scenario", RECOVERY_SCENARIOS, ids=lambda fn: fn.__name__)
def test_memory_worker_recovery(scenario):
    repository = MemoryWorkerRepository()
    asyncio.run(scenario(repository, reopen=lambda: repository))
