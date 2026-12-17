import asyncio
import os
import re
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from nimbusdesk.agent import history, memory
from nimbusdesk.agent.contracts import Message, SearchArgs, TicketId
from nimbusdesk.agent.domain import DomainClient, ToolError
from nimbusdesk.agent.stream import Events
from nimbusdesk.domain.schemas import Confirmation, ProposalView, TicketList, UpdateProposal
from nimbusdesk.identity import Principal
from nimbusdesk.rag.api import authenticate
from nimbusdesk.rag.embeddings import InputTooLong
from nimbusdesk.rag.search import SearchRequest, search


def no_overrides(request: Request):
    if request.query_params:
        raise HTTPException(422, "query_parameters_not_supported")


router = APIRouter(prefix="/v1/agent", dependencies=[Depends(no_overrides)])
User = Annotated[Principal, Depends(authenticate)]


def domain_client(request, principal):
    state = request.app.state
    # authenticate has already validated this bearer against /v1/me.
    token = request.headers["authorization"].split(None, 1)[1]
    return DomainClient(
        state.settings,
        token,
        principal,
        state.config["agent"],
        state.tracer,
        state.domain_transport,
    )


def stored(operation, *args):
    try:
        return operation(*args)
    except ToolError as error:
        raise HTTPException(error.status, error.code) from None
    except InputTooLong:
        raise HTTPException(422, "embedding_input_too_long") from None
    except Exception:
        # SQL errors may include bound values from private messages.
        raise HTTPException(503, "agent_storage_unavailable") from None


@router.get("/conversations")
def conversations(request: Request, principal: User):
    return stored(history.conversations, request.app.state, principal)


@router.get("/conversations/{cid}")
def conversation(cid: UUID, request: Request, principal: User):
    return stored(history.history, request.app.state, principal, str(cid))


@router.get("/memories")
def memories(request: Request, principal: User):
    return stored(memory.list_facts, request.app.state, principal)


@router.post("/memories", status_code=201)
def remember(body: memory.Remember, request: Request, principal: User):
    return stored(memory.write_fact, request.app.state, principal, body.key, body.value)


@router.put("/memories/{key}")
def change(key: memory.MemoryKey, body: memory.Change, request: Request, principal: User):
    return stored(
        memory.write_fact, request.app.state, principal, key, body.value, body.expected_version
    )


@router.delete("/memories/{key}")
def forget(key: memory.MemoryKey, body: memory.Expected, request: Request, principal: User):
    return stored(memory.write_fact, request.app.state, principal, key, None, body.expected_version)


@router.post("/memories/search")
def recall(body: SearchArgs, request: Request, principal: User):
    return stored(memory.recall, request.app.state, principal, body.query)


@router.post("/memories/rebuild")
def rebuild(request: Request, principal: User):
    return stored(memory.rebuild, request.app.state, principal)


