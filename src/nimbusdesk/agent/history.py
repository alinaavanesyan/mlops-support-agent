"""Short transactions reserve a conversation and publish complete replies."""

from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nimbusdesk.agent.domain import ToolError
from nimbusdesk.agent.memory import owned, recall
from nimbusdesk.agent.models import Conversation, Fact, Turn, utcnow
from nimbusdesk.rag.corpus import canonical, digest


@dataclass
class Context:
    history: list = field(default_factory=list)
    memories: list = field(default_factory=list)
    versions: dict = field(default_factory=dict)

    def inputs(self):
        return {"history": self.history, "memories": self.memories}


@dataclass
class Dialog:
    state: object
    user: object
    cid: str
    context: Context = field(default_factory=Context)

    def load(self, query):
        self.context = load_context(self.state, self.user, self.cid, query)
        return self.context

    def check(self):
        check_versions(self.state, self.user, self.context.versions)


def conversation(db, user, cid, *, lock=False):
    stmt = select(Conversation).where(owned(Conversation, user), Conversation.id == cid)
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ToolError("conversation_not_found", 404)
    return row


def expire(db, cid):
    # Recover abandoned reservations after process death. A late completion cannot win.
    db.execute(
        update(Turn)
        .where(Turn.conversation_id == cid, Turn.state == "running", Turn.expires_at <= utcnow())
        .values(state="failed", reason="request_expired", finished_at=utcnow())
    )


def begin(state, user, body, request_id, key=None):
    with Session(state.engine) as db, db.begin():
        scope = digest([user.tenant_id, user.user_id, key]) if key else None
        fingerprint = digest([user.role, body.model_dump()]) if key else None
        if scope:
            # Serialize only the short reservation transaction across workers.
            if db.bind.dialect.name == "postgresql":
                db.execute(select(func.pg_advisory_xact_lock(int(scope[:15], 16))))
            previous = db.scalar(
                select(Turn)
                .join(Conversation)
                .where(Turn.key_hash == scope, owned(Conversation, user))
            )
            if previous:
                if previous.body_hash != fingerprint:
                    raise ToolError("idempotency_key_conflict", 409)
                if previous.state == "running":
                    expire(db, previous.conversation_id)
                    db.refresh(previous)
                if previous.state != "completed":
                    raise ToolError("request_" + previous.state, 409)
                if (
                    current_versions(db, user, previous.memory_versions.keys())
                    != previous.memory_versions
                ):
                    raise ToolError("memory_changed", 409)
                return previous.replay
        if body.conversation_id:
            conv = conversation(db, user, body.conversation_id, lock=True)
            expire(db, conv.id)
            if db.scalar(
                select(Turn.request_id).where(
                    Turn.conversation_id == conv.id, Turn.state == "running"
                )
            ):
                raise ToolError("conversation_busy", 409)
        else:
            conv = Conversation(tenant_id=user.tenant_id, user_id=user.user_id)
            db.add(conv)
            db.flush()
        conv.sequence += 1
        conv.updated_at = utcnow()
        db.add(
            Turn(
                conversation_id=conv.id,
                sequence=conv.sequence,
                request_id=request_id,
                question=body.query,
                key_hash=scope,
                body_hash=fingerprint,
                state="running",
                config_version=state.config["version"],
                config_sha256=state.config["sha256"],
                expires_at=utcnow()
                + timedelta(seconds=state.config["agent"]["deadline_seconds"] + 15),
            )
        )
        return conv.id


def finish(state, cid, request_id, status, reason, result=None, versions=None, keyed=False):
    with Session(state.engine) as db, db.begin():
        values = dict(state=status, reason=reason, finished_at=utcnow())
        if status == "completed":
            values.update(
                answer=result["answer"],
                replay=result if keyed else None,
                memory_versions=versions or {},
                proposal_id=(result.get("proposal") or {}).get("proposal_id"),
            )
        changed = db.execute(
            update(Turn)
            .where(
                Turn.request_id == request_id, Turn.conversation_id == cid, Turn.state == "running"
            )
            .values(**values)
        )
        if not changed.rowcount:
            raise ToolError("request_expired", 409)


