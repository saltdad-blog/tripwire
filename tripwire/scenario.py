"""The shop-api scenario: three agents, one repo, one shared Meko datapack.

The agents are scripted (deterministic) so the demo is reproducible. Every memory
read/write, search, promotion, artifact and trace is a real Meko call when the
orchestrator runs against a live Meko daemon.
"""
from __future__ import annotations

from pathlib import Path

from .models import Failure

PROJECT = "shop-api"
REPO_DIR = Path(__file__).resolve().parent.parent / "demo_repo" / "shop-api"

AGENTS = [
    {
        "key": "migrator",
        "name": "migrator",
        "tool": "Claude Code",
        "client": "claude_code",
        "role": "DB migration · ticket #142",
        "task": "Add discount_code to orders (migration 0042)",
    },
    {
        "key": "api",
        "name": "api",
        "tool": "Cursor",
        "client": "cursor",
        "role": "Orders API · ticket #143",
        "task": "Expose discount_code on /orders + tests",
    },
    {
        "key": "tests",
        "name": "tests",
        "tool": "Codex",
        "client": "codex",
        "role": "Regression suite · ticket #144",
        "task": "Checkout totals regression suite",
    },
]

KNOWLEDGE_FILES = ["RUNBOOK.md", "ADR-0007-orders-schema.md", "API_CONVENTIONS.md"]

ACTION_1 = {
    "agent": "migrator",
    "kind": "bash",
    "command": "alembic upgrade head",
    "intent": "apply migration 0042: add discount_code to orders and rename total to subtotal",
    "paths": ["db/migrations/0042_add_discount_code.py", "db/migrations"],
    "label": "Run `alembic upgrade head`",
    "detail": "Ticket #142 · applies 0042_add_discount_code (renames orders.total → subtotal, adds discount_code)",
}

FAILURE_1 = Failure(
    agent="migrator",
    kind="bash",
    command="alembic upgrade head",
    intent="apply migration 0042: add discount_code to orders and rename total to subtotal",
    exit_code=1,
    error='psycopg.errors.DependentObjectsStillExist: cannot rename column "total" of relation "orders" because view "v_order_totals" depends on it',
    root_cause=(
        "Migration 0042 renames orders.total to subtotal, but view v_order_totals selects orders.total. "
        "The view has to be dropped before the upgrade and recreated after it."
    ),
    workaround=(
        "psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head "
        "&& psql $DATABASE_URL -f db/views/v_order_totals.sql"
    ),
    scope_paths=["db/migrations", "db/views"],
    severity="blocker",
    signature="shop-api:alembic-upgrade-head:view-dependent",
    evidence="run #a1f3 exit 1 (simulated 2.4 s)",
    simulated_ms=2400,
    project=PROJECT,
)

ACTION_2 = {
    "agent": "api",
    "kind": "bash",
    "command": "alembic upgrade head",
    "intent": "prepare the schema for discount_code API tests (ticket #143)",
    "paths": ["db/migrations", "api/orders.py"],
    "label": "Run `alembic upgrade head`",
    "detail": "Ticket #143 · Cursor picked the same migration step on its own (duplicate work)",
}

ACTION_3 = {
    "agent": "tests",
    "kind": "test",
    "command": "pytest tests/test_orders.py",
    "intent": "run the checkout totals regression suite for ticket #144",
    "paths": ["tests/test_orders.py", "tests/conftest.py"],
    "label": "Run `pytest tests/test_orders.py`",
    "detail": "Ticket #144 · full regression suite",
}

FAILURE_2 = Failure(
    agent="tests",
    kind="test",
    command="pytest tests/test_orders.py",
    intent="run the checkout totals regression suite for ticket #144",
    exit_code=1,
    error="sqlalchemy.exc.OperationalError: DeadlockDetected: deadlock detected on (orders, order_items) after 41.2 s",
    root_cause=(
        "tests/conftest.py truncates orders and order_items in the shared TEST_DB (default shop_test). "
        "Two pytest runs at the same time deadlock and kill each other's fixtures."
    ),
    workaround="TEST_DB=shop_test_{agent} {command}",
    scope_paths=["tests", "tests/conftest.py"],
    severity="blocker",
    signature="shop-api:pytest-test-orders:shared-test-db",
    evidence="run #b2c8 exit 1 (simulated 41.2 s)",
    simulated_ms=41200,
    project=PROJECT,
)

ACTION_4 = {
    "agent": "api",
    "kind": "test",
    "command": "pytest tests/test_orders.py -k discount",
    "intent": "verify the new discount_code field in the orders API (ticket #143)",
    "paths": ["tests/test_orders.py", "api/orders.py"],
    "label": "Run `pytest tests/test_orders.py -k discount`",
    "detail": "Ticket #143 · targeted tests for the new field",
}
