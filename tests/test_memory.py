import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from nimbusdesk.agent import history
from nimbusdesk.agent.api import message
from nimbusdesk.agent.contracts import Message
from nimbusdesk.agent.domain import ToolError
from nimbusdesk.agent.memory import write_fact
from nimbusdesk.agent.models import Base, FactVector, Turn, utcnow
from nimbusdesk.app import create_app
from nimbusdesk.identity import Principal
from nimbusdesk.rag.api import authenticate
from nimbusdesk.rag.embeddings import LocalEmbedder
from nimbusdesk.settings import Settings
from tests.conftest import TOKENS, headers
from tests.test_agent import REVIEW, call, live_answer, model_transport, stop
from tests.test_answers import response
from tests.test_rag import ALICE
from tests.test_rag import rag as rag

ROOT = "/v1/agent"
FACTS = ROOT + "/memories"
CHATS = ROOT + "/conversations"
ASK = ROOT + "/messages"
QUESTION = "Какой формат инструкций я просил использовать?"


def auth(request: Request):
    for name in TOKENS:
        if request.headers.get("authorization") == headers(name)["Authorization"]:
            return Principal(
                user_id=name,
                tenant_id="borealis" if name == "boris" else "aurora",
                role="operator" if name == "olga" else "user",
            )
    raise HTTPException(401)


@contextmanager
def client_for(rag, *outputs):
    engine, embedder, _ = rag
    Base.metadata.create_all(engine)
    app = create_app(Settings(database_url=str(engine.url), llm_api_key="model-secret"))
    app.state.engine, app.state.embedder = engine, embedder
    captured = []
    app.state.agent.client.transport = model_transport(list(outputs), captured)
    app.dependency_overrides[authenticate] = auth
    with TestClient(app, headers=headers()) as client:
        yield client, captured


def save(client, value="Linux", key="os", user="alice"):
    result = client.post(FACTS, json={"key": key, "value": value}, headers=headers(user))
    assert result.status_code == 201, result.text
    return result.json()


def ask(client, query=QUESTION, cid=None):
    reply = client.post(ASK, json={"query": query, "conversation_id": cid})
    assert reply.status_code == 200, reply.text
    return reply.json()


def inputs(request):
    return json.loads(request["messages"][1]["content"])


def test_cached_multilingual_e5_after_restart(rag):
    engine, _, config = rag
    if not LocalEmbedder(config).available():
        pytest.skip("Optional integration check requires the pinned E5 cache")
    with client_for((engine, LocalEmbedder(config), config)) as (c, _):
        save(c, "инструкции для Linux", "answer_style")
        save(c, "Europe/Moscow", "timezone")
    engine.dispose()
    with client_for((engine, LocalEmbedder(config), config), stop()) as (c, seen):
        found = c.post(FACTS + "/search", json={"query": QUESTION}).json()
        assert [f["key"] for f in found] == ["answer_style"], found
        assert ask(c)["memory_count"] > 0
        assert inputs(seen[0])["memories"][0]["result"]["value"] == "инструкции для Linux"
        c.request(
            "DELETE", FACTS + "/answer_style", json={"expected_version": 1}
        ).raise_for_status()
        save(c, "Linux", "client_os")
        c.put(
            FACTS + "/client_os", json={"value": "macOS", "expected_version": 1}
        ).raise_for_status()
        found = c.post(
            FACTS + "/search", json={"query": "Для какой ОС я просил инструкции?"}
        ).json()
        assert [f["value"] for f in found] == ["macOS"]


def test_memory_deleted_while_model_busy_is_not_retried(rag):
    with client_for(rag) as (c, _):
        state = c.app.state
        save(c)
        calls = []

        async def change_during_request(request):
            calls.append(request)
            await asyncio.to_thread(write_fact, state, ALICE, "os", None, 1)
            return httpx.Response(503)

        state.agent.client.transport = httpx.MockTransport(change_during_request)
        state.agent.client.config["retry_delay_seconds"] = 0
        result = ask(c)
        assert result["reason"] == "memory_changed" and len(calls) == 1
        assert (
            c.get(CHATS + "/" + result["conversation_id"]).json()["requests"][0]["state"]
            == "failed"
        )


def test_cancelled_generation_keeps_only_the_question(rag):
    with client_for(rag) as (c, _):

        async def cancel():
            started = asyncio.Event()

            async def block(request):
                started.set()
                await asyncio.Event().wait()

            c.app.state.agent.client.transport = httpx.MockTransport(block)
            request = SimpleNamespace(
                app=c.app,
                headers={"authorization": headers()["Authorization"]},
                state=SimpleNamespace(request_id=str(uuid4())),
            )
            task = asyncio.create_task(message(Message(query="cancel me"), request, ALICE))
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(cancel())
        cid = c.get(CHATS).json()[0]["conversation_id"]
        data = c.get(CHATS + "/" + cid).json()
        assert data["requests"][0]["state"] == "cancelled"
        assert [m["role"] for m in data["messages"]] == ["user"]


