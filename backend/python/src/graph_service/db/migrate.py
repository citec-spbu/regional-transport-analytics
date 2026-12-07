"""Forward-only, transactional SQL migrations owned by the Python service."""

import hashlib
import re
from importlib.resources import files
from pathlib import Path
from typing import Optional

import psycopg


class MigrationError(RuntimeError):
    pass


def load_migrations(directory: Optional[Path] = None) -> list[tuple[int, str, str, str]]:
    root = directory if directory is not None else files("graph_service.db").joinpath("migrations")
    migrations = []
    for path in root.iterdir():
        if not path.name.endswith(".sql"):
            continue
        match = re.fullmatch(r"(\d{4})_[a-z0-9_]+\.sql", path.name)
        if match is None:
            raise MigrationError(f"Invalid migration filename: {path.name}")
        content = path.read_bytes()
        migrations.append((int(match[1]), path.name, hashlib.sha256(content).hexdigest(), content.decode("utf-8")))
    migrations.sort()
    if not migrations or [item[0] for item in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("Migration versions must be unique and contiguous, starting at 0001")
    return migrations


def migrate(dsn: str, directory: Optional[Path] = None) -> list[str]:
    migrations = load_migrations(directory)
    applied_now = []
    # One session owns the advisory lock across the per-file transactions.
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
        conn.execute("SET statement_timeout = '30s'")
        conn.execute("SET lock_timeout = '10s'")
        conn.execute("SELECT pg_advisory_lock(1381253463, 1)")
        try:
            if conn.execute("SELECT to_regnamespace('worker')").fetchone()[0] is None:
                raise MigrationError("Schema worker is missing: run the admin bootstrap first")
            with conn.transaction():
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS worker.schema_migrations (
                        version INTEGER PRIMARY KEY,
                        filename TEXT NOT NULL,
                        checksum TEXT NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                """)
            applied = conn.execute(
                "SELECT version, filename, checksum FROM worker.schema_migrations ORDER BY version"
            ).fetchall()
            if [row[0] for row in applied] != list(range(1, len(applied) + 1)):
                raise MigrationError("Applied migration history is not contiguous")
            expected = {version: (name, checksum) for version, name, checksum, _ in migrations}
            # Validate the entire existing history before applying any new file.
            for version, name, checksum in applied:
                if expected.get(version) != (name, checksum):
                    raise MigrationError(f"Applied migration {version:04d} is missing or changed")
            for version, name, checksum, content in migrations[len(applied):]:
                with conn.transaction():
                    conn.execute(content)
                    conn.execute(
                        "INSERT INTO worker.schema_migrations (version, filename, checksum) VALUES (%s, %s, %s)",
                        (version, name, checksum),
                    )
                applied_now.append(name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(1381253463, 1)")
    return applied_now
