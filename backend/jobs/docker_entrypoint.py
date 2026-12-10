"""Prepare the database URL for workers running in Docker."""

import os
import sys

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def _database_url_with_docker_host(database_url: str) -> str:
    try:
        url = make_url(database_url)
    except ArgumentError:
        raise RuntimeError("DATABASE_URL is invalid") from None

    return url.set(host="host.docker.internal").render_as_string(
        hide_password=False
    )


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL must be set for a Docker worker")

    os.environ["DATABASE_URL"] = _database_url_with_docker_host(database_url)
    if len(sys.argv) < 2:
        raise RuntimeError("A worker command is required")
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