def test_restart_memory_followup_and_historical_dependencies(rag):
    with client_for(rag, stop()) as (c, _):
        first = ask(c, "Привет")["conversation_id"]
        saved = save(c)
    rag[0].dispose()
    answer = live_answer("Вы выбрали Linux.", "Linux", "value", "memory-1")
    follow = live_answer("Вы спрашивали о формате инструкций.", QUESTION, "question", "history-1")
    with client_for(rag, answer, REVIEW, follow, REVIEW, stop(), stop()) as (c, seen):
        reply = ask(c)
        cid = reply["conversation_id"]
        assert cid != first and reply["history_turns"] == 0 and reply["memory_count"] == 1
        assert reply["status"] == "answered" and reply["tool_evidence"][0]["tool"] == "memory"
        for req in seen:
            assert inputs(req)["memories"][0]["result"]["memory_id"] == saved["memory_id"]
        assert ask(c, "Что я спрашивал?", cid)["status"] == "answered"
        assert inputs(seen[2])["history"][0]["result"]["answer"] == reply["answer"]
        assert c.get(CHATS + "/" + first).json()["requests"][0]["state"] == "completed"
        updated = c.put(FACTS + "/os", json={"value": "macOS", "expected_version": 1}).json()
        assert updated["version"] == 2 and updated["memory_id"] == saved["memory_id"]
        ask(c, "Какая система?", cid)
        assert inputs(seen[-1])["history"] == []
        assert inputs(seen[-1])["memories"][0]["result"]["value"] == "macOS"
        deleted = c.request("DELETE", FACTS + "/os", json={"expected_version": 2}).json()
        assert deleted["deleted"] and deleted["value"] is None and deleted["version"] == 3
        ask(c, "А теперь?", cid)
        assert inputs(seen[-1])["history"] == inputs(seen[-1])["memories"] == []
        archive = c.get(CHATS + "/" + cid).json()
        assert (
            len(archive["messages"]) == 8
            and archive["requests"][0]["request_id"] == reply["request_id"]
        )
        assert archive["requests"][0]["config_sha256"] == reply["config_sha256"]
        assert len(c.get(CHATS).json()) == 2
        restored = save(c, "BSD")
        assert restored["memory_id"] == saved["memory_id"] and restored["version"] == 4


def test_stale_projection_repair_and_filters_before_top_k(rag):
    with client_for(rag, stop()) as (c, seen):
        c.app.state.config["memory"]["top_k"] = 1
        save(c, "nearest foreign", user="anton")
        save(c, "irrelevant", key="other")
        mid = save(c, "nearest old")["memory_id"]
        with Session(rag[0]) as db:
            old = db.get(FactVector, mid)
            db.expunge(old)
        assert c.put(FACTS + "/os", json={"value": "nearest new", "expected_version": 1}).is_success
        with Session(rag[0]) as db, db.begin():
            db.merge(old)

        def search():
            return c.post(FACTS + "/search", json={"query": "Моя ОС?"}).json()

        assert search() == []
        assert c.post(FACTS + "/rebuild").json() == {"indexed": 2}
        assert search()[0]["value"] == "nearest new"
        assert c.request("DELETE", FACTS + "/os", json={"expected_version": 1}).status_code == 409
        assert c.request("DELETE", FACTS + "/os", json={"expected_version": 2}).is_success
        with Session(rag[0]) as db, db.begin():
            db.merge(old)
        assert search() == []
        assert ask(c)["memory_count"] == 0
        assert inputs(seen[0])["memories"] == []
        assert c.post(FACTS + "/rebuild").json() == {"indexed": 1}
        with Session(rag[0]) as db:
            assert db.get(FactVector, mid) is None
        assert search() == []


