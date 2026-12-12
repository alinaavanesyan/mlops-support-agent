import asyncio
import json
from time import monotonic

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nimbusdesk.agent.models import Turn
from nimbusdesk.answers.client import read_completion
from nimbusdesk.rag.search import hybrid_rank
from tests.conftest import headers
from tests.test_memory import ASK, CHATS, FACTS, client_for, save, stop
from tests.test_rag import rag as rag

SSE = {"Accept": "text/event-stream", "Idempotency-Key": "retry-1"}


def events(r):
    assert r.status_code == 200, r.text
    return [
        (e.splitlines()[0][7:], json.loads(e.splitlines()[1][6:]))
        for e in r.text.strip().split("\n\n")
    ]


def test_stream_replay_after_restart_and_scope(rag):
    data = {"query": "Пример"}
    with client_for(rag, stop()) as (c, seen):
        r = c.post(ASK, json=data, headers=SSE)
        seq = events(r)
        assert [x[0] for x in seq][:2] == ["started", "context"]
        assert seq[-1][0] == "done" and r.headers["x-trace-id"]
        first = seq[-1][1]
        assert "".join(v["text"] for k, v in seq if k == "answer_delta") == first["answer"]
        assert len(seen) == 1
    with client_for(rag, stop()) as (c, seen):
        assert c.post(ASK, json=data, headers={"Idempotency-Key": "retry-1"}).json() == first
        assert events(c.post(ASK, json=data, headers=SSE))[0][1]["replayed"]
        assert c.post(ASK, json={"query": "different"}, headers=SSE).status_code == 409
        assert c.get(CHATS).json()[0]["requests"] == 1 and not seen
        other = c.post(ASK, json=data, headers=SSE | headers("boris"))
        assert events(other)[-1][1]["conversation_id"] != first["conversation_id"]
        assert len(seen) == 1


def test_replay_does_not_restore_deleted_memory(rag):
    with client_for(rag, stop()) as (c, _):
        save(c)
        data = {"query": "ОС"}
        events(c.post(ASK, json=data, headers=SSE))
        c.request("DELETE", FACTS + "/os", json={"expected_version": 1}).raise_for_status()
        assert c.post(ASK, json=data, headers=SSE).status_code == 409


def test_asgi_disconnect_cancels_provider_and_no_completed_turn(rag):
    with client_for(rag) as (c, _):

        async def run():
            entered, closed = asyncio.Event(), asyncio.Event()

            async def block(request):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()

            c.app.state.agent.client.transport = httpx.MockTransport(block)
            body = json.dumps({"query": "disconnect"}).encode()
            h = headers() | SSE | {"Content-Type": "application/json"}
            scope = {
                "type": "http",
                "method": "POST",
                "scheme": "http",
                "path": ASK,
                "query_string": b"",
                "headers": [(k.lower().encode(), v.encode()) for k, v in h.items()],
            }
            sent = []

            async def send(frame):
                sent.append(frame)

            async def receive():
                nonlocal body
                if body:
                    b, body = body, None
                    return {"type": "http.request", "body": b}
                await entered.wait()
                return {"type": "http.disconnect"}

            await asyncio.wait_for(c.app(scope, receive, send), 10)
            assert closed.is_set() and sent[0]["status"] == 200
            assert not any(b"event: done" in f.get("body", b"") for f in sent)

        asyncio.run(run())
        with Session(rag[0]) as db:
            row = db.scalar(select(Turn))
            assert row.state == "cancelled" and row.answer is None
        assert c.post(ASK, json={"query": "disconnect"}, headers=SSE).status_code == 409


def test_openai_frames_usage_and_truncation():
    payload = [{"choices": [{"delta": {"content": s}}]} for s in ["{", "}"]]
    payload += [
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 15, "completion_tokens": 2}},
    ]
    wire = "".join("data: " + json.dumps(x) + "\n\n" for x in payload)
    attempt = {}

    def read(raw):
        r = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=raw)
        return asyncio.run(read_completion(r, 1000, attempt, monotonic()))

    result = read(wire + "data: [DONE]\n\n")
    assert result["choices"][0]["message"]["content"] == "{}"
    assert result["usage"]["prompt_tokens"] == 15 and attempt["ttft_ms"] >= 0
    with pytest.raises(httpx.ReadError):
        read(wire)


def test_hybrid_promotes_exact_identifier():
    docs = [{"title": "загрузка", "text": t} for t in ("другое", "NOTE-731")]
    hybrid_rank(docs, "NOTE-731")
    assert docs[0]["text"] == "NOTE-731"
