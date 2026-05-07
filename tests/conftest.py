import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def temp_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    yield path
    os.unlink(path)


@pytest.fixture
def in_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    from app.db import SCHEMA_SQL
    conn.executescript(SCHEMA_SQL)
    yield conn
    conn.close()


@pytest.fixture
def mock_settings(temp_db: str):
    with (
        patch("app.db.get_settings") as mock_get,
        patch("app.config._settings", None),
    ):
        from app.config import Settings
        s = Settings(
            database_path=temp_db,
            discord_main_webhook_url="",
            discord_test_webhook_url="",
        )
        mock_get.return_value = s
        yield s
