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
    if sa.inspect(op.get_bind()).has_table("conflict_contexts"):
        return  # already created by create_all() at application start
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
    op.create_index("ix_conflict_contexts_org_id", "conflict_contexts", ["org_id"])
    op.create_index("ix_conflict_contexts_author_id", "conflict_contexts", ["author_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("conflict_contexts"):
        op.drop_table("conflict_contexts")