@router.post("/messages")
async def message(body: Message, request: Request, principal: User):
    state = request.app.state

    def retrieve(query):
        return search(
            state.engine,
            state.embedder,
            state.config["retrieval"],
            principal,
            SearchRequest(query=query),
            state.tracer,
        )

    request_id = request.state.request_id
    key = request.headers.get("idempotency-key")
    if key is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
        raise HTTPException(422, "invalid_idempotency_key")
    admission = asyncio.create_task(
        asyncio.to_thread(stored, history.begin, state, principal, body, request_id, key)
    )
    try:
        reservation = await asyncio.shield(admission)
    except asyncio.CancelledError:
        reservation = await admission
        if isinstance(reservation, str):
            await asyncio.to_thread(
                stored,
                history.finish,
                state,
                reservation,
                request_id,
                "cancelled",
                "request_cancelled",
            )
        raise
    replay = isinstance(reservation, dict)
    cid = reservation["conversation_id"] if replay else reservation
    dialog = history.Dialog(state, principal, cid)

    async def execute(emit=None):
        status, reason, result = "failed", "agent_unavailable", None
        domain = None
        try:
            if emit:
                await emit(
                    "started",
                    {
                        "request_id": reservation["request_id"] if replay else request_id,
                        "conversation_id": cid,
                        "replayed": replay,
                    },
                )
            if replay:
                result = reservation
            else:
                domain = domain_client(request, principal)
                result = await state.agent.run(body, principal, domain, retrieve, dialog, emit)
                result.update(
                    trace_id=request.state.trace_id,
                    conversation_id=cid,
                    request_id=request_id,
                    config_version=state.config["version"],
                    config_sha256=state.config["sha256"],
                )
            reason = result["reason"]
            if result["status"] not in {"error", "limit_reached"}:
                if emit:
                    # Only publish verified claims or a server-generated fallback.
                    for offset in range(0, len(result["answer"]), 48):
                        await emit(
                            "answer_delta",
                            {"offset": offset, "text": result["answer"][offset : offset + 48]},
                        )
                        await asyncio.sleep(0)
                status = "completed"
            return result
        except (asyncio.CancelledError, TimeoutError, OSError):
            status, reason = "cancelled", "request_cancelled"
            raise
        except ToolError as error:
            reason = error.code
            raise HTTPException(error.status, error.code) from None
        except Exception:
            raise HTTPException(503, "agent_unavailable") from None
        finally:
            try:
                if not replay:
                    with state.tracer.start_as_current_span(
                        "history.finish", record_exception=False, set_status_on_exception=False
                    ) as span:
                        span.set_attribute("request.state", status)
                        await asyncio.shield(
                            asyncio.to_thread(
                                stored,
                                history.finish,
                                state,
                                cid,
                                request_id,
                                status,
                                reason,
                                result,
                                dialog.context.versions,
                                bool(key),
                            )
                        )
            finally:
                if domain:
                    await domain.close()

    if "text/event-stream" in request.headers.get("accept", ""):
        return Events(request, execute)
    return await execute()


async def control(request, principal, operation):
    state = request.app.state
    if not state.agent.slots.acquire(blocking=False):
        raise HTTPException(429, "agent_capacity_exceeded")
    domain = None
    try:
        domain = domain_client(request, principal)
        timeout = state.config["agent"]["deadline_seconds"]
        async with asyncio.timeout(timeout):
            return await operation(domain, monotonic() + timeout)
    except ToolError as error:
        raise HTTPException(error.status, error.code) from None
    except TimeoutError:
        raise HTTPException(504, "agent_deadline_exceeded") from None
    finally:
        try:
            if domain is not None:
                await domain.close()
        finally:
            state.agent.slots.release()


@router.get("/profile")
def profile(principal: User):
    return {**principal.model_dump(), "jaeger_port": int(os.environ.get("JAEGER_PORT", "16686"))}


@router.get("/tickets")
async def list_tickets(request: Request, principal: User):
    return await control(
        request,
        principal,
        lambda domain, deadline: domain.request("GET", "/v1/me/tickets", TicketList, deadline),
    )


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: TicketId, request: Request, principal: User):
    return await control(
        request,
        principal,
        lambda domain, deadline: domain.read("get_ticket", {"ticket_id": ticket_id}, deadline),
    )


@router.get("/proposals/{proposal_id}")
async def get_proposal(proposal_id: UUID, request: Request, principal: User):
    return await control(
        request, principal, lambda domain, deadline: domain.proposal(str(proposal_id), deadline)
    )


@router.put("/proposals/{proposal_id}")
async def update_proposal(
    proposal_id: UUID, body: UpdateProposal, request: Request, principal: User
):
    return await control(
        request,
        principal,
        lambda domain, deadline: domain.request(
            "PUT",
            f"/v1/ticket-proposals/{proposal_id}",
            ProposalView,
            deadline,
            body=body.model_dump(),
            retry=False,
        ),
    )


@router.post("/proposals/{proposal_id}/confirm")
async def confirm(
    proposal_id: UUID,
    body: Confirmation,
    request: Request,
    principal: User,
    idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._:-]{1,128}$")],
):
    ticket = await control(
        request,
        principal,
        lambda domain, deadline: domain.confirm(
            str(proposal_id), body.model_dump(), idempotency_key, deadline
        ),
    )
    return {"status": "created", "ticket": ticket, "request_id": request.state.request_id}
