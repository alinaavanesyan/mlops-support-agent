import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from nimbusdesk.domain.api import create_app
from nimbusdesk.domain.models import Account, AuditEvent, Proposal, Receipt, Ticket
from nimbusdesk.domain.seed import seed

from .conftest import ROOT, TOKENS, headers

CONTENT = {
    "service_id": "upload",
    "subject": "Медленная загрузка",
    "description": "Файл report.csv загружается слишком долго",
    "priority": "P2",
}


def prepare(client, user="alice", **changes):
    response = client.post("/v1/ticket-proposals", json=CONTENT | changes, headers=headers(user))
    assert response.status_code == 201, response.text
    return response.json()


def confirm(client, proposal, key="create-1", user="alice", **changes):
    body = {k: proposal[k] for k in ("version", "content_sha256")}
    return client.post(
        f"/v1/ticket-proposals/{proposal['proposal_id']}/confirm",
        json=body | changes,
        headers=headers(user) | {"Idempotency-Key": key},
    )


def count(engine, model):
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(model))


@pytest.mark.parametrize("authorization", [None, "Bearer invalid", "Basic bad"])
def test_authentication_required(domain, authorization):
    client, *_ = domain
    response = client.get(
        "/v1/account", headers={"Authorization": authorization} if authorization else {}
    )
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "user,plan,region,status",
    [
        ("alice", "Team", "eu", "operational"),
        ("boris", "Business", "us", "outage"),
    ],
)
def test_account_and_status_come_from_identity(domain, user, plan, region, status):
    client, *_ = domain
    response = client.get("/v1/account", headers=headers(user))
    assert response.json()["plan"] == plan
    response = client.get("/v1/services/auth/status", headers=headers(user))
    assert (response.json()["region"], response.json()["status"]) == (region, status)
    assert client.get("/v1/services/unknown/status", headers=headers(user)).status_code == 422


@pytest.mark.parametrize(
    "user,ticket,status",
    [
        ("alice", "T100", 200),
        ("alice", "T101", 404),
        ("alice", "T200", 404),
        ("olga", "T101", 404),
        ("olga", "T200", 404),
        ("boris", "T200", 200),
        ("boris", "T100", 404),
        ("alice", "unknown", 404),
    ],
)
def test_ticket_access(domain, user, ticket, status):
    client, *_ = domain
    response = client.get(f"/v1/tickets/{ticket}", headers=headers(user))
    assert response.status_code == status
    if status == 404:
        assert response.json() == {"detail": "ticket_not_found"}
        assert "PRIVATE-BOREALIS" not in response.text


def test_untrusted_fields_cannot_change_identity(domain):
    client, engine, *_ = domain
    assert client.get("/v1/account?tenant_id=borealis", headers=headers()).status_code == 422
    assert (
        client.get("/v1/account", headers=headers() | {"X-User-ID": "boris"}).json()["plan"]
        == "Team"
    )
    for field in ("user_id", "tenant_id", "confirmed", "ticket_id"):
        response = client.post(
            "/v1/ticket-proposals", json=CONTENT | {field: "PRIVATE-INPUT"}, headers=headers()
        )
        assert response.status_code == 422
        assert "PRIVATE-INPUT" not in response.text
    assert count(engine, Ticket) == 3


def test_schema_validation_and_no_direct_create(domain):
    client, engine, *_ = domain
    for changes in ({"service_id": "https://bad.invalid"}, {"priority": "P0"}, {"subject": "  "}):
        assert (
            client.post(
                "/v1/ticket-proposals", json=CONTENT | changes, headers=headers()
            ).status_code
            == 422
        )
    assert client.post("/v1/tickets", json=CONTENT, headers=headers()).status_code == 404
    assert count(engine, Ticket) == 3


def test_prepare_requires_separate_confirmation(domain):
    client, engine, *_ = domain
    proposal = prepare(client)
    assert proposal["state"] == "pending"
    assert proposal["ticket_id"] is None
    assert count(engine, Ticket) == 3
    path = f"/v1/ticket-proposals/{proposal['proposal_id']}/confirm"
    assert client.post(path, json={"confirmed": True}, headers=headers()).status_code == 422
    assert (
        client.post(
            path,
            json={
                "version": proposal["version"],
                "content_sha256": proposal["content_sha256"],
            },
            headers=headers(),
        ).status_code
        == 422
    )  # key is mandatory
    assert count(engine, Ticket) == 3
    assert confirm(client, proposal).status_code == 200
    assert count(engine, Ticket) == 4


