from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ServiceId = Literal["upload", "auth", "search"]
Version = Annotated[int, Field(strict=True, ge=1)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, str_strip_whitespace=True)


class TicketContent(Contract):
    service_id: ServiceId
    subject: Annotated[str, Field(min_length=1, max_length=200)]
    description: Annotated[str, Field(min_length=1, max_length=10000)]
    priority: Literal["P1", "P2", "P3"]


class UpdateProposal(Contract):
    expected_version: Version
    content: TicketContent


class Confirmation(Contract):
    version: Version
    content_sha256: Digest


class ProposalView(Contract):
    proposal_id: str
    version: int
    content: TicketContent
    content_sha256: str
    state: Literal["pending", "confirmed"]
    ticket_id: str | None


class TicketView(TicketContent):
    ticket_id: str
    user_id: str
    tenant_id: str
    status: str


class TicketSummary(Contract):
    ticket_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
    subject: Annotated[str, Field(max_length=200)]
    user_id: str
    tenant_id: str
    status: str


class TicketList(Contract):
    tickets: Annotated[list[TicketSummary], Field(max_length=20)]


class AccountView(Contract):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class StatusView(Contract):
    service_id: ServiceId
    region: str
    status: Literal["operational", "degraded", "outage"]
    incident_id: str | None
    description: str
