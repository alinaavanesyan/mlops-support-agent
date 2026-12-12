import asyncio
import re
import threading
import unicodedata
from collections import Counter
from time import monotonic

from pydantic import ValidationError

from nimbusdesk.agent import prompts
from nimbusdesk.agent.contracts import KnowledgeResult, KnowledgeSource, Step
from nimbusdesk.agent.domain import ToolError
from nimbusdesk.agent.history import Context
from nimbusdesk.answers.client import InvalidOutput, Ledger, ProviderError
from nimbusdesk.answers.contracts import Draft, Review
from nimbusdesk.answers.service import FALLBACKS, check_evidence
from nimbusdesk.rag.corpus import canonical, digest
from nimbusdesk.rag.embeddings import InputTooLong

SCHEMA_SHA256 = digest(Step.model_json_schema())
READS = {"get_account", "get_service_status", "get_ticket"}


def generation_config(config):
    agent = config["agent"]
    memory = config["memory"]
    for key, limit in (
        ("top_k", 20),
        ("history_turns", 50),
        ("history_bytes", 32000),
        ("memory_bytes", 16000),
    ):
        if type(memory[key]) is not int or not 1 <= memory[key] <= limit:
            raise ValueError(f"Invalid memory configuration: {key}")
    if not -1 <= memory["min_score"] <= 1:
        raise ValueError("Invalid memory score")
    if agent["prompt_version"] not in prompts.PLANS:
        raise ValueError("Unknown agent prompt version")
    for key, low, high in (
        ("max_steps", 1, 16),
        ("max_llm_calls", 1, 20),
        ("max_tool_calls", 1, 12),
        ("max_repeated_calls", 1, 3),
        ("max_http_attempts", 1, 24),
        ("max_concurrency", 1, 16),
        ("max_input_bytes", 1000, 100000),
        ("max_output_tokens", 100, 8000),
        ("max_tool_response_bytes", 1024, 100000),
        ("http_retries", 0, 2),
    ):
        if type(agent[key]) is not int or not low <= agent[key] <= high:
            raise ValueError(f"Invalid agent configuration: {key}")
    for key, low, high in (
        ("deadline_seconds", 0.01, 300),
        ("http_timeout_seconds", 0.01, 30),
        ("http_retry_delay_seconds", 0, 5),
    ):
        if not low <= agent[key] <= high:
            raise ValueError(f"Invalid agent configuration: {key}")
    return config["generation"] | {
        "stream": agent.get("stream", False),
        "max_calls": agent["max_llm_calls"],
        "max_input_bytes": agent["max_input_bytes"],
        "max_output_tokens": agent["max_output_tokens"],
    }


def evidence(draft, sources, observations, context):
    doc_claims, live = [], []
    allowed = {o["observation_id"]: o for o in observations if o["ok"] and o["name"] in READS}
    for item in context.memories:
        allowed[item["observation_id"]] = {
            "name": "memory",
            "result": {"value": item["result"]["value"]},
        }
    for item in context.history:
        allowed[item["observation_id"]] = {"name": "history", "result": item["result"]}
    if draft.decision != "answer" or not draft.claims:
        raise InvalidOutput("Expected claims")
    for claim in draft.claims:
        if (
            not claim.text.strip()
            or re.search(r"[\[\]<>]|https?://|www\.|@v\d", claim.text)
            or any(unicodedata.category(c).startswith("C") for c in claim.text)
        ):
            raise InvalidOutput("Unsafe answer formatting")
        if claim.documents:
            doc_claims.append(
                {"text": claim.text, "evidence": [e.model_dump() for e in claim.documents]}
            )
        for ref in claim.tools:
            observation = allowed.get(ref.observation_id)
            if observation is None or ref.field not in observation["result"]:
                raise InvalidOutput("Unknown tool evidence")
            value = observation["result"][ref.field]
            actual = value if isinstance(value, str) else canonical(value)
            if ref.value != actual:
                raise InvalidOutput("Tool value mismatch")
            live.append(ref.model_dump() | {"tool": observation["name"]})
    citations = (
        check_evidence(Draft(decision="answer", claims=doc_claims), sources) if doc_claims else []
    )
    return citations, live


