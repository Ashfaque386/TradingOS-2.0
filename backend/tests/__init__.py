"""The backend's tests. Run first by pytest, before tests/conftest.py imports the app: the database
and Redis the suite uses are settled here, before anything reads the settings.

A plain run uses DATABASE_URL and REDIS_URL as given (defaults below). A parallel run
(`pytest -n auto`, pytest-xdist) gives each worker a database of its own
(`<name>_gw0`, `<name>_gw1`, ...; tests/conftest.py creates it) and a Redis database of its own
(1-15): every test drops and recreates the schema, so two workers cannot share one.
"""

import os
from urllib.parse import urlsplit, urlunsplit

os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos_test"
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")


def worker_database_url(url: str, worker: str) -> str:
    """The test database URL for one xdist worker: the same server, `<name>_<worker>`."""
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    return parsed.set(database=f"{parsed.database}_{worker}").render_as_string(hide_password=False)


def worker_redis_url(url: str, worker: str) -> str:
    """The Redis URL for one xdist worker: database 1-15 by worker number (0 is a plain run's)."""
    index = int(worker.removeprefix("gw") or 0) % 15 + 1
    return urlunsplit(urlsplit(url)._replace(path=f"/{index}"))


if XDIST_WORKER:
    os.environ["DATABASE_URL"] = worker_database_url(os.environ["DATABASE_URL"], XDIST_WORKER)
    os.environ["REDIS_URL"] = worker_redis_url(os.environ["REDIS_URL"], XDIST_WORKER)
