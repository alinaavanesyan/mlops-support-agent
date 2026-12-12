from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, CheckConstraint, ForeignKey, ForeignKeyConstraint, MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(schema="retrieval")


class Revision(Base):
    __tablename__ = "revisions"
    document_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[dict] = mapped_column(JSON)
    content_sha256: Mapped[str] = mapped_column(String(64))


class Generation(Base):
    __tablename__ = "generations"
    index_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pipeline_sha256: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[list] = mapped_column(JSON)
    pipeline: Mapped[dict] = mapped_column(JSON)


class Head(Base):
    __tablename__ = "head"
    __table_args__ = (CheckConstraint("id = 1"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    index_id: Mapped[str | None] = mapped_column(ForeignKey("retrieval.generations.index_id"))


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "version"],
            ["retrieval.revisions.document_id", "retrieval.revisions.version"],
        ),
        CheckConstraint("status IN ('current', 'obsolete')"),
        CheckConstraint("scope IN ('public', 'tenant', 'operator')"),
        CheckConstraint("(scope = 'public') = (tenant_id IS NULL)"),
    )
    index_id: Mapped[str] = mapped_column(
        ForeignKey("retrieval.generations.index_id"), primary_key=True
    )
    chunk_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(200))
    version: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))
    scope: Mapped[str] = mapped_column(String(20))
    tenant_id: Mapped[str | None] = mapped_column(String(200))
    title: Mapped[str]
    source_kind: Mapped[str] = mapped_column(String(30))
    ordinal: Mapped[int]
    start: Mapped[int]
    end: Mapped[int]
    text: Mapped[str]
    embedding: Mapped[list] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))