def conversations(state, user):
    with Session(state.engine) as db:
        return [
            {
                "conversation_id": row.id,
                "title": question[:100] if question else "",
                "created_at": row.created_at,
                "updated_at": row.updated_at,
                "requests": row.sequence,
            }
            for row, question in db.execute(
                select(Conversation, Turn.question)
                .outerjoin(Turn, (Turn.conversation_id == Conversation.id) & (Turn.sequence == 1))
                .where(owned(Conversation, user))
                .order_by(Conversation.updated_at.desc())
            )
        ]


def history(state, user, cid):
    with Session(state.engine) as db, db.begin():
        conversation(db, user, cid)
        expire(db, cid)
        turns = db.scalars(select(Turn).where(Turn.conversation_id == cid).order_by(Turn.sequence))
        messages, requests = [], []
        for turn in turns:
            requests.append(
                {
                    k: getattr(turn, k)
                    for k in (
                        "request_id",
                        "state",
                        "reason",
                        "sequence",
                        "config_version",
                        "config_sha256",
                        "started_at",
                        "finished_at",
                        "proposal_id",
                    )
                }
            )
            messages.append(
                {"request_id": turn.request_id, "role": "user", "content": turn.question}
            )
            # Never include raw observations, tool arguments or a stale proposal snapshot.
            if turn.state == "completed" and turn.replay:
                requests[-1]["details"] = {
                    k: turn.replay[k]
                    for k in (
                        "model",
                        "trace_id",
                        "usage",
                        "citations",
                        "prompt_version",
                        "memory_count",
                        "history_turns",
                        "steps",
                        "status",
                    )
                    if k in turn.replay
                }
                requests[-1]["details"]["tool_results"] = [
                    {k: t[k] for k in ("name", "ok", "duration_ms") if k in t}
                    for t in turn.replay.get("tool_results", [])
                ]
            if turn.state == "completed":
                messages.append(
                    {"request_id": turn.request_id, "role": "assistant", "content": turn.answer}
                )
        return {"conversation_id": cid, "messages": messages, "requests": requests}


def current_versions(db, user, ids):
    if not ids:
        return {}
    return dict(
        db.execute(
            select(Fact.id, Fact.version).where(owned(Fact, user), ~Fact.deleted, Fact.id.in_(ids))
        ).all()
    )


def check_versions(state, user, versions):
    if versions:
        with Session(state.engine) as db:
            if current_versions(db, user, versions.keys()) != versions:
                raise ToolError("memory_changed", 409)


def load_context(state, user, cid, query):
    cfg = state.config["memory"]
    context = Context()
    with state.tracer.start_as_current_span(
        "memory.search", record_exception=False, set_status_on_exception=False
    ) as span:
        facts = recall(state, user, query)
        for fact in facts:
            item = {
                "observation_id": f"memory-{len(context.memories) + 1}",
                "result": {k: fact[k] for k in ("key", "value", "memory_id", "version")},
            }
            if len(canonical([*context.memories, item]).encode()) <= cfg["memory_bytes"]:
                context.memories.append(item)
                context.versions[fact["memory_id"]] = fact["version"]
        span.set_attribute("memory.selected", len(context.memories))
        span.set_attribute("memory.scores", [f["score"] for f in facts])
    with state.tracer.start_as_current_span(
        "history.load", record_exception=False, set_status_on_exception=False
    ) as span:
        with Session(state.engine) as db:
            conversation(db, user, cid)
            turns = db.scalars(
                select(Turn)
                .where(Turn.conversation_id == cid, Turn.state == "completed")
                .order_by(Turn.sequence.desc())
                .limit(cfg["history_turns"])
            ).all()
            # A prior answer can echo a personal fact. Propagate its dependencies through
            # follow-ups, so an obsolete value cannot re-enter via conversation history.
            versions = current_versions(db, user, {k for t in turns for k in t.memory_versions})
            for turn in turns:
                if any(versions.get(k) != v for k, v in turn.memory_versions.items()):
                    continue
                item = {
                    "observation_id": f"history-{turn.sequence}",
                    "result": {"question": turn.question, "answer": turn.answer},
                }
                if len(canonical([item, *context.history]).encode()) > cfg["history_bytes"]:
                    break
                context.history.insert(0, item)
                context.versions.update(turn.memory_versions)
        span.set_attribute("history.selected_turns", len(context.history))
    return context
