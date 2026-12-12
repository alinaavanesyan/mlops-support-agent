"""Initial domain schema. Kept independent of changing application models."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None
SCHEMA = "nimbusdesk"


def owner_constraint():
    return sa.ForeignKeyConstraint(
        ["user_id", "tenant_id"],
        ["nimbusdesk.identities.user_id", "nimbusdesk.identities.tenant_id"],
    )


def upgrade():
    op.create_table(
        "accounts",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("plan", sa.String(), nullable=False),
        sa.Column("region", sa.String(32), nullable=False),
        sa.Column("storage_used_gib", sa.Integer(), nullable=False),
        sa.Column("storage_limit_gib", sa.Integer(), nullable=False),
        schema=SCHEMA,
    )
    op.create_table(
        "identities",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["nimbusdesk.accounts.tenant_id"]),
        sa.UniqueConstraint("user_id", "tenant_id"),
        sa.CheckConstraint("role IN ('user', 'operator')"),
        schema=SCHEMA,
    )
    op.create_table(
        "service_statuses",
        sa.Column("service_id", sa.String(32), primary_key=True),
        sa.Column("region", sa.String(32), primary_key=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("incident_id", sa.String(), nullable=True),
        sa.Column("description", sa.String(), nullable=False),
        schema=SCHEMA,
    )
    op.create_table(
        "tickets",
        sa.Column("ticket_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("service_id", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("priority", sa.String(2), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        owner_constraint(),
        sa.CheckConstraint("priority IN ('P1', 'P2', 'P3')"),
        schema=SCHEMA,
    )
    op.create_table(
        "ticket_proposals",
        sa.Column("proposal_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("ticket_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        owner_constraint(),
        sa.ForeignKeyConstraint(["ticket_id"], ["nimbusdesk.tickets.ticket_id"]),
        sa.UniqueConstraint("ticket_id"),
        sa.CheckConstraint("version > 0"),
        sa.CheckConstraint("state IN ('pending', 'confirmed')"),
        schema=SCHEMA,
    )
    op.create_table(
        "idempotency_receipts",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("operation", sa.String(32), primary_key=True),
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        owner_constraint(),
        schema=SCHEMA,
    )
    op.create_table(
        "audit_events",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("config_version", sa.String(), nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    for table, columns in {
        "tickets": ["user_id", "tenant_id"],
        "ticket_proposals": ["user_id"],
        "audit_events": ["request_id"],
    }.items():
        for column in columns:
            op.create_index(f"ix_{SCHEMA}_{table}_{column}", table, [column], schema=SCHEMA)


def downgrade():
    for table in (
        "audit_events",
        "idempotency_receipts",
        "ticket_proposals",
        "tickets",
        "service_statuses",
        "identities",
        "accounts",
    ):
        op.drop_table(table, schema=SCHEMA)
