from typing import Annotated, Literal

from pydantic import Field, model_validator

from nimbusdesk.answers.contracts import Contract, Evidence
from nimbusdesk.domain.schemas import ServiceId

Query = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
ObjectId = Annotated[str, Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
TicketId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class Message(Contract):
    query: Query
    conversation_id: ObjectId | None = None
    # Explicit continuation of an owned proposal; no arbitrary client-supplied history.
    proposal_id: ObjectId | None = None


class Empty(Contract):
    pass


class SearchArgs(Contract):
    query: Query


class KnowledgeSource(Contract):
    document_id: Annotated[str, Field(min_length=1, max_length=200)]
    version: Annotated[int, Field(ge=1)]
    chunk_id: Annotated[str, Field(min_length=1, max_length=64)]
    title: Annotated[str, Field(max_length=1000)]
    text: Annotated[str, Field(max_length=10000)]
    start: Annotated[int, Field(ge=0)]
    scope: Literal["public", "tenant", "operator"]
    source_kind: str


class KnowledgeResult(Contract):
    index_id: Annotated[str, Field(min_length=1, max_length=64)]
    documents: Annotated[list[KnowledgeSource], Field(max_length=20)]


class StatusArgs(Contract):
    service_id: ServiceId


class TicketArgs(Contract):
    ticket_id: TicketId


class PrepareArgs(Contract):
    service_id: ServiceId
    subject: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
    description: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]
    priority: Literal["P1", "P2", "P3"]


class SearchCall(Contract):
    name: Literal["search_knowledge"]
    arguments: SearchArgs


class AccountCall(Contract):
    name: Literal["get_account"]
    arguments: Empty


class StatusCall(Contract):
    name: Literal["get_service_status"]
    arguments: StatusArgs


class TicketCall(Contract):
    name: Literal["get_ticket"]
    arguments: TicketArgs


class PrepareCall(Contract):
    name: Literal["prepare_ticket"]
    arguments: PrepareArgs


class CreateCall(Contract):
    # A model cannot supply confirmation authority, even with a known proposal ID.
    name: Literal["create_ticket"]
    arguments: Empty


ToolCall = SearchCall | AccountCall | StatusCall | TicketCall | PrepareCall | CreateCall


class ToolEvidence(Contract):
    observation_id: Annotated[str, Field(pattern=r"^(tool|memory|history)-[1-9][0-9]*$")]
    field: Annotated[str, Field(pattern=r"^[a-z_]+$", max_length=64)]
    value: Annotated[str, Field(min_length=1, max_length=1000)]


class Claim(Contract):
    text: Annotated[str, Field(min_length=1, max_length=600)]
    documents: Annotated[list[Evidence], Field(max_length=3)]
    tools: Annotated[list[ToolEvidence], Field(max_length=3)]

    @model_validator(mode="after")
    def evidence_required(self):
        if not self.documents and not self.tools:
            raise ValueError("Every claim requires evidence")
        return self


class AgentDraft(Contract):
    decision: Literal["answer", "insufficient", "clarify"]
    claims: Annotated[list[Claim], Field(max_length=6)]


class FinishCall(Contract):
    name: Literal["finish"]
    arguments: AgentDraft


class Step(Contract):
    # One union field makes mutually exclusive actions explicit in the provider schema,
    # rather than relying on a Python-only validator for two nullable fields.
    action: ToolCall | FinishCall

    @property
    def call(self):
        return None if isinstance(self.action, FinishCall) else self.action

    @property
    def answer(self):
        return self.action.arguments if isinstance(self.action, FinishCall) else None
