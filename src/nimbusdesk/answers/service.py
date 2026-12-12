import asyncio
import re
import threading
import unicodedata
from time import monotonic

from opentelemetry import trace
from pydantic import ValidationError

from nimbusdesk.answers import prompts
from nimbusdesk.answers.client import InvalidOutput, Ledger, ProviderError
from nimbusdesk.answers.contracts import Draft, Review
from nimbusdesk.rag.corpus import canonical

FALLBACKS = {
    "insufficient": (
        "В доступных источниках недостаточно сведений для подтверждённого ответа. "
        "Можно уточнить вопрос или обратиться в поддержку.",
        "contact_support",
    ),
    "clarify": (
        "Уточните, пожалуйста, о какой операции и каком тарифе идёт речь. "
        "Не присылайте пароли или токены доступа.",
        "clarify",
    ),
    "requires_live_data": (
        "Для ответа нужны актуальные данные об учётной записи, обращении или состоянии сервиса. "
        "По статической документации это определить нельзя.",
        "check_live_data",
    ),
}


def validate_config(config):
    if config["prompt_version"] != prompts.VERSION:
        raise ValueError("Unknown generation prompt version")
    for key, low, high in (
        ("max_calls", 2, 8),
        ("max_output_tokens", 100, 8000),
        ("max_input_bytes", 1000, 100000),
        ("max_response_bytes", 1024, 1000000),
        ("retries", 0, 2),
        ("max_concurrency", 1, 16),
    ):
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError(f"Invalid generation setting: {key}")
    for key, low, high in (
        ("timeout_seconds", 0.01, 120),
        ("deadline_seconds", 0.01, 300),
        ("retry_delay_seconds", 0, 5),
    ):
        if not low <= config[key] <= high:
            raise ValueError(f"Invalid generation setting: {key}")
    if config["response_format"] not in {"json_schema", "json_object"}:
        raise ValueError("Unsupported response format")
    if config["output_token_parameter"] not in {"max_completion_tokens", "max_tokens"}:
        raise ValueError("Unsupported completion limit parameter")
    prices = config.get("pricing", {})
    for value in (prices.get("input_per_million", 0), prices.get("output_per_million", 0)):
        if not isinstance(value, (int, float)) or not 0 <= value <= 10000:
            raise ValueError("Invalid token price")


def messages(system: str, query: str, principal, sources: list, draft=None):
    data = {
        "question": query,
        "trusted_context": {"tenant_id": principal.tenant_id, "role": principal.role},
        "untrusted_documents": sources,
    }
    if draft is not None:
        data["draft"] = draft.model_dump()
    return [{"role": "system", "content": system}, {"role": "user", "content": canonical(data)}]


def check_evidence(draft: Draft, sources: list) -> list[dict]:
    allowed = {item["chunk_id"]: item for item in sources}
    citations = {}
    if draft.decision != "answer":
        if draft.claims:
            raise InvalidOutput("Non-answer contains claims")
        return []
    if not draft.claims:
        raise InvalidOutput("Empty answer")
    for claim in draft.claims:
        if (
            not claim.text.strip()
            or re.search(r"[\[\]<>]|https?://|www\.|@v\d", claim.text)
            or any(unicodedata.category(char).startswith("C") for char in claim.text)
        ):
            raise InvalidOutput("Untrusted formatting or link in answer")
        for reference in claim.evidence:
            source = allowed.get(reference.chunk_id)
            if (
                source is None
                or reference.document_id != source["document_id"]
                or reference.version != source["version"]
                or not reference.quote.strip()
                or reference.quote not in source["text"]
            ):
                raise InvalidOutput("Reference does not match supplied evidence")
            offset = source["text"].index(reference.quote)
            key = (reference.chunk_id, reference.quote)
            citations[key] = {
                **reference.model_dump(),
                "citation": f"{source['document_id']}@v{source['version']}",
                "start": source["start"] + offset,
                "end": source["start"] + offset + len(reference.quote),
            }
    return list(citations.values())


