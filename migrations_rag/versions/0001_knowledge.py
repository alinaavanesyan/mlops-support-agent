"""Immutable document revisions and atomically published vector index generations."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "rag_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "revisions",
        sa.Column("document_id", sa.String(200), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("content", sa.JSON, nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        schema="retrieval",
    )
    op.create_table(
        "generations",
        sa.Column("index_id", sa.String(64), primary_key=True),
        sa.Column("pipeline_sha256", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON, nullable=False),
        sa.Column("pipeline", sa.JSON, nullable=False),
        schema="retrieval",
    )
    op.create_table(
        "head",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("index_id", sa.String(64), sa.ForeignKey("retrieval.generations.index_id")),
        sa.CheckConstraint("id = 1"),
        schema="retrieval",
    )
    op.create_table(
        "chunks",
        sa.Column(
            "index_id",
            sa.String(64),
            sa.ForeignKey("retrieval.generations.index_id"),
            primary_key=True,
        ),
        sa.Column("chunk_id", sa.String(64), primary_key=True),
        sa.Column("document_id", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("scope", sa.String(20), nullable=False),
        sa.Column("tenant_id", sa.String(200)),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("source_kind", sa.String(30), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("start", sa.Integer, nullable=False),
        sa.Column("end", sa.Integer, nullable=False),
        sa.Column("text", sa.String, nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id", "version"],
            ["retrieval.revisions.document_id", "retrieval.revisions.version"],
        ),
        sa.CheckConstraint("status IN ('current', 'obsolete')"),
        sa.CheckConstraint("scope IN ('public', 'tenant', 'operator')"),
        sa.CheckConstraint("(scope = 'public') = (tenant_id IS NULL)"),
        schema="retrieval",
    )
    op.execute("INSERT INTO retrieval.head (id) VALUES (1)")


def downgrade():
    for name in ("chunks", "head", "generations", "revisions"):
        op.drop_table(name, schema="retrieval")
