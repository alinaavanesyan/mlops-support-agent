"""Personal memory. PostgreSQL owns facts. Vectors are replaceable projections."""

from typing import Annotated

import numpy as np
from pydantic import Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nimbusdesk.agent.domain import ToolError
from nimbusdesk.agent.models import Fact, FactVector, utcnow
from nimbusdesk.answers.contracts import Contract
from nimbusdesk.rag.corpus import digest
from nimbusdesk.rag.embeddings import vectors

MemoryKey = Annotated[str, Field(pattern=r"^[\w-]{1,80}$")]
Value = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Version = Annotated[int, Field(ge=1)]


class Remember(Contract):
    key: MemoryKey
    value: Value


class Expected(Contract):
    expected_version: Version


class Change(Expected):
    value: Value


def owned(model, user):
    return (model.tenant_id == user.tenant_id) & (model.user_id == user.user_id)


def view(row):
    return {
        "memory_id": row.id,
        "key": row.key,
        "version": row.version,
        "value": row.value,
        "deleted": row.deleted,
    }


def signature(config):
    return digest({k: config[k] for k in ("model", "model_revision", "dimensions")})


def encode(embedder, config, texts, *, query=False):
    return vectors(embedder.embed(texts, query=query), len(texts), config["dimensions"]).tolist()


def list_facts(state, user):
    with Session(state.engine) as db:
        return [
            view(row)
            for row in db.scalars(
                select(Fact).where(owned(Fact, user), ~Fact.deleted).order_by(Fact.key)
            )
        ]


def write_fact(state, user, key, value, expected=None):
    config = state.config["retrieval"]
    # Don't hold a database lock during CPU inference.
    if value is not None:
        embedding = encode(state.embedder, config, [f"{key}: {value}"])[0]
    try:
        with Session(state.engine) as db, db.begin():
            fact = db.scalar(
                select(Fact).where(owned(Fact, user), Fact.key == key).with_for_update()
            )
            if expected is None:
                if fact and not fact.deleted:
                    raise ToolError("memory_key_exists", 409)
                if not fact:
                    fact = Fact(user_id=user.user_id, tenant_id=user.tenant_id, key=key, version=0)
                    db.add(fact)
            elif not fact or fact.deleted:
                raise ToolError("memory_not_found", 404)
            elif fact.version != expected:
                raise ToolError("memory_version_conflict", 409)
            fact.version += 1
            fact.updated_at = utcnow()
            fact.deleted = value is None
            fact.value = value
            db.flush()
            if value is None:
                db.execute(delete(FactVector).where(FactVector.memory_id == fact.id))
            else:
                db.merge(
                    FactVector(
                        memory_id=fact.id,
                        version=fact.version,
                        model_hash=signature(config),
                        embedding=embedding,
                    )
                )
            return view(fact)
    except IntegrityError:
        # Concurrent first inserts for the same owner/key race on the unique index.
        raise ToolError("memory_key_exists", 409) from None


def recall(state, user, query):
    cfg = state.config["memory"]
    config = state.config["retrieval"]
    with Session(state.engine) as db:
        if not db.scalar(select(Fact.id).where(owned(Fact, user), ~Fact.deleted).limit(1)):
            return []
    vector = encode(state.embedder, config, [query], query=True)[0]
    with Session(state.engine) as db:
        # Version, owner and tombstone are checked in the very statement that reads text.
        stmt = (
            select(Fact)
            .join(FactVector, Fact.id == FactVector.memory_id)
            .where(
                owned(Fact, user),
                ~Fact.deleted,
                Fact.version == FactVector.version,
                FactVector.model_hash == signature(config),
            )
        )
        if state.engine.dialect.name == "postgresql":
            score = 1 - FactVector.embedding.cosine_distance(vector)
            rows = db.execute(
                stmt.add_columns(score)
                .where(score >= cfg["min_score"])
                .order_by(score.desc(), Fact.id)
                .limit(cfg["top_k"])
            ).all()
        else:
            rows = [
                (fact, float(np.dot(vector, emb)))
                for fact, emb in db.execute(stmt.add_columns(FactVector.embedding))
            ]
            rows = sorted(
                (r for r in rows if r[1] >= cfg["min_score"]), key=lambda r: (-r[1], r[0].id)
            )[: cfg["top_k"]]
        return [view(fact) | {"score": round(float(score), 6)} for fact, score in rows]


def rebuild(state, user):
    """Repair only this owner's vectors, rechecking versions after embedding each batch."""
    config = state.config["retrieval"]
    with Session(state.engine) as db, db.begin():
        db.execute(
            delete(FactVector).where(
                FactVector.memory_id.in_(select(Fact.id).where(owned(Fact, user), Fact.deleted))
            )
        )
        snapshot = db.execute(
            select(Fact.id, Fact.version, Fact.key, Fact.value)
            .where(owned(Fact, user), ~Fact.deleted)
            .order_by(Fact.id)
        ).all()
    count = 0
    for start in range(0, len(snapshot), 8):
        batch = snapshot[start : start + 8]
        embeddings = encode(state.embedder, config, [f"{r.key}: {r.value}" for r in batch])
        with Session(state.engine) as db, db.begin():
            for record, embedding in zip(batch, embeddings, strict=True):
                current = db.scalar(
                    select(Fact.id)
                    .where(
                        owned(Fact, user),
                        ~Fact.deleted,
                        Fact.id == record.id,
                        Fact.version == record.version,
                    )
                    .with_for_update()
                )
                if current:
                    db.merge(
                        FactVector(
                            memory_id=current,
                            version=record.version,
                            model_hash=signature(config),
                            embedding=embedding,
                        )
                    )
                    count += 1
    return {"indexed": count}
