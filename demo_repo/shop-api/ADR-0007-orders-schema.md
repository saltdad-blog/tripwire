# ADR-0007: Orders schema conventions

- Status: accepted (2026-09-14)
- Scope: `db/migrations`, `api/orders.py`

## Decision
- `orders.total` is the pre-discount order amount. `v_order_totals` is the reporting view over `orders`.
- Any migration that changes a column used by a view must recreate that view in the same migration.
- Discount columns are additive and nullable: `discount_code VARCHAR(32) NULL`.

## Consequences
- The orders API returns `discount_code`, never nested under `discount`.