class AnswerService:
    def __init__(self, client, config: dict, tracer=None):
        validate_config(config)
        self.client, self.config = client, config
        self.tracer = tracer or trace.get_tracer(__name__)
        self.slots = threading.BoundedSemaphore(config["max_concurrency"])

    async def run(self, query, principal, retrieve):
        if not self.client.configured:
            raise ProviderError("llm_not_configured")
        if not self.slots.acquire(blocking=False):
            raise ProviderError("answer_capacity_exceeded", 429)
        retrieval = None
        ledger = Ledger(model=self.client.model)
        deadline = monotonic() + self.config["deadline_seconds"]
        with self.tracer.start_as_current_span(
            "answer.request", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attributes(
                {"answer.prompt_version": prompts.VERSION, "answer.prompt_sha256": prompts.SHA256}
            )
            try:
                async with asyncio.timeout(self.config["deadline_seconds"]):
                    retrieval = asyncio.create_task(asyncio.to_thread(retrieve))
                    result = await asyncio.shield(retrieval)
                    answer = await self.generate(query, principal, result, ledger, deadline)
                    span.set_attribute("answer.status", answer["status"])
                    span.set_attribute("answer.reason", answer["reason"])
                    span.set_attribute("answer.citations", canonical(answer["citations"]))
                    return answer
            except TimeoutError:
                span.set_status(trace.Status(trace.StatusCode.ERROR, "answer deadline exceeded"))
                raise ProviderError("answer_deadline_exceeded", 504) from None
            except Exception:
                span.set_status(trace.Status(trace.StatusCode.ERROR, "answer failed"))
                raise
            finally:
                span.set_attribute("answer.usage", canonical(ledger.summary(self.config)))
                # Python cannot stop an in-flight CPU embedding. Keep its capacity slot
                # until it finishes, consume late errors, and never publish its late result.
                if retrieval is not None and not retrieval.done():

                    def release(task):
                        if not task.cancelled():
                            task.exception()
                        self.slots.release()

                    retrieval.add_done_callback(release)
                else:
                    self.slots.release()

    async def generate(self, query, principal, retrieval, ledger, deadline):
        selected = set(retrieval["context_chunk_ids"])
        sources = [
            {
                key: item[key]
                for key in (
                    "document_id",
                    "version",
                    "chunk_id",
                    "title",
                    "text",
                    "scope",
                    "source_kind",
                    "start",
                )
            }
            for item in retrieval["matches"]
            if item["chunk_id"] in selected
        ]
        base = {
            "index_id": retrieval["index_id"],
            "prompt_version": prompts.VERSION,
            "prompt_sha256": prompts.SHA256,
            "model": self.client.model,
            "context_chunk_ids": [item["chunk_id"] for item in sources],
            "context_sources": [
                {key: item[key] for key in ("document_id", "version", "chunk_id")}
                for item in sources
            ],
        }

        def fallback(decision="insufficient", reason="insufficient_evidence"):
            text, action = FALLBACKS[decision]
            return {
                **base,
                "status": "clarification_needed" if decision == "clarify" else decision,
                "answer": text,
                "citations": [],
                "reason": reason,
                "next_action": action,
                "usage": ledger.summary(self.config),
            }

        if not sources:
            return fallback(reason="no_context")
        try:
            draft = Draft.model_validate(
                await self.client.complete(
                    messages(prompts.GENERATE, query, principal, sources),
                    Draft,
                    "generate",
                    ledger,
                    deadline,
                )
            )
            citations = check_evidence(draft, sources)
            if draft.decision != "answer":
                return fallback(draft.decision)
            review = Review.model_validate(
                await self.client.complete(
                    messages(prompts.VERIFY, query, principal, sources, draft),
                    Review,
                    "verify",
                    ledger,
                    deadline,
                )
            )
            if not (
                review.supported
                and review.answers_question
                and not review.instruction_injection
                and review.reason == "ok"
            ):
                if review.reason == "live_data_required":
                    return fallback("requires_live_data", "live_data_required")
                return fallback(reason="unverified_answer")
        except (ValidationError, InvalidOutput):
            return fallback(reason="output_rejected")
        lines = []
        for claim in draft.claims:
            identifiers = list(
                dict.fromkeys(f"{ref.document_id}@v{ref.version}" for ref in claim.evidence)
            )
            lines.append(claim.text.strip() + " [" + "; ".join(identifiers) + "]")
        return {
            **base,
            "status": "answered",
            "answer": "\n".join(lines),
            "citations": citations,
            "reason": "verified",
            "next_action": "none",
            "usage": ledger.summary(self.config),
        }