def test_repeated_confirmation_same_and_different_key(domain):
    client, engine, settings, _ = domain
    proposal = prepare(client)
    first = confirm(client, proposal)
    assert first.status_code == 200
    for key in ("create-1", "create-2"):
        repeated = confirm(client, proposal, key=key)
        assert repeated.status_code == 200
        assert repeated.json() == first.json()
    assert count(engine, Ticket) == 4
    assert count(engine, Receipt) == 2
    assert (
        client.get(f"/v1/tickets/{first.json()['ticket_id']}", headers=headers()).json()
        == first.json()
    )
    with Session(engine) as db:
        created = db.scalars(select(AuditEvent).where(AuditEvent.action == "ticket.created")).all()
        assert len(created) == 1
        assert created[0].config_version == settings.configuration()["version"]
        assert len(created[0].config_sha256) == 64


def test_key_conflicts_and_user_scope(domain):
    client, engine, *_ = domain
    first, second = prepare(client), prepare(client)
    assert confirm(client, first).status_code == 200
    assert confirm(client, second).json() == {"detail": "idempotency_key_conflict"}
    assert confirm(client, first, version=2).status_code == 409
    foreign = prepare(client, user="boris")
    assert confirm(client, foreign, user="boris").status_code == 200
    assert count(engine, Ticket) == 5


def test_stale_content_confirmation_and_edit_conflicts(domain):
    client, engine, *_ = domain
    original = prepare(client)
    path = f"/v1/ticket-proposals/{original['proposal_id']}"
    changed = client.put(
        path,
        headers=headers(),
        json={
            "expected_version": 1,
            "content": CONTENT | {"subject": "Изменённая тема"},
        },
    )
    assert changed.status_code == 200
    assert changed.json()["version"] == 2
    assert confirm(client, original).status_code == 409
    assert confirm(client, changed.json(), content_sha256="0" * 64).status_code == 409
    assert count(engine, Ticket) == 3
    assert (
        client.put(
            path,
            headers=headers(),
            json={
                "expected_version": 1,
                "content": CONTENT,
            },
        ).status_code
        == 409
    )
    assert confirm(client, changed.json()).status_code == 200
    assert (
        client.put(
            path,
            headers=headers(),
            json={
                "expected_version": 2,
                "content": CONTENT,
            },
        ).status_code
        == 409
    )


@pytest.mark.parametrize("other", ["anton", "olga", "boris"])
def test_proposals_are_owner_only_even_for_operator(domain, other):
    client, engine, *_ = domain
    proposal = prepare(client)
    path = f"/v1/ticket-proposals/{proposal['proposal_id']}"
    assert client.get(path, headers=headers(other)).status_code == 404
    assert (
        client.put(
            path,
            headers=headers(other),
            json={
                "expected_version": 1,
                "content": CONTENT,
            },
        ).status_code
        == 404
    )
    assert confirm(client, proposal, user=other).status_code == 404
    assert count(engine, Ticket) == 3


def test_priority_requires_current_regional_outage(domain):
    client, engine, *_ = domain
    proposal = prepare(client, priority="P1")
    assert confirm(client, proposal).status_code == 409
    proposal = prepare(client, user="boris", service_id="auth", priority="P1")
    assert confirm(client, proposal, user="boris").status_code == 200
    assert count(engine, Ticket) == 4


def test_seed_preserves_mutations_and_created_tickets(domain):
    client, engine, *_ = domain
    proposal = prepare(client)
    ticket = confirm(client, proposal).json()
    with Session(engine) as db, db.begin():
        db.get(Account, "aurora").storage_used_gib = 499
        db.get(Ticket, "T100").status = "resolved"
    for _ in range(2):
        seed(engine, ROOT / "data/service_state.json")
    assert count(engine, Ticket) == 4
    assert count(engine, Proposal) == 1
    assert client.get("/v1/account", headers=headers()).json()["storage_used_gib"] == 499
    assert client.get("/v1/tickets/T100", headers=headers()).json()["status"] == "resolved"
    assert confirm(client, proposal).json() == ticket


def test_lost_response_then_new_application_instance(domain):
    client, engine, settings, schema = domain
    proposal = prepare(client)

    class LoseResponseOnce(httpx.BaseTransport):
        def handle_request(self, request):
            # The server processes and commits the request, but the caller never
            # receives its response. No fault injection hooks exist in production.
            response = client.send(request)
            assert response.status_code == 200
            raise httpx.ReadError("connection lost after server committed", request=request)

    with httpx.Client(transport=LoseResponseOnce(), base_url="http://testserver") as broken:
        with pytest.raises(httpx.ReadError):
            confirm(broken, proposal)
    assert count(engine, Ticket) == 4
    restarted = create_app(settings)
    if schema:
        restarted.state.engine = restarted.state.engine.execution_options(
            schema_translate_map={"nimbusdesk": schema}
        )
    with TestClient(restarted) as recovered:
        response = confirm(recovered, proposal)
        assert response.status_code == 200
        assert confirm(recovered, proposal, key="new-key").json() == response.json()
    assert count(engine, Ticket) == 4


