"""Requires an explicit, disposable DB named rta_worker_test_*; never uses the app DSN."""

import os
import uuid

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
import pytest

from graph_service.config import StorageSettings
from graph_service.db.bootstrap import bootstrap
from graph_service.db.connection import create_pool
from graph_service.db.migrate import MigrationError, load_migrations, migrate

pytestmark = pytest.mark.postgres


@pytest.fixture
def database():
    dsn = os.getenv("WORKER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("Set WORKER_TEST_DATABASE_DSN to an isolated rta_worker_test_* database")
    with psycopg.connect(dsn, autocommit=True) as conn:
        name, username = conn.execute("SELECT current_database(), current_user").fetchone()
        if not name.startswith("rta_worker_test_"):
            pytest.fail("Refusing schema reset: test database name must start with rta_worker_test_")
        conn.execute("DROP SCHEMA IF EXISTS worker CASCADE")
        conn.execute("CREATE SCHEMA worker")
        yield dsn, conn, username
        conn.execute("DROP SCHEMA IF EXISTS worker CASCADE")


def test_migrations_repeat_and_leave_public_tables_untouched(database):
    dsn, conn, _ = database
    sentinel = "storage_sentinel_" + uuid.uuid4().hex
    conn.execute(sql.SQL("CREATE TABLE public.{} (value INTEGER)").format(sql.Identifier(sentinel)))
    try:
        assert migrate(dsn) == ["0001_worker_storage.sql"]
        assert migrate(dsn) == []
        assert conn.execute("SELECT count(*) FROM worker.schema_migrations").fetchone()[0] == 1
        assert len(conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'worker'").fetchall()) == 6
        assert conn.execute("SELECT to_regclass(%s)", ("public." + sentinel,)).fetchone()[0] is not None
    finally:
        conn.execute(sql.SQL("DROP TABLE public.{}").format(sql.Identifier(sentinel)))


def test_changed_applied_migration_is_rejected(database, tmp_path):
    dsn, conn, _ = database
    migrate(dsn)
    _, name, _, content = load_migrations()[0]
    (tmp_path / name).write_text(content + "\n-- changed\n", encoding="utf-8")
    with pytest.raises(MigrationError, match="changed"):
        migrate(dsn, tmp_path)
    assert conn.execute("SELECT count(*) FROM worker.schema_migrations").fetchone()[0] == 1


def test_failed_file_rolls_back_ddl_and_version(database, tmp_path):
    dsn, conn, _ = database
    (tmp_path / "0001_failure.sql").write_text(
        "CREATE TABLE worker.must_rollback (id INTEGER); SELECT 1 / 0;", encoding="utf-8"
    )
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(dsn, tmp_path)
    assert conn.execute("SELECT to_regclass('worker.must_rollback')").fetchone()[0] is None
    assert conn.execute("SELECT count(*) FROM worker.schema_migrations").fetchone()[0] == 0


def test_schema_constraints_and_early_cancel(database):
    dsn, conn, _ = database
    migrate(dsn)
    job = uuid.uuid4()
    conn.execute("INSERT INTO worker.jobs (job_id, cancel_requested_at) VALUES (%s, now())", (job,))
    assert conn.execute("SELECT request_payload FROM worker.jobs WHERE job_id = %s", (job,)).fetchone()[0] is None
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO worker.job_transports (job_id, transport_type) VALUES (%s, 'road')", (uuid.uuid4(),))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO worker.job_transports (job_id, transport_type) VALUES (%s, 'sea')", (job,))
    conn.execute("INSERT INTO worker.job_transports (job_id, transport_type) VALUES (%s, 'road')", (job,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO worker.job_transports (job_id, transport_type) VALUES (%s, 'road')", (job,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE worker.job_transports SET status = 'completed' WHERE job_id = %s", (job,))


def test_missing_json_fields_and_cross_job_events_are_rejected(database):
    dsn, conn, _ = database
    migrate(dsn)
    job, other_job, command = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn.execute("INSERT INTO worker.jobs (job_id) VALUES (%s), (%s)", (job, other_job))
    params = (command, job, Jsonb({}), "a" * 64)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO worker.received_commands (message_id, job_id, command_type, envelope, envelope_hash) VALUES (%s, %s, 'CANCEL', %s, %s)", params)
    envelope = {"message_id": str(command), "job_id": str(job), "type": "CANCEL", "payload": {}}
    conn.execute("INSERT INTO worker.received_commands (message_id, job_id, command_type, envelope, envelope_hash) VALUES (%s, %s, 'CANCEL', %s, %s)", (command, job, Jsonb(envelope), "a" * 64))
    event = uuid.uuid4()
    body = {"message_id": str(event), "job_id": str(other_job), "type": "STATUS", "payload": {"status": "canceled"}}
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO worker.outgoing_events (message_id, job_id, source_command_id, event_key, event_type, envelope) VALUES (%s, %s, %s, 'cancel', 'STATUS', %s)", (event, other_job, command, Jsonb(body)))
    body["job_id"] = str(job)
    conn.execute("INSERT INTO worker.outgoing_events (message_id, job_id, source_command_id, event_key, event_type, envelope) VALUES (%s, %s, %s, 'cancel', 'STATUS', %s)", (event, job, command, Jsonb(body)))


@pytest.mark.parametrize("payload", [{}, {"elements": None}, {"elements": {}}])
def test_cache_requires_array(database, payload):
    dsn, conn, _ = database
    migrate(dsn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO worker.osm_cache (cache_key, query_type, query_text, format_version, bounds, payload, expires_at) VALUES (%s, 'rail_ways', 'query', 1, '{}', %s, now() + interval '1 day')", ("b" * 64, Jsonb(payload)))


def test_empty_cache_response_and_expiry(database):
    dsn, conn, _ = database
    migrate(dsn)
    conn.execute("INSERT INTO worker.osm_cache (cache_key, query_type, query_text, format_version, bounds, payload, expires_at) VALUES (%s, 'rail_ways', 'query', 1, '{}', '{\"elements\": []}', now() + interval '1 day')", ("c" * 64,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE worker.osm_cache SET expires_at = fetched_at")


def test_bootstrap_existing_role_keeps_password_and_limits_access(database):
    dsn, conn, _ = database
    role = "rta_worker_" + uuid.uuid4().hex[:16]
    conn.execute("DROP SCHEMA worker")
    try:
        assert bootstrap(dsn, role, "first-local-test-password") is True
        password_before = conn.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,)).fetchone()[0]
        assert bootstrap(dsn, role, "second-password-must-not-be-applied") is False
        assert conn.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,)).fetchone()[0] == password_before
        # Test privileges using SET ROLE, independent of host authentication method.
        sentinel = "protected_" + uuid.uuid4().hex
        conn.execute(sql.SQL("CREATE TABLE public.{} (id INTEGER)").format(sql.Identifier(sentinel)))
        try:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            conn.execute("CREATE TABLE worker.owned_by_worker (id INTEGER)")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql.SQL("SELECT * FROM public.{}").format(sql.Identifier(sentinel)))
        finally:
            conn.execute("RESET ROLE")
            conn.execute(sql.SQL("DROP TABLE public.{}").format(sql.Identifier(sentinel)))
    finally:
        conn.execute("DROP SCHEMA IF EXISTS worker CASCADE")
        conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_pool_returns_connections_after_rollback(database):
    dsn, _, _ = database
    migrate(dsn)
    settings = StorageSettings(dsn=dsn, pool_min_size=1, pool_max_size=1)
    with create_pool(settings) as pool:
        pool.wait(timeout=5)
        with pytest.raises(psycopg.errors.DivisionByZero):
            with pool.connection() as conn:
                conn.execute("SELECT 1 / 0")
        with pool.connection() as conn:
            assert conn.execute("SELECT 42 AS answer").fetchone()["answer"] == 42
