"""Database preparation CLI. Does not start or modify the Kafka worker."""

import argparse
import getpass
import os
import sys

from graph_service.config import StorageSettings
from graph_service.db.bootstrap import bootstrap
from graph_service.db.connection import create_pool
from graph_service.db.migrate import migrate


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and check the Python worker database")
    parser.add_argument("command", choices=("bootstrap", "migrate", "check"))
    args = parser.parse_args()
    try:
        if args.command == "bootstrap":
            admin_dsn = os.getenv("WORKER_ADMIN_DATABASE_DSN", "")
            if not admin_dsn:
                raise ValueError("WORKER_ADMIN_DATABASE_DSN is required for bootstrap")
            role = os.getenv("WORKER_DB_ROLE", "graph_worker")
            password = os.getenv("WORKER_DB_PASSWORD") or getpass.getpass("Worker database password: ")
            created = bootstrap(admin_dsn, role, password)
            print("Worker schema ready; " + ("login created" if created else "existing password unchanged"))
        elif args.command == "migrate":
            applied = migrate(StorageSettings().require_dsn())
            print("Applied: " + ", ".join(applied) if applied else "Database migrations are up to date")
        else:
            settings = StorageSettings()
            with create_pool(settings) as pool:
                pool.wait(timeout=settings.pool_timeout_sec)
                with pool.connection() as conn:
                    server = conn.execute("SELECT current_user AS username, current_setting('server_version') AS version").fetchone()
                    count = conn.execute("SELECT count(*) AS count FROM worker.schema_migrations").fetchone()["count"]
            print(f"PostgreSQL {server['version']}; user={server['username']}; applied migrations={count}")
    except Exception as exc:
        # Connection errors may include credentials supplied in DSNs. Do not echo them.
        print(f"Database command failed ({type(exc).__name__}). Check connection, bootstrap and migrations; DSN was not printed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
