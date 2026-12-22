# shop-api Runbook

## Local database
- Dev DB: `postgres://localhost:5432/shop_dev`
- Test DB: `TEST_DB` (default: `shop_test`)

## Steps
1. Install dependencies: `pip install -r requirements.txt`
2. Before running tests, apply migrations: `alembic upgrade head`
3. Run the suite: `pytest tests/`

## Notes
- The reporting view `v_order_totals` feeds the finance dashboard.
- Questions: #shop-api on Slack.
