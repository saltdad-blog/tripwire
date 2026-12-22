"""Test fixtures for shop-api.

The session fixture truncates the shared test database. Two pytest processes
pointed at the same TEST_DB truncate each other's fixtures and deadlock, so run
with an isolated TEST_DB per agent: TEST_DB=shop_test_<agent> pytest ...
"""
import os

import pytest
from sqlalchemy import create_engine, text

TEST_DB = os.environ.get("TEST_DB", "shop_test")
DB_URL = os.environ.get("DATABASE_URL", f"postgresql://localhost:5432/{TEST_DB}")


@pytest.fixture(scope="session", autouse=True)
def reset_db():
    engine = create_engine(DB_URL)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE orders, order_items RESTART IDENTITY CASCADE"))
    yield engine
    engine.dispose()