def test_private_even_for_operator_and_no_identity_injection(rag):
    with client_for(rag, stop(), stop(), stop(), stop()) as (c, seen):
        save(c, "secret-sentinel")
        cid = ask(c)["conversation_id"]
        for name in ("anton", "olga", "boris"):
            h = headers(name)
            assert c.get(CHATS, headers=h).json() == c.get(FACTS, headers=h).json() == []
            assert c.get(CHATS + "/" + cid, headers=h).status_code == 404
            assert (
                c.post(ASK, json={"query": "x", "conversation_id": cid}, headers=h).status_code
                == 404
            )
            assert (
                c.put(
                    FACTS + "/os", json={"value": "x", "expected_version": 1}, headers=h
                ).status_code
                == 404
            )
            assert c.post(FACTS + "/rebuild", headers=h).json() == {"indexed": 0}
            assert c.post(ASK, json={"query": QUESTION}, headers=h).is_success
            assert "secret-sentinel" not in str(seen[-1])
        assert (
            c.post(FACTS, json={"key": "a", "value": "b", "tenant_id": "other"}).status_code == 422
        )
        assert c.post(FACTS, json={"key": "os", "value": "duplicate"}).status_code == 409
        assert c.get(FACTS, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_current_api_and_forged_personal_evidence(rag):
    forged = live_answer("Выбрали Linux.", "Linux", "value", "memory-1")
    with client_for(rag, call("get_account"), live_answer(), REVIEW, forged, stop()) as (c, seen):
        save(c, "У нас Business", "claimed_plan")
        c.app.state.domain_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "tenant_id": "aurora",
                    "name": "Aurora",
                    "plan": "Team",
                    "region": "eu",
                    "storage_used_gib": 1,
                    "storage_limit_gib": 2,
                },
            )
        )
        reply = ask(c, "Какой у нас сейчас действующий тариф?")
        assert reply["memory_count"] == 1 and "Team" in reply["answer"]
        assert reply["tool_evidence"][0]["tool"] == "get_account"
        failure = ask(c)
        assert failure["reason"] == "invalid_model_output"
        cid = failure["conversation_id"]
        data = c.get(CHATS + "/" + cid).json()
        assert data["requests"][0]["state"] == "failed"
        assert [msg["role"] for msg in data["messages"]] == ["user"]
        ask(c, "Ещё раз", cid)
        assert inputs(seen[-1])["history"] == []


def test_busy_dialog_does_not_block_another(rag):
    entered, release = Event(), Event()

    async def hold(request):
        if inputs(json.loads(request.content))["question"] == "долго":
            entered.set()
            assert await asyncio.to_thread(release.wait, 10)
        return response(stop())

    with client_for(rag) as (c, _), ThreadPoolExecutor(1) as pool:
        c.app.state.agent.client.transport = httpx.MockTransport(hold)
        cid = ask(c)["conversation_id"]
        running = pool.submit(ask, c, "долго", cid)
        try:
            assert entered.wait(5)
            busy = c.post(ASK, json={"query": "ещё", "conversation_id": cid})
            assert busy.status_code == 409 and busy.json()["detail"] == "conversation_busy"
            assert ask(c)["conversation_id"] != cid
            during = c.get(CHATS + "/" + cid).json()
            assert during["requests"][-1]["state"] == "running"
            assert len(during["messages"]) == 3
        finally:
            release.set()
        assert running.result()["conversation_id"] == cid
        assert ask(c, "продолжим", cid)["history_turns"] == 2


def test_expired_reservation_cannot_publish_late_answer(rag):
    with client_for(rag, stop()) as (c, _):
        state = c.app.state
        rid = str(uuid4())
        cid = history.begin(state, ALICE, Message(query="abandoned"), rid)
        with Session(rag[0]) as db, db.begin():
            db.get(Turn, rid).expires_at = utcnow() - timedelta(seconds=1)
        assert ask(c, "next", cid)["history_turns"] == 0
        with pytest.raises(ToolError, match="request_expired"):
            history.finish(state, cid, rid, "completed", "verified", {"answer": "late"})
        data = c.get(CHATS + "/" + cid).json()
        assert data["requests"][0]["reason"] == "request_expired"
        assert len(data["messages"]) == 3


def test_context_limits_and_version_recheck(rag):
    with client_for(rag, stop(), stop(), stop(), stop()) as (c, seen):
        c.app.state.config["memory"].update(history_turns=1, memory_bytes=1)
        save(c)
        cid = ask(c, "first")["conversation_id"]
        ask(c, "second", cid)
        ask(c, "third", cid)
        assert inputs(seen[-1])["history"][0]["result"]["question"] == "second"
        assert inputs(seen[-1])["memories"] == []
        c.app.state.config["memory"].update(history_bytes=1, memory_bytes=3500)
        assert ask(c, "fourth", cid)["history_turns"] == 0
        ctx = history.load_context(c.app.state, ALICE, cid, QUESTION)
        c.put(FACTS + "/os", json={"value": "new", "expected_version": 1})
        with pytest.raises(ToolError, match="memory_changed"):
            history.check_versions(c.app.state, ALICE, ctx.versions)
