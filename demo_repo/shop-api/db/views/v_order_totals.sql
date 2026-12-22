-- Recreated after migration 0042 renames orders.total -> orders.subtotal.
CREATE OR REPLACE VIEW v_order_totals AS
SELECT order_id, subtotal AS order_total
FROM orders;
