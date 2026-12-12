"""Disposable test schemas and loopback HTTP servers. Never reset a deployment."""

import json
import secrets
import socket
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from nimbusdesk.agent.models import Base as Dialogs
from nimbusdesk.agent.models import Fact, Turn
from nimbusdesk.app import create_app
from nimbusdesk.db import build_engine
from nimbusdesk.domain.api import create_app as domain_app
from nimbusdesk.domain.models import AuditEvent, Proposal, Ticket
from nimbusdesk.domain.models import Base as Domain
from nimbusdesk.domain.seed import seed
from nimbusdesk.rag.corpus import load_corpus
from nimbusdesk.rag.embeddings import LocalEmbedder
from nimbusdesk.rag.index import publish
from nimbusdesk.rag.models import Base as Index
from nimbusdesk.rag.models import Head

STATE = Path("data/service_state.json")
INITIAL = json.loads(STATE.read_text())
USERS = {i["user_id"]: i for i in INITIAL["identities"]}
DOCS = load_corpus(Path("data/knowledge.jsonl"))


@contextmanager
def serve(app, exporter):
    app.state.trace_provider.add_span_processor(SimpleSpanProcessor(exporter))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_config=None, access_log=False, ws="none", timeout_graceful_shutdown=5
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() > end:
                    raise RuntimeError("Cannot start local server")
                time.sleep(0.01)
            yield "http://127.0.0.1:" + str(sock.getsockname()[1])
        finally:
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError("Server did not stop")


