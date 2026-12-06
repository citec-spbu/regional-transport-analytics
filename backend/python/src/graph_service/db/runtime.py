"""Application-owned storage/cache lifecycle; one shared pool, no silent fallback."""

from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace

from graph_service.config import StorageSettings
from graph_service.db.async_utils import run_blocking
from graph_service.db.connection import create_pool
from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.migrate import MigrationError, load_migrations
from graph_service.db.osm_cache import PostgresOsmCacheRepository
from graph_service.db.postgres_repository import PostgresWorkerRepository


@dataclass
class StorageResources:
    repository: object
    osm_cache: object = None
    pool: object = field(default=None, repr=False)


def check_schema(pool):
    expected = [(version, name, checksum) for version, name, checksum, _ in load_migrations()]
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT version, filename, checksum FROM worker.schema_migrations ORDER BY version"
        ).fetchall()
    actual = [(row["version"], row["filename"], row["checksum"]) for row in rows]
    if actual != expected:
        raise MigrationError("Worker schema is outdated or changed; run the explicit migration command")


def _resources(settings, offline_mode):
    use_cache = settings.osm_cache_backend == "postgres" and not offline_mode
    needs_pool = settings.backend == "postgres" or use_cache
    pool = create_pool(settings) if needs_pool else None
    repository = PostgresWorkerRepository(pool) if settings.backend == "postgres" else MemoryWorkerRepository()
    cache = PostgresOsmCacheRepository(pool) if use_cache else None
    return StorageResources(repository, cache, pool)


def _connect(resources, settings):
    if resources.pool is not None:
        resources.pool.open()
        resources.pool.wait(timeout=settings.pool_timeout_sec)
        check_schema(resources.pool)


def _close(resources):
    if resources.pool is not None:
        resources.pool.close()


@asynccontextmanager
async def open_worker_resources(settings: StorageSettings, offline_mode=False):
    resources = _resources(settings, offline_mode)
    try:
        await run_blocking(_connect, resources, settings)
        yield resources
    finally:
        await run_blocking(_close, resources)


@asynccontextmanager
async def open_worker_repository(settings: StorageSettings):
    """Compatibility entry point for callers that only need the worker repository."""
    async with open_worker_resources(replace(settings, osm_cache_backend="file")) as resources:
        yield resources.repository


@contextmanager
def open_analysis_cache(settings: StorageSettings, offline_mode=False):
    """Standalone analysis has no job store. Open a pool only for its online PG cache."""
    settings = replace(settings, backend="memory")
    resources = _resources(settings, offline_mode)
    try:
        _connect(resources, settings)
        yield resources.osm_cache
    finally:
        _close(resources)
