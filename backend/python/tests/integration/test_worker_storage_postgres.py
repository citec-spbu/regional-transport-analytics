import os
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from graph_service.config import StorageSettings
from graph_service.db.connection import create_pool
from graph_service.db.migrate import migrate
from graph_service.db.osm_cache import PostgresOsmCacheRepository
from graph_service.db.postgres_repository import PostgresWorkerRepository
from tests.storage_contract import OsmCacheContract, WorkerStorageContract, start, result

pytestmark = pytest.mark.postgres


@pytest.fixture
def storage_pool():
    dsn = os.getenv("WORKER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("Set WORKER_TEST_DATABASE_DSN to an isolated rta_worker_test_* database")
    # Close setup connection before opening the pool. Tests never use the app DSN.
    with psycopg.connect(dsn, autocommit=True) as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]
        if not name.startswith("rta_worker_test_"):
            pytest.fail("Refusing schema reset: test database name must start with rta_worker_test_")
        conn.execute("DROP SCHEMA IF EXISTS worker CASCADE")
        conn.execute("CREATE SCHEMA worker")
    migrate(dsn)
    try:
        with create_pool(StorageSettings(dsn=dsn, pool_min_size=1, pool_max_size=1)) as pool:
            pool.wait(timeout=5)
            yield pool
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS worker CASCADE")


class TestPostgresWorkerStorage(WorkerStorageContract):
    @pytest.fixture
    def repository(self, storage_pool):
        return PostgresWorkerRepository(storage_pool)

    def test_new_repository_instance_reads_stored_result(self, repository, storage_pool):
        command = start()
        repository.accept_start(command)
        repository.start_branch(command.job_id, "road", command.message_id)
        event = repository.complete_branch(result(command, "road"), command.message_id)
        recreated = PostgresWorkerRepository(storage_pool)
        assert recreated.response_events(command.job_id, command.message_id)[0].message_id == event.message_id

    def test_concurrent_duplicates_register_once(self, repository, storage_pool):
        storage_pool.resize(min_size=1, max_size=4)
        command = start()
        with ThreadPoolExecutor(max_workers=4) as executor:
            receipts = list(executor.map(repository.accept_start, [command] * 8))
        assert sum(r.disposition == "accepted" for r in receipts) == 1
        assert len(repository.get_job(command.job_id)["commands"]) == 1
        assert len(repository.get_job(command.job_id)["branches"]) == 2

    def test_atomicity_with_autocommit_pool(self, repository, storage_pool):
        with storage_pool.connection() as conn:
            conn.autocommit = True
        self.test_result_and_branch_are_rolled_back_together(repository)


class TestPostgresOsmCache(OsmCacheContract):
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
