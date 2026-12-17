from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from nimbusdesk.app import create_app
from nimbusdesk.settings import Settings
from tests.conftest import TOKENS, headers
from tests.test_agent import REVIEW, call, live_answer
from tests.test_memory import client_for
from tests.test_rag import rag as rag


def test_public_shell_does_not_expose_credentials_or_private_endpoints():
    settings = Settings(database_url="sqlite://", tokens=TOKENS, llm_api_key="not-a-public-string")
    with TestClient(create_app(settings)) as client:
        shell = client.get("/")
        assert shell.status_code == 200
        assert "frame-ancestors 'none'" in shell.headers["content-security-policy"]
        for file in Path("src/nimbusdesk/web").iterdir():
            response = client.get("/web/" + file.name)
            assert response.status_code == 200
            assert not any(
                secret in response.text for secret in [settings.llm_api_key, *TOKENS.values()]
            )
        for path in ["profile", "tickets", "tickets/T100", "conversations", "memories"]:
            assert client.get("/v1/agent/" + path).status_code == 401


@pytest.mark.parametrize(
    ("name", "expected"),
    [("alice", {"T100"}), ("anton", {"T101"}), ("olga", set()), ("boris", {"T200"})],
)
def test_ticket_listing_is_scoped(domain, name, expected):
    client = domain[0]
    response = client.get("/v1/me/tickets", headers=headers(name))
    assert response.status_code == 200
    assert {t["ticket_id"] for t in response.json()["tickets"]} == expected
    assert "description" not in response.text
    assert client.get("/v1/me/tickets?user_id=boris", headers=headers(name)).status_code == 422


def test_agent_scopes_ticket_summaries_and_details(rag):
    async def upstream(request):
        assert request.headers["authorization"] == headers()["Authorization"]
        ticket = dict(
            user_id="alice", tenant_id="aurora", ticket_id="T100", subject="Test", status="open"
        )
        if request.url.path == "/v1/me/tickets":
            return httpx.Response(200, json={"tickets": [ticket]})
        assert request.url.path == "/v1/tickets/T100"
        return httpx.Response(
            200, json=ticket | {"description": "test", "priority": "P2", "service_id": "upload"}
        )

    with client_for(rag) as (client, _):
        client.app.state.domain_transport = httpx.MockTransport(upstream)
        assert client.get("/v1/agent/profile").json()["user_id"] == "alice"
        assert client.get("/v1/agent/tickets").json()["tickets"][0]["ticket_id"] == "T100"
        assert client.get("/v1/agent/tickets/T100").json()["description"] == "test"
        foreign = dict(
            user_id="boris",
            tenant_id="borealis",
            ticket_id="T200",
            subject="PRIVATE",
            status="open",
        )
        client.app.state.domain_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"tickets": [foreign]})
        )
        result = client.get("/v1/agent/tickets")
        assert result.status_code == 502 and "PRIVATE" not in result.text


def test_history_preview_and_metrics_are_owner_only(rag):
    with client_for(rag, call("get_account"), live_answer(), REVIEW) as (client, _):
        account = dict(
            plan="Team",
            tenant_id="aurora",
            region="eu",
            name="Aurora",
            storage_used_gib=123,
            storage_limit_gib=456,
        )
        client.app.state.domain_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=account)
        )
        r = client.post(
            "/v1/agent/messages", json={"query": "Тариф?"}, headers={"Idempotency-Key": "web"}
        )
        assert r.json()["status"] == "answered"
        path = "/v1/agent/conversations"
        assert client.get(path).json()[0]["title"] == "Тариф?"
        assert client.get(path, headers=headers("anton")).json() == []
        history = client.get(path + "/" + r.json()["conversation_id"])
        details = history.json()["requests"][0]["details"]
        assert details["trace_id"] == r.headers["x-trace-id"]
        assert details["usage"]["calls"] == 3
        assert details["tool_results"][0]["name"] == "get_account"
        assert "storage_used_gib" not in history.text
