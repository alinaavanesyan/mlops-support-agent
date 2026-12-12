from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    MetaData,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(schema="nimbusdesk")


class Account(Base):
    __tablename__ = "accounts"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str]
    plan: Mapped[str]
    region: Mapped[str] = mapped_column(String(32))
    storage_used_gib: Mapped[int]
    storage_limit_gib: Mapped[int]


class Identity(Base):
    __tablename__ = "identities"
    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id"),
        CheckConstraint("role IN ('user', 'operator')"),
    )
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("nimbusdesk.accounts.tenant_id"))
    role: Mapped[str] = mapped_column(String(16))


class ServiceStatus(Base):
    __tablename__ = "service_statuses"
    service_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    region: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(32))
    incident_id: Mapped[str | None]
    description: Mapped[str]


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["nimbusdesk.identities.user_id", "nimbusdesk.identities.tenant_id"],
        ),
        CheckConstraint("priority IN ('P1', 'P2', 'P3')"),
    )
    ticket_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    service_id: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str]
    description: Mapped[str]
    priority: Mapped[str] = mapped_column(String(2))
    status: Mapped[str] = mapped_column(String(32), default="open")


class Proposal(Base):
    __tablename__ = "ticket_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["nimbusdesk.identities.user_id", "nimbusdesk.identities.tenant_id"],
        ),
        CheckConstraint("version > 0"),
        CheckConstraint("state IN ('pending', 'confirmed')"),
    )
    proposal_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(default=1)
    content: Mapped[dict] = mapped_column(JSON)
    content_sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("nimbusdesk.tickets.ticket_id"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Receipt(Base):
    __tablename__ = "idempotency_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["nimbusdesk.identities.user_id", "nimbusdesk.identities.tenant_id"],
        ),
    )
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(64))
    tenant_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(64))
    config_version: Mapped[str]
    config_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
