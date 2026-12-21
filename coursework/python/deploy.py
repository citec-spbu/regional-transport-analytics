"""Prepare the existing Compose database and start the full PostgreSQL-backed stack."""

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.yaml"
OVERRIDE = ROOT / "backend/python/compose.worker-storage.yaml"


def run(*args, env=None, capture=False):
    return subprocess.run(args, cwd=ROOT, env=env, check=True,
                          text=True, capture_output=capture)


def main():
    if not (ROOT / ".env").is_file():
        raise ValueError("Create and fill the root .env from .env.example first")
    worker_password = os.getenv("WORKER_DB_PASSWORD")
    if not worker_password:
        raise ValueError("Export WORKER_DB_PASSWORD for the restricted worker role")
    role = os.getenv("WORKER_DB_ROLE", "graph_worker")
    # libpq keyword values have quoting rules; restrict generated identifiers here.
    if not role.replace("_", "").isalnum():
        raise ValueError("WORKER_DB_ROLE must contain only letters, digits and underscore")

    base = ["docker", "compose", "--env-file", str(ROOT / ".env"), "-f", str(COMPOSE)]
    config = json.loads(run(*base, "config", "--format", "json", capture=True).stdout)
    db_env = config["services"]["postgres"]["environment"]
    dbname, admin, admin_password = (db_env[key] for key in
                                     ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"))
    if not all((dbname, admin, admin_password)):
        raise ValueError("PostgreSQL credentials in .env must be nonempty")
    admin_dsn = f"host=postgres port=5432 dbname={dbname} user={admin}"
    worker_dsn = f"host=postgres port=5432 dbname={dbname} user={role}"

    run(*base, "up", "-d", "--build", "--wait", "--wait-timeout", "180",
        "postgres", "kafka", "minio")
    run(*base, "up", "-d", "kafka-init")
    run(*base, "build", "graph-service")

    bootstrap_env = dict(os.environ, WORKER_ADMIN_DATABASE_DSN=admin_dsn,
                         WORKER_DB_ROLE=role, WORKER_DB_PASSWORD=worker_password,
                         PGPASSWORD=admin_password)
    run(*base, "run", "--rm", "--no-deps", "-e", "WORKER_ADMIN_DATABASE_DSN",
        "-e", "WORKER_DB_ROLE", "-e", "WORKER_DB_PASSWORD", "-e", "PGPASSWORD",
        "graph-service", "python", "-m", "graph_service.db", "bootstrap", env=bootstrap_env)

    migrate_env = dict(os.environ, WORKER_DATABASE_DSN=worker_dsn,
                       PGPASSWORD=worker_password)
    run(*base, "run", "--rm", "--no-deps", "-e", "WORKER_DATABASE_DSN",
        "-e", "PGPASSWORD", "graph-service", "python", "-m", "graph_service.db", "migrate",
        env=migrate_env)

    # The override reads these environment variables during Compose interpolation.
    start_env = dict(os.environ, WORKER_CONTAINER_DATABASE_DSN=worker_dsn,
                     WORKER_DB_PASSWORD=worker_password)
    run(*base, "-f", str(OVERRIDE), "up", "-d", "--build", "--wait",
        "--wait-timeout", "180", env=start_env)
    print("Services ready: http://localhost:5173 ; API: http://localhost:8080/healthz")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        # Do not expose libpq strings or passwords from subprocess exception text.
        print(f"Deployment failed ({type(exc).__name__}); check Docker and configuration.", file=sys.stderr)
        raise SystemExit(1)
