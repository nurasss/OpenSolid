"""Conflict ownership and comparison version (SLD-CONFLICT).

Revision ID: 0004_conflict_context
Revises: 0003_v1_2_schema_upgrade
Create Date: 2026-12-25

A separate table (instead of new columns on `conflicts`) keeps databases that are opened
through `Base.metadata.create_all()` without Alembic (desktop) working after the update.
Existing conflicts get no context row: their author is unknown and is not guessed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_conflict_context"
down_revision = "0003_v1_2_schema_upgrade"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes: set[str | None] = set()
    # The table may exist already: create_all() at application start, or an interrupted upgrade of SQLite
    # before SLD-MIG-ATOMIC, which could also stop before the indexes
    if inspector.has_table("conflict_contexts"):
        indexes = {i["name"] for i in inspector.get_indexes("conflict_contexts")}
    else:
        op.create_table(
            "conflict_contexts",
            sa.Column(
                "conflict_id",
                sa.String(64),
                sa.ForeignKey("conflicts.conflict_id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("org_id", sa.String(64), nullable=False),
            sa.Column("project_id", sa.String(64), nullable=False),
            sa.Column("author_id", sa.String(64), nullable=False),
            sa.Column("base_snapshot_version", sa.Integer(), nullable=True),
            sa.Column("server_snapshot_version", sa.Integer(), nullable=False),
        )
    for column in ("org_id", "author_id"):
        if (name := f"ix_conflict_contexts_{column}") not in indexes:
            op.create_index(name, "conflict_contexts", [column])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("conflict_contexts"):
        op.drop_table("conflict_contexts")
