import hashlib
import json
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nimbusdesk.db import build_engine
from nimbusdesk.domain.models import Account, AuditEvent, Identity, Proposal, Receipt, ServiceStatus
from nimbusdesk.domain.models import Ticket as TicketRow
from nimbusdesk.domain.schemas import (
    AccountView,
    Confirmation,
    ProposalView,
    ServiceId,
    StatusView,
    TicketContent,
    TicketList,
    TicketSummary,
    TicketView,
    UpdateProposal,
)
from nimbusdesk.identity import Principal
from nimbusdesk.settings import Settings
from nimbusdesk.telemetry import install_telemetry

bearer = HTTPBearer(auto_error=False)


def digest(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine, expire_on_commit=False) as db:
        yield db


DB = Annotated[Session, Depends(session)]


def identity(
    request: Request,
    db: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Identity:
    user_id = None
    if credentials and credentials.scheme.lower() == "bearer":
        token_hash = hashlib.sha256(credentials.credentials.encode()).hexdigest()
        user_id = request.app.state.token_users.get(token_hash)
    user = db.get(Identity, user_id) if user_id else None
    if user is None:
        raise HTTPException(401, "authentication_required", headers={"WWW-Authenticate": "Bearer"})
    return user


User = Annotated[Identity, Depends(identity)]


def lock_user(db: Session, user: Identity) -> None:
    # Serializes this user's mutations across processes, including keys reused for
    # different proposals. SQLite contract tests serialize through BEGIN IMMEDIATE.
    db.execute(select(Identity.user_id).where(Identity.user_id == user.user_id).with_for_update())


def owned_proposal(db: Session, user: Identity, proposal_id: UUID) -> Proposal:
    proposal = db.scalar(
        select(Proposal).where(
            Proposal.proposal_id == str(proposal_id),
            Proposal.user_id == user.user_id,
            Proposal.tenant_id == user.tenant_id,
        )
    )
    if proposal is None:
        raise HTTPException(404, "proposal_not_found")
    return proposal


def audit(db: Session, request: Request, user: Identity, action: str, resource_id: str):
    config = request.app.state.config
    db.add(
        AuditEvent(
            event_id=str(uuid4()),
            request_id=request.state.request_id,
            user_id=user.user_id,
            tenant_id=user.tenant_id,
            action=action,
            resource_id=resource_id,
            config_version=config["version"],
            config_sha256=config["sha256"],
        )
    )


def no_query_overrides(request: Request):
    if request.query_params:
        raise HTTPException(422, "query_parameters_not_supported")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env(require_tokens=True)
    engine = build_engine(settings.database_url)
    config = settings.configuration()

    @asynccontextmanager
    async def lifespan(app):
        yield
        provider.shutdown()
        engine.dispose()

    app = FastAPI(title="NimbusDesk domain API", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.config = config
    app.state.token_users = {
        hashlib.sha256(token.encode()).hexdigest(): user for user, token in settings.tokens.items()
    }
    provider = install_telemetry(app, "nimbusdesk-domain", config, settings.otlp_endpoint)

    @app.get("/v1/me", response_model=Principal, dependencies=[Depends(no_query_overrides)])
    def me(user: User):
        return {"user_id": user.user_id, "tenant_id": user.tenant_id, "role": user.role}

    @app.exception_handler(SQLAlchemyError)
    async def database_failure(request, exc):
        # DB exceptions may contain credentials, SQL parameters or private content.
        return JSONResponse(status_code=503, content={"detail": "database_unavailable"})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        errors = [{k: e[k] for k in ("loc", "msg", "type")} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.get("/health/live")
    def live():
        return {"status": "ok", "config_version": config["version"]}

    @app.get("/health/ready")
    def ready(db: DB):
        # Require migrations, a seed, and configured users. Never print the tokens.
        db.execute(text("SELECT 1"))
        users = set(db.scalars(select(Identity.user_id)))
        seeded = bool(settings.tokens) and set(settings.tokens).issubset(users)
        return JSONResponse(
            status_code=200 if seeded else 503,
            content={
                "status": "ok" if seeded else "not_seeded",
                "database": "ok",
                "config_version": config["version"],
            },
        )

    api_options = {"dependencies": [Depends(no_query_overrides)]}

    @app.get("/v1/account", response_model=AccountView, **api_options)
    def get_account(db: DB, user: User):
        return db.get(Account, user.tenant_id)

    @app.get("/v1/services/{service_id}/status", response_model=StatusView, **api_options)
    def get_status(service_id: ServiceId, db: DB, user: User):
        account = db.get(Account, user.tenant_id)
        status = db.get(ServiceStatus, (service_id, account.region))
        if status is None:
            raise HTTPException(404, "service_status_not_found")
        return status

    def visible_tickets(user):
        query = select(TicketRow).where(TicketRow.tenant_id == user.tenant_id)
        return query.where(TicketRow.user_id == user.user_id)

    @app.get("/v1/me/tickets", response_model=TicketList, **api_options)
    def list_tickets(db: DB, user: User):
        query = visible_tickets(user).order_by(TicketRow.ticket_id.desc()).limit(20)
        return TicketList(tickets=[TicketSummary.model_validate(t) for t in db.scalars(query)])

    @app.get("/v1/tickets/{ticket_id}", response_model=TicketView, **api_options)
    def get_ticket(ticket_id: str, db: DB, user: User):
        ticket = db.scalar(visible_tickets(user).where(TicketRow.ticket_id == ticket_id))
        if ticket is None:
            # Same result for missing and forbidden resources: no existence oracle.
            raise HTTPException(404, "ticket_not_found")
        return ticket

    @app.post("/v1/ticket-proposals", response_model=ProposalView, status_code=201, **api_options)
    def prepare(content: TicketContent, request: Request, db: DB, user: User):
        lock_user(db, user)
        payload = content.model_dump()
        proposal = Proposal(
            proposal_id=str(uuid4()),
            user_id=user.user_id,
            tenant_id=user.tenant_id,
            content=payload,
            content_sha256=digest(payload),
        )
        db.add(proposal)
        audit(db, request, user, "proposal.prepared", proposal.proposal_id)
        db.commit()
        return proposal

    @app.get("/v1/ticket-proposals/{proposal_id}", response_model=ProposalView, **api_options)
    def get_proposal(proposal_id: UUID, db: DB, user: User):
        return owned_proposal(db, user, proposal_id)

    @app.put("/v1/ticket-proposals/{proposal_id}", response_model=ProposalView, **api_options)
    def update_proposal(
        proposal_id: UUID, body: UpdateProposal, request: Request, db: DB, user: User
    ):
        lock_user(db, user)
        proposal = owned_proposal(db, user, proposal_id)
        if proposal.state != "pending" or proposal.version != body.expected_version:
            raise HTTPException(409, "proposal_not_editable_or_stale")
        proposal.content = body.content.model_dump()
        proposal.content_sha256 = digest(proposal.content)
        proposal.version += 1
        audit(db, request, user, "proposal.updated", proposal.proposal_id)
        db.commit()
        return proposal

    @app.post(
        "/v1/ticket-proposals/{proposal_id}/confirm", response_model=TicketView, **api_options
    )
    def confirm(
        proposal_id: UUID,
        body: Confirmation,
        request: Request,
        db: DB,
        user: User,
        idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._:-]{1,128}$")],
    ):
        lock_user(db, user)
        fingerprint = digest({"proposal_id": str(proposal_id), **body.model_dump()})
        receipt_id = (user.tenant_id, user.user_id, "create_ticket", idempotency_key)
        receipt = db.get(Receipt, receipt_id)
        if receipt:
            if receipt.fingerprint != fingerprint:
                raise HTTPException(409, "idempotency_key_conflict")
            audit(db, request, user, "ticket.replayed", receipt.result["ticket_id"])
            db.commit()
            return receipt.result

        proposal = owned_proposal(db, user, proposal_id)
        if proposal.version != body.version or proposal.content_sha256 != body.content_sha256:
            raise HTTPException(409, "proposal_changed")
        if proposal.state == "confirmed":
            # A different idempotency key cannot create a second ticket either.
            result = TicketView.model_validate(db.get(TicketRow, proposal.ticket_id)).model_dump()
            action = "ticket.replayed"
        else:
            if proposal.content["priority"] == "P1":
                account = db.get(Account, user.tenant_id)
                status = db.get(ServiceStatus, (proposal.content["service_id"], account.region))
                if status is None or status.status != "outage":
                    raise HTTPException(409, "priority_requires_confirmed_outage")
            ticket = TicketRow(
                ticket_id=f"T-{uuid4()}",
                user_id=user.user_id,
                tenant_id=user.tenant_id,
                status="open",
                **proposal.content,
            )
            db.add(ticket)
            db.flush()
            proposal.ticket_id = ticket.ticket_id
            proposal.state = "confirmed"
            result = TicketView.model_validate(ticket).model_dump()
            action = "ticket.created"

        db.add(
            Receipt(
                tenant_id=user.tenant_id,
                user_id=user.user_id,
                operation="create_ticket",
                key=idempotency_key,
                fingerprint=fingerprint,
                result=result,
            )
        )
        audit(db, request, user, action, result["ticket_id"])
        # Ticket, proposal, receipt and audit event commit atomically BEFORE response delivery.
        db.commit()
        return result

    return app
