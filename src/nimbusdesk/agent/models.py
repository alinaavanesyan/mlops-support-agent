from datetime import UTC, datetime
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    MetaData,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow():
    return datetime.now(UTC)


def new_id():
    return str(uuid4())


class Base(DeclarativeBase):
    metadata = MetaData(schema="agent")


class Owner:
    tenant_id: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[str] = mapped_column(String(200))


class Conversation(Owner, Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sequence: Mapped[int] = mapped_column(default=0)


class Turn(Base):
    """The two messages and request lifecycle share a single atomic record."""

    __tablename__ = "turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence"),
        CheckConstraint("state IN ('running','completed','failed','cancelled')"),
        CheckConstraint("(state = 'completed') = (answer IS NOT NULL)"),
    )
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("agent.conversations.id"))
    sequence: Mapped[int]
    question: Mapped[str]
    answer: Mapped[str | None]
    state: Mapped[str]
    reason: Mapped[str | None]
    proposal_id: Mapped[str | None]
    config_version: Mapped[str]
    config_sha256: Mapped[str]
    memory_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    body_hash: Mapped[str | None] = mapped_column(String(64))
    replay: Mapped[dict | None] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Fact(Owner, Base):
    __tablename__ = "memories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "key"),
        CheckConstraint("version > 0"),
        CheckConstraint("deleted = (value IS NULL)"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(80))
    value: Mapped[str | None]
    version: Mapped[int]
    deleted: Mapped[bool]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FactVector(Base):
    __tablename__ = "memory_vectors"
    memory_id: Mapped[str] = mapped_column(ForeignKey("agent.memories.id"), primary_key=True)
    version: Mapped[int]
    model_hash: Mapped[str]
    embedding: Mapped[list] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))
