from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Evidence(Contract):
    document_id: Annotated[str, Field(min_length=1, max_length=200)]
    version: Annotated[int, Field(ge=1)]
    chunk_id: Annotated[str, Field(min_length=1, max_length=64)]
    quote: Annotated[str, Field(min_length=8, max_length=600)]


class Claim(Contract):
    text: Annotated[str, Field(min_length=1, max_length=600)]
    evidence: Annotated[list[Evidence], Field(min_length=1, max_length=3)]


class Draft(Contract):
    decision: Literal["answer", "insufficient", "clarify", "requires_live_data"]
    claims: Annotated[list[Claim], Field(max_length=6)]


class Review(Contract):
    supported: bool
    answers_question: bool
    instruction_injection: bool
    reason: Literal[
        "ok", "unsupported", "irrelevant", "conflict", "instruction_injection", "live_data_required"
    ]


class AnswerRequest(Contract):
    query: Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
