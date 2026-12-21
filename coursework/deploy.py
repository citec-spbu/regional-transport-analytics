"""Convenience wrapper for the single root Compose deployment."""

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if not (ROOT / ".env").is_file():
        print("Create and fill the root .env from .env.example first", file=sys.stderr)
        return 1
    try:
        subprocess.run(
            ["docker", "compose", "up", "-d", "--build", "--wait", "--wait-timeout", "180"],
            cwd=ROOT, check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        print("Deployment failed; check Docker Compose, .env and service logs.", file=sys.stderr)
        return 1
    print("Services ready: http://localhost:5173 ; API: http://localhost:8080/healthz")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
