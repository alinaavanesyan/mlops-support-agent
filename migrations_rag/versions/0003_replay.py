"""Durable, owner-scoped message receipts."""

import sqlalchemy as sa
from alembic import op

revision = "agent_0003"
down_revision = "agent_0002"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("key_hash", "body_hash"):
        op.add_column("turns", sa.Column(name, sa.String(64)), schema="agent")
    op.add_column("turns", sa.Column("replay", sa.JSON()), schema="agent")
    op.create_unique_constraint("turns_key_hash_key", "turns", ["key_hash"], schema="agent")


def downgrade():
    for name in ("replay", "body_hash", "key_hash"):
        op.drop_column("turns", name, schema="agent")