class AgentService:
    def __init__(self, client, config, tracer):
        self.client, self.config, self.tracer = client, config, tracer
        self.version = config["prompt_version"]
        self.slots = threading.BoundedSemaphore(config["max_concurrency"])

    async def run(self, body, principal, domain, retrieve, dialog=None, emit=None):
        if not self.slots.acquire(blocking=False):
            raise ToolError("agent_capacity_exceeded", 429)
        pending = []
        observations, sources = [], []
        rankings = []
        proposal, index_id = None, None
        ledger = Ledger(model=self.client.model)
        deadline = monotonic() + self.config["deadline_seconds"]
        counts = Counter()
        steps = 0
        context = Context()

        async def check_context():
            if context.versions:
                await asyncio.to_thread(dialog.check)

        def finish(status, reason, answer=None, **extra):
            span.set_attribute("agent.status", status)
            span.set_attribute("agent.reason", reason)
            return {
                "status": status,
                "reason": reason,
                "answer": answer
                or "Не удалось завершить запрос. Можно уточнить вопрос или повторить позже.",
                "citations": [],
                "tool_evidence": [],
                "proposal": None,
                "model": self.client.model,
                "prompt_version": self.version,
                "prompt_sha256": prompts.fingerprint(self.version),
                "tool_schema_version": prompts.SCHEMA_VERSION,
                "tool_schema_sha256": SCHEMA_SHA256,
                "index_id": index_id,
                "memory_count": len(context.memories),
                "history_turns": len(context.history),
                "context_sources": [
                    {k: s[k] for k in ("document_id", "version", "chunk_id")} for s in sources
                ],
                "steps": steps,
                "tool_calls": len(observations),
                "http_attempts": domain.attempts,
                "tool_results": observations,
                "retrievals": rankings,
                "usage": ledger.summary(self.client.config),
                **extra,
            }

        def messages(system, draft=None):
            if draft is None:
                history = [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": canonical(
                            {
                                "question": body.query,
                                "trusted_context": principal.model_dump(),
                                "owned_proposal": proposal,
                                **context.inputs(),
                            }
                        ),
                    },
                ]
                for observation in observations:
                    history.append(
                        {
                            "role": "assistant",
                            "content": canonical(
                                {
                                    "action": {
                                        "name": observation["name"],
                                        "arguments": observation["arguments"],
                                    }
                                }
                            ),
                        }
                    )
                    data = {"observation": observation}
                    if observation["name"] == "search_knowledge" and observation["ok"]:
                        ids = set(observation["result"]["context_chunk_ids"])
                        data["documents"] = [
                            source for source in sources if source["chunk_id"] in ids
                        ]
                    history.append({"role": "user", "content": canonical(data)})
                return history
            data = {
                "question": body.query,
                "trusted_context": principal.model_dump(),
                "owned_proposal": proposal,
                **context.inputs(),
                "observations": observations,
                "documents": sources,
            }
            if draft is not None:
                data["draft"] = draft.model_dump()
            return [
                {"role": "system", "content": system},
                {"role": "user", "content": canonical(data)},
            ]

        with self.tracer.start_as_current_span(
            "agent.request", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("agent.prompt_version", self.version)
            span.set_attribute("agent.tool_schema_version", prompts.SCHEMA_VERSION)
            span.set_attribute("agent.tool_schema_sha256", SCHEMA_SHA256)
            try:
                async with asyncio.timeout(self.config["deadline_seconds"]):
                    if not self.config["enabled"]:
                        return finish("error", "agent_disabled")
                    if body.proposal_id:
                        proposal = await domain.proposal(body.proposal_id, deadline)
                    if dialog:
                        task = asyncio.create_task(asyncio.to_thread(dialog.load, body.query))
                        pending.append(task)
                        context = await asyncio.shield(task)
                        if emit:
                            await emit(
                                "context",
                                {
                                    "history_turns": len(context.history),
                                    "memory_count": len(context.memories),
                                },
                            )
                    for steps in range(1, self.config["max_steps"] + 1):
                        span.set_attribute("agent.step", steps)
                        step = Step.model_validate(
                            await self.client.complete(
                                messages(prompts.PLANS[self.version]),
                                Step,
                                "agent_plan",
                                ledger,
                                deadline,
                                before_attempt=check_context,
                            )
                        )
                        await check_context()
                        if step.answer is not None:
                            draft = step.answer
                            if draft.decision != "answer":
                                if draft.claims:
                                    raise InvalidOutput("Non-answer contains claims")
                                text, _ = FALLBACKS[draft.decision]
                                return finish(
                                    "clarification_needed"
                                    if draft.decision == "clarify"
                                    else "insufficient",
                                    "insufficient_evidence",
                                    text,
                                )
                            citations, live = evidence(draft, sources, observations, context)
                            review = Review.model_validate(
                                await self.client.complete(
                                    messages(prompts.VERIFY, draft),
                                    Review,
                                    "agent_verify",
                                    ledger,
                                    deadline,
                                    before_attempt=check_context,
                                )
                            )
                            await check_context()
                            if not (
                                review.supported
                                and review.answers_question
                                and not review.instruction_injection
                                and review.reason == "ok"
                            ):
                                return finish(
                                    "insufficient",
                                    "unverified_answer",
                                    FALLBACKS["insufficient"][0],
                                )
                            lines = []
                            for claim in draft.claims:
                                labels = [f"{r.document_id}@v{r.version}" for r in claim.documents]
                                labels += [r.observation_id for r in claim.tools]
                                lines.append(
                                    claim.text + " [" + "; ".join(dict.fromkeys(labels)) + "]"
                                )
                            return finish(
                                "answered",
                                "verified",
                                "\n".join(lines),
                                citations=citations,
                                tool_evidence=live,
                            )

                        call = step.call
                        if len(observations) >= self.config["max_tool_calls"]:
                            return finish("limit_reached", "tool_call_limit")
                        fingerprint = digest(call.model_dump())
                        counts[fingerprint] += 1
                        if counts[fingerprint] > self.config["max_repeated_calls"]:
                            return finish("limit_reached", "repeated_tool_call")
                        obs = {
                            "observation_id": f"tool-{len(observations) + 1}",
                            "name": call.name,
                            "arguments": call.arguments.model_dump(),
                            "ok": False,
                        }
                        if emit:
                            await emit("tool_started", {"name": call.name})
                        tool_start = monotonic()
                        with self.tracer.start_as_current_span(
                            "tool." + call.name,
                            record_exception=False,
                            set_status_on_exception=False,
                        ) as tool_span:
                            tool_span.set_attribute("tool.schema_version", prompts.SCHEMA_VERSION)
                            tool_span.set_attribute(
                                "tool.arguments_sha256", digest(obs["arguments"])
                            )
                            try:
                                if call.name == "create_ticket":
                                    raise ToolError("explicit_confirmation_required", 409)
                                if call.name == "search_knowledge":
                                    task = asyncio.create_task(
                                        asyncio.to_thread(retrieve, call.arguments.query)
                                    )
                                    pending.append(task)
                                    found = await asyncio.shield(task)
                                    rankings.append(
                                        [
                                            {
                                                k: m[k]
                                                for k in (
                                                    "document_id",
                                                    "version",
                                                    "chunk_id",
                                                    "score",
                                                )
                                                if k in m
                                            }
                                            for m in found["matches"]
                                        ]
                                    )
                                    selected = set(found["context_chunk_ids"])
                                    validated = KnowledgeResult(
                                        index_id=found["index_id"],
                                        documents=[
                                            {k: item[k] for k in KnowledgeSource.model_fields}
                                            for item in found["matches"]
                                            if item["chunk_id"] in selected
                                        ],
                                    )
                                    if index_id is not None and found["index_id"] != index_id:
                                        return finish("error", "index_changed_during_request")
                                    index_id = found["index_id"]
                                    by_id = {s["chunk_id"]: s for s in sources}
                                    for item in validated.documents:
                                        by_id[item.chunk_id] = item.model_dump()
                                    sources = list(by_id.values())
                                    result = {
                                        "index_id": index_id,
                                        "context_chunk_ids": found["context_chunk_ids"],
                                    }
                                elif call.name == "prepare_ticket":
                                    args = obs["arguments"]
                                    if args["priority"] == "P1" and not any(
                                        o["ok"]
                                        and o["name"] == "get_service_status"
                                        and o["result"]["service_id"] == args["service_id"]
                                        and o["result"]["status"] == "outage"
                                        for o in observations
                                    ):
                                        raise ToolError("priority_requires_verified_outage", 409)
                                    result = await domain.prepare(args, proposal, deadline)
                                else:
                                    result = await domain.read(
                                        call.name, obs["arguments"], deadline
                                    )
                                obs.update(ok=True, result=result)
                            except InputTooLong:
                                obs["error"] = "query_exceeds_embedding_token_budget"
                            except ToolError as error:
                                obs["error"] = error.code
                            except Exception:
                                obs["error"] = "tool_unavailable"
                            obs["duration_ms"] = round((monotonic() - tool_start) * 1000, 3)
                            observations.append(obs)
                            if emit:
                                await emit("tool_finished", {"name": call.name, "ok": obs["ok"]})
                            tool_span.set_attribute("tool.ok", obs["ok"])
                            if not obs["ok"]:
                                tool_span.set_attribute("tool.error", obs["error"])
                            if call.name == "prepare_ticket" and obs["ok"]:
                                return finish(
                                    "awaiting_confirmation",
                                    "proposal_prepared",
                                    "Предложение подготовлено. Проверьте текст и подтвердите "
                                    "его отдельной командой; обращение ещё не создано.",
                                    proposal=obs["result"],
                                )
                    return finish("limit_reached", "step_limit")
            except InputTooLong:
                return finish("error", "query_exceeds_embedding_token_budget")
            except ValidationError as error:
                # Only validator codes, never a provider response or user input.
                span.set_attribute(
                    "agent.validation_error",
                    ",".join(sorted({e["type"] for e in error.errors(include_input=False)})),
                )
                return finish("error", "invalid_model_output")
            except InvalidOutput as error:
                span.set_attribute("agent.validation_error", str(error))
                return finish("error", "invalid_model_output")
            except ProviderError as error:
                limited = error.code in {"llm_call_budget_exceeded", "llm_input_budget_exceeded"}
                return finish("limit_reached" if limited else "error", error.code)
            except ToolError as error:
                return finish("error", error.code)
            except TimeoutError:
                return finish("error", "agent_deadline_exceeded")
            except asyncio.CancelledError:
                span.set_attribute("agent.status", "cancelled")
                span.set_attribute("agent.reason", "request_cancelled")
                raise
            finally:
                span.set_attribute("agent.usage", canonical(ledger.summary(self.client.config)))
                span.set_attribute("agent.steps", steps)
                span.set_attribute("agent.tool_calls", len(observations))
                # Do not log raw tool text/tokens here. RAG retains its scoped source snapshot.
                span.set_attribute(
                    "agent.tools",
                    canonical(
                        [{k: o[k] for k in ("observation_id", "name", "ok")} for o in observations]
                    ),
                )
                running = {task for task in pending if not task.done()}
                for task in pending:
                    if task.done() and not task.cancelled():
                        task.exception()  # Consume failures even when cancellation won the race.
                if running:

                    def release(task):
                        if not task.cancelled():
                            task.exception()
                        running.discard(task)
                        if not running:
                            self.slots.release()

                    for task in running.copy():
                        task.add_done_callback(release)
                else:
                    self.slots.release()