def test_failure_before_commit_rolls_back_ticket_and_receipt(domain):
    client, engine, *_ = domain
    proposal = prepare(client)
    injected = False

    def fail_audit(connection, cursor, statement, parameters, context, executemany):
        nonlocal injected
        if not injected and "INSERT INTO" in statement and "audit_events" in statement:
            injected = True
            raise OperationalError("private SQL", {}, Exception("private DB failure"))

    event.listen(engine, "before_cursor_execute", fail_audit)
    try:
        response = confirm(client, proposal)
    finally:
        event.remove(engine, "before_cursor_execute", fail_audit)
    assert response.status_code == 503
    assert response.json() == {"detail": "database_unavailable"}
    assert count(engine, Ticket) == 3
    assert count(engine, Receipt) == 0
    assert confirm(client, proposal).status_code == 200
    assert count(engine, Ticket) == 4


@pytest.mark.postgres
@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_confirmation_across_app_instances(domain, same_key):
    client, engine, settings, schema = domain
    if not schema:
        pytest.skip("Row-lock concurrency must be verified on PostgreSQL")
    proposal = prepare(client)
    barrier = Barrier(4)

    def worker(index):
        app = create_app(settings)
        app.state.engine = app.state.engine.execution_options(
            schema_translate_map={"nimbusdesk": schema}
        )
        with TestClient(app) as other:
            barrier.wait(timeout=10)
            return confirm(other, proposal, key="shared" if same_key else f"key-{index}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(worker, range(4)))
    assert [r.status_code for r in responses] == [200] * 4
    assert len({r.json()["ticket_id"] for r in responses}) == 1
    assert count(engine, Ticket) == 4


@pytest.mark.postgres
def test_concurrent_same_key_different_proposals(domain):
    client, engine, _, schema = domain
    if not schema:
        pytest.skip("Row-lock concurrency must be verified on PostgreSQL")
    proposals = [prepare(client), prepare(client)]
    barrier = Barrier(2)

    def worker(proposal):
        barrier.wait(timeout=10)
        return confirm(client, proposal, key="shared")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(worker, proposals))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert count(engine, Ticket) == 4
    assert count(engine, Receipt) == 1


@pytest.mark.postgres
def test_concurrent_edit_and_confirmation_have_one_consistent_winner(domain):
    client, engine, _, schema = domain
    if not schema:
        pytest.skip("Row-lock concurrency must be verified on PostgreSQL")
    proposal = prepare(client)
    barrier = Barrier(2)

    def edit():
        barrier.wait(timeout=10)
        return client.put(
            f"/v1/ticket-proposals/{proposal['proposal_id']}",
            headers=headers(),
            json={"expected_version": 1, "content": CONTENT | {"subject": "New content"}},
        )

    def create():
        barrier.wait(timeout=10)
        return confirm(client, proposal)

    with ThreadPoolExecutor(max_workers=2) as pool:
        edit_future, create_future = pool.submit(edit), pool.submit(create)
        edited, created = edit_future.result(), create_future.result()
    assert sorted([edited.status_code, created.status_code]) == [200, 409]
    assert count(engine, Ticket) == (4 if created.status_code == 200 else 3)
    if created.status_code == 200:
        assert created.json()["subject"] == CONTENT["subject"]


def test_authenticated_identity(domain):
    client, *_ = domain
    for user, tenant, role in (
        ("alice", "aurora", "user"),
        ("olga", "aurora", "operator"),
        ("boris", "borealis", "user"),
    ):
        response = client.get("/v1/me", headers=headers(user))
        assert response.status_code == 200
        assert response.json() == {"user_id": user, "tenant_id": tenant, "role": role}
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me?tenant_id=borealis", headers=headers()).status_code == 422


def test_ready_and_no_secrets_in_request_logs(domain, caplog):
    client, _, settings, _ = domain
    with caplog.at_level("INFO", logger="nimbusdesk.requests"):
        response = client.get("/v1/account", headers=headers())
    assert response.status_code == 200
    assert response.headers["X-Request-ID"]
    assert response.headers["X-Config-Version"] == settings.configuration()["version"]
    assert TOKENS["alice"] not in caplog.text
    record = json.loads(caplog.records[-1].message)
    assert record["route"] == "/v1/account"
    assert client.get("/health/ready").status_code == 200
    assert client.get(f"/v1/ticket-proposals/{uuid4()}", headers=headers()).status_code == 404
