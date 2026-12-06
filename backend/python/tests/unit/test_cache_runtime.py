import asyncio
from contextlib import contextmanager
import json
from unittest.mock import patch

import pytest

from graph_service.config import StorageSettings, config
from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.osm_cache import MemoryOsmCacheRepository, PostgresOsmCacheRepository
from graph_service.db.postgres_repository import PostgresWorkerRepository
from graph_service.db.runtime import open_worker_resources, open_worker_repository, open_analysis_cache
from tests.rail_cache_contract import BBOX, overpass_response
from tests.worker_cache_support import exercise_worker_cache, exercise_cache_failure


class Pool:
    def __init__(self):
        self.open_calls = 0
        self.close_calls = 0
    def open(self): self.open_calls += 1
    def wait(self, **kwargs): pass
    def close(self): self.close_calls += 1


def test_worker_and_cache_share_one_pool():
    pool = Pool()
    settings = StorageSettings(backend="postgres", osm_cache_backend="postgres", dsn="unused")
    async def scenario():
        with patch("graph_service.db.runtime.create_pool", return_value=pool) as factory, \
             patch("graph_service.db.runtime.check_schema"):
            async with open_worker_resources(settings) as resources:
                assert isinstance(resources.repository, PostgresWorkerRepository)
                assert isinstance(resources.osm_cache, PostgresOsmCacheRepository)
                assert resources.repository.pool is resources.osm_cache.pool is pool
                assert factory.call_count == 1
    asyncio.run(scenario())
    assert pool.open_calls == pool.close_calls == 1


def test_cache_can_use_postgres_with_memory_jobs():
    pool = Pool()
    settings = StorageSettings(backend="memory", osm_cache_backend="postgres", dsn="unused")
    async def scenario():
        with patch("graph_service.db.runtime.create_pool", return_value=pool), patch("graph_service.db.runtime.check_schema"):
            async with open_worker_resources(settings) as resources:
                assert isinstance(resources.repository, MemoryWorkerRepository)
                assert resources.osm_cache.pool is pool
    asyncio.run(scenario())
    assert pool.close_calls == 1


def test_offline_memory_mode_does_not_need_cache_database():
    settings = StorageSettings(backend="memory", osm_cache_backend="postgres", dsn="")
    async def scenario():
        with patch("graph_service.db.runtime.create_pool", side_effect=AssertionError("Unexpected database")):
            async with open_worker_resources(settings, offline_mode=True) as resources:
                assert resources.osm_cache is None and resources.pool is None
            async with open_worker_repository(settings) as repository:
                assert isinstance(repository, MemoryWorkerRepository)
    asyncio.run(scenario())
    with patch("graph_service.db.runtime.create_pool", side_effect=AssertionError("Unexpected database")):
        with open_analysis_cache(settings, offline_mode=True) as cache:
            assert cache is None


def test_offline_postgres_jobs_still_use_database_without_cache():
    pool = Pool()
    settings = StorageSettings(backend="postgres", osm_cache_backend="postgres", dsn="unused")
    async def scenario():
        with patch("graph_service.db.runtime.create_pool", return_value=pool), patch("graph_service.db.runtime.check_schema"):
            async with open_worker_resources(settings, offline_mode=True) as resources:
                assert resources.repository.pool is pool and resources.osm_cache is None
    asyncio.run(scenario())
    assert pool.close_calls == 1


def test_two_worker_jobs_reuse_osm_inputs(tmp_path):
    asyncio.run(exercise_worker_cache(MemoryWorkerRepository(), MemoryOsmCacheRepository(), tmp_path))


@pytest.mark.parametrize("failure", ["get", "put"])
def test_cache_database_failure_stops_worker(tmp_path, failure):
    asyncio.run(exercise_cache_failure(MemoryWorkerRepository(), MemoryOsmCacheRepository(), tmp_path, failure))


def test_cli_refetch_uses_cache_and_closes_it(tmp_path, monkeypatch):
    import main
    cache = MemoryOsmCacheRepository()
    closed = []
    @contextmanager
    def cache_context(*args, **kwargs):
        try:
            yield cache
        finally:
            closed.append(True)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps({
        "territory_type": "bbox", "bbox": BBOX.to_dict(), "transport_mode": "rail",
        "output_dir": str(tmp_path), "save_artifacts": False, "include_geojson_payload": False,
    }), encoding="utf-8")
    monkeypatch.setattr(config, "osm_offline_mode", False)
    monkeypatch.setattr("sys.argv", ["main.py", "--input-json", str(request_path), "--refetch"])
    with patch("graph_service.db.runtime.open_analysis_cache", side_effect=cache_context), \
         patch("graph_service.algorithms.rail_network_service.query_overpass_json", side_effect=overpass_response) as network:
        with pytest.raises(SystemExit) as exited:
            main.main()
        assert exited.value.code == 0
        assert network.call_count == 2
    assert closed == [True]
