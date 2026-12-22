"""add discount_code to orders and rename total -> subtotal

Revision ID: 0042_add_discount_code
Revises: 0041_add_order_items
"""
from alembic import op
import sqlalchemy as sa

revision = "0042_add_discount_code"
down_revision = "0041_add_order_items"


def upgrade() -> None:
    # The rename fails while v_order_totals still selects orders.total.
    op.alter_column("orders", "total", new_column_name="subtotal")
    op.add_column("orders", sa.Column("discount_code", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "discount_code")
    op.alter_column("orders", "subtotal", new_column_name="total")
