"""Add confirmed_contour_data JSON column to artifacts for exact X32 verification (v1.1).

Revision ID: 0002_v1_1_contour_data
Revises: 0001_initial_schema
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_v1_1_contour_data"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Before SLD-MIG-ATOMIC an interrupted upgrade could leave the column in SQLite without the new version
    if not op.get_context().as_sql:
        columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("artifacts")}
        if "confirmed_contour_data" in columns:
            return
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.add_column(sa.Column("confirmed_contour_data", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_column("confirmed_contour_data")
