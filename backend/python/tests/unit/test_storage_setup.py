"""Configuration errors and invalid migration histories must fail before SQL runs."""

import hashlib
import pytest

from graph_service.config import StorageSettings
from graph_service.db.migrate import MigrationError, load_migrations


@pytest.mark.parametrize("settings", [
    {"backend": "unknown"},
    {"osm_cache_backend": "unknown"},
    {"pool_min_size": 3, "pool_max_size": 2},
    {"pool_min_size": 0},
    {"connect_timeout_sec": 0},
    {"pool_timeout_sec": 0},
    {"osm_cache_ttl_seconds": 0},
])
def test_invalid_storage_configuration(settings):
    with pytest.raises(ValueError):
        StorageSettings(**settings)


def test_storage_settings_read_environment_without_exposing_dsn(monkeypatch):
    monkeypatch.setenv("WORKER_DATABASE_DSN", "postgresql://worker:private-password@localhost/db")
    monkeypatch.setenv("WORKER_DB_POOL_MAX_SIZE", "6")
    settings = StorageSettings()
    assert settings.pool_max_size == 6
    assert "private-password" not in repr(settings)
    assert "private-password" in settings.require_dsn()


def test_missing_dsn_fails_explicitly():
    with pytest.raises(ValueError, match="WORKER_DATABASE_DSN"):
        StorageSettings(dsn="").require_dsn()


@pytest.mark.parametrize("filenames", [
    [], ["0002_start.sql"], ["0001_a.sql", "0001_b.sql"],
    ["0001_a.sql", "0003_b.sql"], ["migration.sql"],
])
def test_invalid_migration_sequence(tmp_path, filenames):
    for name in filenames:
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError):
        load_migrations(tmp_path)


def test_migration_bytes_define_checksum(tmp_path):
    content = b"SELECT 1;\n"
    (tmp_path / "0001_start.sql").write_bytes(content)
    assert load_migrations(tmp_path) == [(1, "0001_start.sql", hashlib.sha256(content).hexdigest(), content.decode())]


def test_packaged_migrations_are_available_outside_project_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    migrations = load_migrations()
    assert migrations[0][1] == "0001_worker_storage.sql"
    assert "CREATE TABLE worker.jobs" in migrations[0][3]
