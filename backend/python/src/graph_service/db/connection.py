"""Synchronous pool; async callers run a complete operation with asyncio.to_thread."""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from graph_service.config import StorageSettings


def create_pool(settings: StorageSettings) -> ConnectionPool:
    """Return a closed pool. Its owner must explicitly open/wait and close it."""
    return ConnectionPool(
        conninfo=settings.require_dsn(),
        min_size=settings.pool_min_size,
        max_size=settings.pool_max_size,
        timeout=settings.pool_timeout_sec,
        open=False,
        kwargs={
            "row_factory": dict_row,
            "connect_timeout": settings.connect_timeout_sec,
            "application_name": "graph-service",
            "options": "-c search_path=worker,pg_catalog -c statement_timeout=30000 -c lock_timeout=10000",
        },
    )
