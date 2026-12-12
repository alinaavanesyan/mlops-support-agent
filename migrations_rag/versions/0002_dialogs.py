"""Persistent agent conversations, request states and versioned personal memory."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "agent_0002"
down_revision = "rag_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE SCHEMA IF NOT EXISTS agent")
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(200), nullable=False),
        sa.Column("user_id", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        schema="agent",
    )
    op.create_table(
        "turns",
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent.conversations.id"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("question", sa.String, nullable=False),
        sa.Column("answer", sa.String),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("reason", sa.String),
        sa.Column("proposal_id", sa.String),
        sa.Column("config_version", sa.String, nullable=False),
        sa.Column("config_sha256", sa.String, nullable=False),
        sa.Column("memory_versions", sa.JSON, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("conversation_id", "sequence"),
        sa.CheckConstraint("state IN ('running','completed','failed','cancelled')"),
        sa.CheckConstraint("(state = 'completed') = (answer IS NOT NULL)"),
        schema="agent",
    )
    op.create_table(
        "memories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(200), nullable=False),
        sa.Column("user_id", sa.String(200), nullable=False),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("value", sa.String),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("deleted", sa.Boolean, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "user_id", "key"),
        sa.CheckConstraint("version > 0"),
        sa.CheckConstraint("deleted = (value IS NULL)"),
        schema="agent",
    )
    op.create_table(
        "memory_vectors",
        sa.Column("memory_id", sa.String(36), sa.ForeignKey("agent.memories.id"), primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("model_hash", sa.String, nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        schema="agent",
    )


def downgrade():
    for table in ("memory_vectors", "memories", "turns", "conversations"):
        op.drop_table(table, schema="agent")
