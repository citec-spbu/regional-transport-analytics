"""Explicit admin operation; works with an existing PostgreSQL volume."""

import psycopg
from psycopg import sql


def bootstrap(admin_dsn: str, role: str, password: str) -> bool:
    """Create a restricted login/schema. Never reset an existing role's password."""
    if not role or len(role.encode("utf-8")) > 63 or not password:
        raise ValueError("A role name (up to 63 bytes) and nonempty password are required")
    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '10s'")
            conn.execute("SELECT pg_advisory_xact_lock(1381253463, 2)")
            existing = conn.execute(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = %s",
                (role,),
            ).fetchone()
            if existing is not None and (not existing[0] or any(existing[1:])):
                raise ValueError("Existing worker role must be a nonprivileged login")
            owner = conn.execute(
                "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'worker'"
            ).fetchone()
            if owner is not None and owner[0] != role:
                raise ValueError("Existing worker schema belongs to another role; ownership was not changed")
            if existing is None:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(
                    sql.Identifier(role), sql.Literal(password),
                ))
            database = conn.execute("SELECT current_database()").fetchone()[0]
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), sql.Identifier(role)))
            if owner is None:
                conn.execute(sql.SQL("CREATE SCHEMA worker AUTHORIZATION {}").format(sql.Identifier(role)))
            conn.execute("REVOKE ALL ON SCHEMA worker FROM PUBLIC")
    return existing is None
