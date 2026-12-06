"""PostgreSQL adapter for the shared transactional worker operations."""

from contextlib import contextmanager

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from graph_service.db.storage_models import StoredEvent
from graph_service.db.worker_repository import WorkerRepository


class PostgresSession:
    def __init__(self, cursor, job: dict):
        self.cursor = cursor
        self.job = job
        self.job_id = job["job_id"]

    def register_command(self, command: dict, checksum: str) -> tuple[dict, bool]:
        self.cursor.execute("""
            INSERT INTO worker.received_commands
                (message_id, job_id, command_type, envelope, envelope_hash)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (message_id) DO NOTHING RETURNING *
        """, (command["message_id"], self.job_id, command["type"], Jsonb(command), checksum))
        inserted = self.cursor.fetchone()
        if inserted is not None:
            return inserted, True
        self.cursor.execute("SELECT * FROM worker.received_commands WHERE message_id = %s", (command["message_id"],))
        return self.cursor.fetchone(), False

    def commands(self) -> list[dict]:
        return self.cursor.execute(
            "SELECT * FROM worker.received_commands WHERE job_id = %s ORDER BY created_at, message_id",
            (self.job_id,),
        ).fetchall()

    def set_command_status(self, message_id, status, reason=None):
        self.cursor.execute("""
            UPDATE worker.received_commands SET status = %s, rejection_reason = %s, updated_at = now()
            WHERE job_id = %s AND message_id = %s
        """, (status, reason, self.job_id, message_id))

    def set_request(self, payload, checksum):
        self.job = self.cursor.execute("""
            UPDATE worker.jobs SET request_payload = %s, request_hash = %s, updated_at = now()
            WHERE job_id = %s RETURNING *
        """, (Jsonb(payload), checksum, self.job_id)).fetchone()

    def set_canceled(self):
        self.job = self.cursor.execute("""
            UPDATE worker.jobs SET cancel_requested_at = coalesce(cancel_requested_at, now()), updated_at = now()
            WHERE job_id = %s RETURNING *
        """, (self.job_id,)).fetchone()

    def branches(self):
        return self.cursor.execute(
            "SELECT * FROM worker.job_transports WHERE job_id = %s ORDER BY transport_type", (self.job_id,),
        ).fetchall()

    def add_branch(self, transport):
        self.cursor.execute("""
            INSERT INTO worker.job_transports (job_id, transport_type) VALUES (%s, %s)
            ON CONFLICT (job_id, transport_type) DO NOTHING
        """, (self.job_id, transport))

    def update_branch(self, transport, **values):
        allowed = {"status", "started_at", "finished_at", "attempt_count", "error_code", "error_message"}
        if not values or not values.keys() <= allowed:
            raise ValueError("Invalid branch update fields")
        assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(key)) for key in values)
        self.cursor.execute(sql.SQL("""
            UPDATE worker.job_transports SET {}, updated_at = now()
            WHERE job_id = %s AND transport_type = %s
        """).format(assignments), (*values.values(), self.job_id, transport))

    def events(self):
        return self.cursor.execute(
            "SELECT * FROM worker.outgoing_events WHERE job_id = %s ORDER BY sequence_no", (self.job_id,),
        ).fetchall()

    def add_event(self, key, envelope, command_id):
        self.cursor.execute("""
            INSERT INTO worker.outgoing_events
                (message_id, job_id, source_command_id, transport_type, event_key, event_type, envelope)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (job_id, event_key) DO NOTHING
        """, (envelope["message_id"], self.job_id, command_id, envelope.get("transport_type"),
              key, envelope["type"], Jsonb(envelope)))
        return self.cursor.execute(
            "SELECT * FROM worker.outgoing_events WHERE job_id = %s AND event_key = %s", (self.job_id, key),
        ).fetchone()

    def set_delivery(self, key, status, error=None):
        self.cursor.execute("""
            UPDATE worker.outgoing_events
            SET delivery_status = %s, last_error = %s,
                sent_at = CASE WHEN %s = 'sent' THEN now() ELSE sent_at END
            WHERE job_id = %s AND event_key = %s
        """, (status, error, status, self.job_id, key))


class PostgresWorkerRepository(WorkerRepository):
    """Does not own the supplied pool. Close it only after all worker threads stop."""

    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    @contextmanager
    def _session(self, job_id, create=False):
        # Explicit transaction preserves atomicity even for an autocommit-enabled pool.
        with self.pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
            if create:
                cursor.execute("INSERT INTO worker.jobs (job_id) VALUES (%s) ON CONFLICT DO NOTHING", (job_id,))
            job = cursor.execute("SELECT * FROM worker.jobs WHERE job_id = %s FOR UPDATE", (job_id,)).fetchone()
            yield PostgresSession(cursor, job) if job is not None else None

    def pending_events(self, limit=100, after_sequence=0):
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if not isinstance(after_sequence, int) or isinstance(after_sequence, bool) or after_sequence < 0:
            raise ValueError("after_sequence must be a nonnegative integer")
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cursor:
            rows = cursor.execute("""
                SELECT * FROM worker.outgoing_events WHERE delivery_status = 'pending' AND sequence_no > %s
                ORDER BY sequence_no LIMIT %s
            """, (after_sequence, limit)).fetchall()
            return [StoredEvent.from_row(row) for row in rows]
