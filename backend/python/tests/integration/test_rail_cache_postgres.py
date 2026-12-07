import pytest
import asyncio
import os

from graph_service.db.osm_cache import PostgresOsmCacheRepository
from tests.integration.test_worker_storage_postgres import storage_pool
from tests.rail_cache_contract import RailCacheContract
from graph_service.db.postgres_repository import PostgresWorkerRepository
from tests.worker_cache_support import exercise_worker_cache, exercise_cache_failure
from graph_service.config import StorageSettings
from graph_service.db.runtime import open_worker_resources

pytestmark = pytest.mark.postgres


class TestRailPostgresCache(RailCacheContract):
    @pytest.fixture
    def cache(self, storage_pool):
        return PostgresOsmCacheRepository(storage_pool)

    @pytest.fixture
    def expire_cache(self, storage_pool):
        def expire():
            with storage_pool.connection() as conn:
                conn.execute("""
                    UPDATE worker.osm_cache SET
                        fetched_at = now() - interval '2 days', expires_at = now() - interval '1 day'
                """)
        return expire


def test_real_worker_reuses_postgres_osm_cache_for_new_job(storage_pool, tmp_path):
    asyncio.run(exercise_worker_cache(PostgresWorkerRepository(storage_pool),
                                     PostgresOsmCacheRepository(storage_pool), tmp_path))


@pytest.mark.parametrize("failure", ["get", "put"])
def test_real_worker_cache_failure_leaves_command_uncommitted(storage_pool, tmp_path, failure):
    asyncio.run(exercise_cache_failure(PostgresWorkerRepository(storage_pool),
                                     PostgresOsmCacheRepository(storage_pool), tmp_path, failure))


def test_runtime_factory_connects_worker_and_cache_to_same_pool(storage_pool, tmp_path):
    storage_pool.close()
    settings = StorageSettings(backend="postgres", osm_cache_backend="postgres",
                               dsn=os.environ["WORKER_TEST_DATABASE_DSN"], pool_min_size=1, pool_max_size=1)
    async def scenario():
        async with open_worker_resources(settings, offline_mode=False) as resources:
            assert resources.repository.pool is resources.osm_cache.pool
            await exercise_worker_cache(resources.repository, resources.osm_cache, tmp_path)
    asyncio.run(scenario())