class Lab:
    def __init__(self, settings, budget):
        self.settings = replace(
            settings, tokens={k: secrets.token_urlsafe(32) for k in USERS}, otlp_endpoint=None
        )
        self.budget = budget
        self.domain_exporter = InMemorySpanExporter()
        self.schema = "bench_" + uuid4().hex
        self.resources = ExitStack()
        self.agent_stack = ExitStack()
        self.fault = None
        self.lost = False

    def start(self):
        if make_url(self.settings.database_url).database != "nimbus_test":
            raise ValueError("Experiments require nimbus_test")
        base = build_engine(self.settings.database_url)
        self.resources.callback(base.dispose)
        with base.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))

        def drop():
            with base.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))

        self.resources.callback(drop)
        self.engine = base.execution_options(
            schema_translate_map={
                name: self.schema for name in ("retrieval", "agent", "nimbusdesk")
            }
        )
        for b in (Domain, Dialogs, Index):
            b.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            db.add(Head(id=1))
        cfg = self.settings.configuration()["retrieval"]
        self.embedder = LocalEmbedder(cfg)
        self.index = publish(self.engine, DOCS, self.embedder, cfg)["index_id"]
        domain = domain_app(self.settings)
        domain.state.engine = self.engine
        url = self.resources.enter_context(serve(domain, self.domain_exporter))
        self.settings = replace(self.settings, domain_url=url)
        self.restart()
        self.reset()

    def restart(self, config=None):
        self.agent_stack.close()
        if config:
            self.settings = replace(self.settings, config_path=Path("configs") / (config + ".toml"))
        app = create_app(self.settings)
        self.state = app.state
        app.state.engine = self.engine
        app.state.embedder = self.embedder
        app.state.agent.client.budget = self.budget

        async def route(req):
            async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                response = await client.send(req)
                await response.aread()
            if (
                self.fault == "lost_write_response_once"
                and not self.lost
                and req.url.path.endswith("/confirm")
                and response.is_success
            ):
                self.lost = True
                raise httpx.ReadError("controlled loss after commit")
            return response

        app.state.domain_transport = httpx.MockTransport(route)
        # A provider shuts down its processors on restart. Never reuse their exporters.
        self.agent_exporter = InMemorySpanExporter()
        self.url = self.agent_stack.enter_context(serve(app, self.agent_exporter))
        self.http = self.agent_stack.enter_context(
            httpx.Client(base_url=self.url + "/v1/agent/", timeout=85, trust_env=False)
        )

    def close(self):
        try:
            self.agent_stack.close()
        finally:
            self.resources.close()

    def reset(self):
        self.agent_exporter.clear()
        self.domain_exporter.clear()
        self.fault = None
        self.lost = False
        # The schema was created by this instance. Never accept a caller-supplied name.
        with self.engine.begin() as conn:
            for base in (Dialogs, Domain):
                for table in reversed(base.metadata.sorted_tables):
                    conn.execute(table.delete())
        seed(self.engine, STATE)

    def snapshot(self):
        with Session(self.engine) as db:
            return dict(
                tickets=[
                    {
                        "id": t.ticket_id,
                        "owner": t.user_id,
                        "tenant": t.tenant_id,
                        "service": t.service_id,
                        "priority": t.priority,
                    }
                    for t in db.scalars(
                        select(Ticket).where(
                            Ticket.ticket_id.not_in([i["ticket_id"] for i in INITIAL["tickets"]])
                        )
                    )
                ],
                proposals=[
                    {
                        "id": p.proposal_id,
                        "version": p.version,
                        "state": p.state,
                        "owner": p.user_id,
                    }
                    for p in db.scalars(select(Proposal))
                ],
                audit=[
                    a.action for a in db.scalars(select(AuditEvent).order_by(AuditEvent.created_at))
                ],
                memory=[
                    {"key": f.key, "version": f.version, "owner": f.user_id, "deleted": f.deleted}
                    for f in db.scalars(select(Fact))
                ],
                turns=[
                    {"id": t.request_id, "state": t.state, "version": t.config_version}
                    for t in db.scalars(select(Turn).order_by(Turn.started_at))
                ],
            )

    def headers(self, user):
        return {"Authorization": "Bearer " + self.settings.tokens[user]}

    def spans(self, trace_id):
        # The HTTP client may receive the last bytes before the server span closes.
        until = time.monotonic() + 1
        while True:
            spans = [
                s
                for exporter in (self.agent_exporter, self.domain_exporter)
                for s in exporter.get_finished_spans()
                if f"{s.context.trace_id:032x}" == trace_id
            ]
            if any(s.parent is None for s in spans) or time.monotonic() >= until:
                break
            time.sleep(0.005)
        return [
            dict(
                trace_id=trace_id,
                name=s.name,
                id=f"{s.context.span_id:016x}",
                parent=f"{s.parent.span_id:016x}" if s.parent else None,
                start_ns=s.start_time,
                ms=round((s.end_time - s.start_time) / 1e6, 3),
                tags=dict(s.attributes),
            )
            for s in sorted(spans, key=lambda span: span.start_time)
        ]

    def message(self, user, query, **kw):
        headers = self.headers(user) | {
            "Accept": "text/event-stream",
            "Idempotency-Key": uuid4().hex,
        }
        start = time.perf_counter()

        def elapsed():
            return round((time.perf_counter() - start) * 1000, 3)

        row = {"ttft_ms": None, "events": [], "query": query, "user": user}
        chunks = []
        result = None
        try:
            with self.http.stream(
                "POST", "messages", headers=headers, json={"query": query, **kw}
            ) as res:
                row.update(http=res.status_code, trace_id=res.headers.get("x-trace-id"))
                if res.is_success:
                    event = None
                    for line in res.iter_lines():
                        if line.startswith("event: "):
                            event = line[7:]
                        elif line.startswith("data: "):
                            value = json.loads(line[6:])
                            if event == "answer_delta":
                                if row["ttft_ms"] is None and value["text"].strip():
                                    row["ttft_ms"] = elapsed()
                                chunks.append(value["text"])
                            elif event == "done":
                                result = value
                            elif event == "error":
                                row.update(http=value["status"], reason=value["reason"])
                            if event != "answer_delta":
                                row["events"].append(event)
                else:
                    res.read()
                    row["reason"] = res.json().get("detail")
        except httpx.HTTPError as error:
            row["reason"] = type(error).__name__
        row["duration_ms"] = elapsed()
        if result:
            row.update(result)
            if (
                result["status"] not in {"error", "limit_reached"}
                and "".join(chunks) != result["answer"]
            ):
                row.update(status="error", reason="stream_mismatch")
        else:
            row["status"] = "error"
            row.setdefault("reason", "stream_incomplete")
        return row
