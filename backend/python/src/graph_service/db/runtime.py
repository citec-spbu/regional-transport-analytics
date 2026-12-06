"""Application-owned storage lifecycle; PostgreSQL errors never fall back to memory."""

from contextlib import asynccontextmanager

from graph_service.config import StorageSettings
from graph_service.db.async_utils import run_blocking
from graph_service.db.connection import create_pool
from graph_service.db.memory_worker_repository import MemoryWorkerRepository
from graph_service.db.migrate import MigrationError, load_migrations
from graph_service.db.postgres_repository import PostgresWorkerRepository


def check_schema(pool):
    expected = [(version, name, checksum) for version, name, checksum, _ in load_migrations()]
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT version, filename, checksum FROM worker.schema_migrations ORDER BY version"
        ).fetchall()
    actual = [(row["version"], row["filename"], row["checksum"]) for row in rows]
    if actual != expected:
        raise MigrationError("Worker schema is outdated or changed; run the explicit migration command")


@asynccontextmanager
async def open_worker_repository(settings: StorageSettings):
    if settings.backend == "memory":
        yield MemoryWorkerRepository()
        return
    pool = create_pool(settings)
    try:
        await run_blocking(pool.open)
        await run_blocking(pool.wait, timeout=settings.pool_timeout_sec)
        await run_blocking(check_schema, pool)
        yield PostgresWorkerRepository(pool)
    finally:
        await run_blocking(pool.close)
