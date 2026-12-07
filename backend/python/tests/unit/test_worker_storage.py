from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.osm_cache import MemoryOsmCacheRepository
from tests.storage_contract import OsmCacheContract, WorkerStorageContract, start


class TestMemoryWorkerStorage(WorkerStorageContract):
    @pytest.fixture
    def repository(self):
        return MemoryWorkerRepository()

    def test_concurrent_duplicates_register_once(self, repository):
        command = start()
        with ThreadPoolExecutor(max_workers=4) as executor:
            receipts = list(executor.map(repository.accept_start, [command] * 8))
        assert sum(r.disposition == "accepted" for r in receipts) == 1
        assert len(repository.get_job(command.job_id)["commands"]) == 1
        assert len(repository.get_job(command.job_id)["branches"]) == 2


class TestMemoryOsmCache(OsmCacheContract):
    @pytest.fixture
    def clock(self):
        return [datetime.now(timezone.utc)]

    @pytest.fixture
    def cache(self, clock):
        return MemoryOsmCacheRepository(clock=lambda: clock[0])

    @pytest.fixture
    def expire_cache(self, clock):
        def expire():
            clock[0] += timedelta(seconds=120)
        return expire
