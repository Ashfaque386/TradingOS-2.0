"""The suite drops and recreates every table, so it refuses a database whose name does not say it
is for tests (a run once emptied the dev database `tradingos` that way)."""

import subprocess  # nosec B404 -- runs this interpreter on pytest, see below
import sys
from pathlib import Path

from tests.conftest import database_is_for_tests

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_only_a_test_database_is_accepted():
    assert database_is_for_tests("postgresql+asyncpg://u:p@localhost:5432/tradingos_test")
    assert database_is_for_tests("postgresql+asyncpg://u:p@db/test_x?ssl=require")
    assert not database_is_for_tests("postgresql+asyncpg://u:p@localhost:5432/tradingos")
    assert not database_is_for_tests("postgresql+asyncpg://test:test@test-host:5432/tradingos")


def test_the_suite_stops_before_touching_a_non_test_database(tmp_path):
    result = subprocess.run(  # nosec B603 -- sys.executable with fixed arguments
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--no-cov",
            "tests/test_conftest_database_guard.py::test_only_a_test_database_is_accepted",
        ],
        capture_output=True,
        text=True,
        cwd=BACKEND_DIR,
        timeout=120,
        env={
            "PATH": "/usr/bin:/bin",
            "DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/tradingos",
            "HOME": str(tmp_path),
        },
    )
    assert result.returncode != 0
    assert "Refusing to run the backend tests" in result.stdout + result.stderr
    assert "'tradingos'" in result.stdout + result.stderr
