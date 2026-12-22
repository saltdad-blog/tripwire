# Tripwire run report — shop-api

- run: `20261220-233046`
- datapack: `tripwire-shop-api-233046` (`641a8ae7-43b3-455b-a2bb-512e934c0c79`)
- agents: migrator (Claude Code), api (Cursor), tests (Codex)

## What happened

| metric | value |
| --- | --- |
| guard checks | 4 |
| blocked + rerouted | 2 / 2 |
| scars written | 2 |
| conflicts resolved | 1 |
| memories promoted | 1 |
| first block latency | 22.7 ms |
| Meko context_search p50 | 163.7 ms |
| MCP calls (before artifact writes) | 30 |
| Meko-estimated tokens saved | 38800 |

## Scars

### SCAR-1 — `alembic upgrade head`

```
[SCAR shop-api · SCAR-1] DO NOT: alembic upgrade head
WHY: Migration 0042 renames orders.total to subtotal, but view v_order_totals selects orders.total. The view has to be dropped before the upgrade and recreated after it.
DO INSTEAD: psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head && psql $DATABASE_URL -f db/views/v_order_totals.sql
SCOPE: db/migrations, db/views | SEVERITY: blocker | VERIFIED: run #a1f3 exit 1 (simulated 2.4 s) | LEARNED BY: migrator
```

- learned by: migrator · evidence: run #a1f3 exit 1 (simulated 2.4 s) · promoted: True

### SCAR-2 — `pytest tests/test_orders.py`

```
[SCAR shop-api · SCAR-2] DO NOT: pytest tests/test_orders.py
WHY: tests/conftest.py truncates orders and order_items in the shared TEST_DB (default shop_test). Two pytest runs at the same time deadlock and kill each other's fixtures.
DO INSTEAD: TEST_DB=shop_test_{agent} {command}
SCOPE: tests, tests/conftest.py | SEVERITY: blocker | VERIFIED: run #b2c8 exit 1 (simulated 41.2 s) | LEARNED BY: tests
```

- learned by: tests · evidence: run #b2c8 exit 1 (simulated 41.2 s) · promoted: False

## Conflicts

- **RUNBOOK contradicts SCAR-1** — resolved
  - rule: Verified runtime evidence supersedes static documentation.
  - resolution: SCAR-1 wins (verified evidence). RUNBOOK is stale and flagged for update; SCAR-1 promoted to collective memory.

## Handoffs

- migrator → api: `alembic upgrade head` blocked in 22.7 ms (scar learned 288.6 ms earlier) → `psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head && psql $DATABASE_URL -f db/views/v_order_totals.sql`
- tests → api: `pytest tests/test_orders.py -k discount` blocked in 32.0 ms (scar learned 231.8 ms earlier) → `TEST_DB=shop_test_api pytest tests/test_orders.py -k discount`

_Agent actions are scripted; every Meko call above is real._
