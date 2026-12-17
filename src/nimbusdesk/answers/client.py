import asyncio
import json
import math
import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import urlsplit

import certifi
import httpx
from opentelemetry import trace

from nimbusdesk.answers import prompts
from nimbusdesk.rag.corpus import canonical
from nimbusdesk.settings import Settings


def provider_schema(schema, config):
    # Canonical sorting moves arguments ahead of name in every action.
    # Preserve the declared order for the treatment, independent of hash canonicalization.
    raw = schema.model_json_schema()
    return json.loads(canonical(raw)) if config.get("sort_schema_keys", False) else raw


class ProviderError(Exception):
    def __init__(self, code: str, status: int = 503):
        super().__init__(code)
        self.code, self.status = code, status


class InvalidOutput(Exception):
    pass


async def read_completion(response, limit, attempt, started):
    """Consume bounded OpenAI data frames. Never expose a partial action to the planner."""
    if "text/event-stream" not in response.headers.get("content-type", ""):
        raw = bytearray()
        async for part in response.aiter_bytes():
            raw.extend(part)
            if len(raw) > limit:
                raise ProviderError("llm_response_too_large", 502)
        return json.loads(raw)
    buf = b""
    pieces = []
    size = wire = 0
    usage = finish = None
    async for part in response.aiter_bytes():
        wire += len(part)
        if wire > limit * 24:
            raise ProviderError("llm_response_too_large", 502)
        buf += part
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return {
                    "choices": [{"finish_reason": finish, "message": {"content": "".join(pieces)}}],
                    "usage": usage,
                }
            event = json.loads(data)
            if event.get("usage"):
                usage = event["usage"]
            for choice in event["choices"]:
                delta = choice["delta"]
                if choice.get("index", 0) != 0 or any(
                    delta.get(k) for k in ("refusal", "tool_calls", "function_call")
                ):
                    raise InvalidOutput("Rejected stream")
                if chunk := delta.get("content"):
                    if not isinstance(chunk, str) or finish:
                        raise InvalidOutput("Malformed stream")
                    if chunk.strip():
                        attempt.setdefault("ttft_ms", round((monotonic() - started) * 1000, 3))
                    size += len(chunk.encode())
                    if size > limit:
                        raise ProviderError("llm_response_too_large", 502)
                    pieces.append(chunk)
                finish = choice.get("finish_reason") or finish
    raise httpx.ReadError("incomplete provider stream")


@dataclass
class Ledger:
    model: str = ""
    attempts: list[dict] = field(default_factory=list)

    def summary(self, config: dict) -> dict:
        complete = all(item.get("usage") is not None for item in self.attempts)
        usage = {
            key: sum((item.get("usage") or {}).get(key, 0) for item in self.attempts)
            for key in ("input_tokens", "output_tokens")
        }
        prices = config.get("pricing", {})
        priced = all(key in prices for key in ("input_per_million", "output_per_million"))
        priced = priced and prices.get("model") == self.model
        cost = (
            sum(
                usage[key + "_tokens"] * prices[key + "_per_million"] / 1e6
                for key in ("input", "output")
            )
            if priced and complete
            else None
        )
        return {
            "calls": len(self.attempts),
            **usage,
            "usage_complete": complete,
            "cost": cost,
            "cost_estimate_kind": "uncached_input_upper_bound" if cost is not None else None,
            "currency": prices.get("currency", "USD"),
            "cost_unavailable_reason": None
            if cost is not None
            else ("usage_incomplete" if not complete else "pricing_not_configured"),
            "attempts": self.attempts,
        }


def retry_delay(value: str | None, default: float) -> float:
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return default
    return max(0.0, delay) if math.isfinite(delay) else default


class ChatClient:
    """Explicit OpenAI-compatible Chat Completions adapter. No tools, redirects or SDK retries."""

    def __init__(
        self,
        settings: Settings,
        config: dict,
        tracer=None,
        transport=None,
        prompt_version=prompts.VERSION,
        prompt_sha256=prompts.SHA256,
    ):
        parsed = urlsplit(settings.llm_base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "LLM_BASE_URL must be an HTTP(S) base URL without credentials or query"
            )
        self.settings, self.config = settings, config
        self.prompt_version, self.prompt_sha256 = prompt_version, prompt_sha256
        # Preserve normal public roots and explicitly add the deployment's CA.
        # Do not let proxy/SSL environment variables disable verification.
        self.tls_context = ssl.create_default_context(cafile=certifi.where())
        if settings.llm_ca_bundle:
            self.tls_context.load_verify_locations(cafile=settings.llm_ca_bundle)
        self.model = settings.llm_model or config["model"]
        self.tracer = tracer or trace.get_tracer(__name__)
        self.transport, self._client = transport, None
        self.budget = None
        self.observe_input = None
        self.last_status, self.last_checked_at = "configured_unverified", None

    @property
    def configured(self) -> bool:
        return bool(self.model.strip()) and (
            bool(self.settings.llm_api_key) or not self.config["require_api_key"]
        )

    def health(self) -> dict:
        return {
            "status": self.last_status if self.configured else "not_configured",
            "model": self.model or None,
            "required_for_answers": True,
            "last_checked_at": self.last_checked_at,
        }

    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    async def complete(
        self, messages, schema, phase: str, ledger: Ledger, deadline: float, *, before_attempt=None
    ) -> dict:
        if not self.configured:
            raise ProviderError("llm_not_configured")
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": self.config.get("stream", False),
            "store": False,
            self.config["output_token_parameter"]: self.config["max_output_tokens"],
            "response_format": {"type": self.config["response_format"]},
        }
        if payload["stream"]:
            payload["stream_options"] = {"include_usage": True}
        if self.config.get("reasoning_effort"):
            payload["reasoning_effort"] = self.config["reasoning_effort"]
        if self.config["response_format"] == "json_schema":
            payload["response_format"]["json_schema"] = {
                "name": schema.__name__.lower(),
                "strict": True,
                "schema": provider_schema(schema, self.config),
            }
        else:
            # Compatible servers without strict structured outputs still receive a schema;
            # local validation remains mandatory in either mode.
            payload["messages"] = [
                *messages,
                {
                    "role": "system",
                    "content": "JSON schema: " + canonical(schema.model_json_schema()),
                },
            ]
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        if len(wire) > self.config["max_input_bytes"]:
            raise ProviderError("llm_input_budget_exceeded", 413)
        if self.observe_input:
            self.observe_input(messages)
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self.transport,
                verify=self.tls_context,
                follow_redirects=False,
                trust_env=False,
                limits=httpx.Limits(max_connections=self.config["max_concurrency"]),
            )
        headers = {"Content-Type": "application/json"}
        if self.settings.llm_api_key:
            headers["Authorization"] = "Bearer " + self.settings.llm_api_key
        for retry in range(self.config["retries"] + 1):
            if before_attempt is not None:
                await before_attempt()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ProviderError("answer_deadline_exceeded", 504)
            if len(ledger.attempts) >= self.config["max_calls"]:
                raise ProviderError("llm_call_budget_exceeded", 503)
            attempt = {"phase": phase, "retry": retry, "status": "started", "usage": None}
            reservation = (
                self.budget.reserve(self.model, len(wire), self.config) if self.budget else None
            )
            ledger.attempts.append(attempt)
            started = monotonic()
            delay = self.config["retry_delay_seconds"]
            retryable = False
            with self.tracer.start_as_current_span(
                "llm." + phase, record_exception=False, set_status_on_exception=False
            ) as span:
                span.set_attributes(
                    {
                        "llm.model": self.model,
                        "llm.retry": retry,
                        "llm.prompt_version": self.prompt_version,
                        "llm.prompt_sha256": self.prompt_sha256,
                        "llm.max_output_tokens": self.config["max_output_tokens"],
                        "llm.input_bytes": len(wire),
                        "llm.response_format": self.config["response_format"],
                        "llm.reasoning_effort": self.config.get(
                            "reasoning_effort", "provider_default"
                        ),
                    }
                )
                try:
                    timeout = min(self.config["timeout_seconds"], remaining)
                    async with (
                        asyncio.timeout(timeout),
                        self._client.stream(
                            "POST",
                            self.settings.llm_base_url.rstrip("/") + "/chat/completions",
                            content=wire,
                            headers=headers,
                            timeout=timeout,
                        ) as response,
                    ):
                        span.set_attribute("llm.http_status_code", response.status_code)
                        if response.status_code != 200:
                            retryable = response.status_code == 429 or response.status_code >= 500
                            delay = retry_delay(response.headers.get("Retry-After"), delay)
                            code, status = (
                                ("llm_rate_limited", 429)
                                if response.status_code == 429
                                else ("llm_unavailable", 503)
                            )
                            raise ProviderError(code, status)
                        try:
                            result = await read_completion(
                                response, self.config["max_response_bytes"], attempt, started
                            )
                        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                            raise ProviderError("llm_protocol_error", 502) from None
                    try:
                        choice = result["choices"][0]
                        message = choice["message"]
                    except (ValueError, KeyError, TypeError, IndexError):
                        raise ProviderError("llm_protocol_error", 502) from None
                    raw_usage = result.get("usage")
                    if isinstance(raw_usage, dict) and all(
                        type(raw_usage.get(key)) is int and raw_usage[key] >= 0
                        for key in ("prompt_tokens", "completion_tokens")
                    ):
                        attempt["usage"] = {
                            "input_tokens": raw_usage["prompt_tokens"],
                            "output_tokens": raw_usage["completion_tokens"],
                        }
                        span.set_attributes({"llm." + k: v for k, v in attempt["usage"].items()})
                    self.last_status = "ok"
                    if (
                        choice.get("finish_reason") != "stop"
                        or not isinstance(message, dict)
                        or message.get("refusal")
                        or message.get("tool_calls")
                        or message.get("function_call")
                    ):
                        raise InvalidOutput("Model output rejected")
                    try:
                        parsed = json.loads(message["content"])
                        if not isinstance(parsed, dict):
                            raise ValueError
                    except (ValueError, KeyError, TypeError):
                        raise InvalidOutput("Model output rejected") from None
                    attempt["status"] = "ok"
                    return parsed
                except (TimeoutError, httpx.TimeoutException):
                    error = ProviderError("llm_timeout", 504)
                    retryable = True
                except httpx.HTTPError:
                    error = ProviderError("llm_transport_error", 503)
                    retryable = True
                except ProviderError as exc:
                    error = exc
                except InvalidOutput:
                    attempt["status"] = "output_rejected"
                    span.set_status(trace.Status(trace.StatusCode.ERROR, "model output rejected"))
                    raise
                except asyncio.CancelledError:
                    attempt["status"] = "cancelled"
                    raise
                finally:
                    attempt["duration_ms"] = round((monotonic() - started) * 1000, 3)
                    self.last_checked_at = datetime.now(UTC).isoformat()
                    span.set_attribute("llm.status", attempt["status"])
                    span.set_attribute("llm.duration_ms", attempt["duration_ms"])
                    if "ttft_ms" in attempt:
                        span.set_attribute("llm.ttft_ms", attempt["ttft_ms"])
                    bill = Ledger(self.model, [attempt]).summary(self.config)
                    if self.budget:
                        self.budget.settle(reservation, bill["cost"])
                    if bill["cost"] is not None:
                        span.set_attribute("llm.cost_usd", bill["cost"])
                    else:
                        span.set_attribute(
                            "llm.cost_unavailable_reason", bill["cost_unavailable_reason"]
                        )
                attempt["status"] = error.code
                span.set_attribute("llm.status", error.code)
                span.set_status(trace.Status(trace.StatusCode.ERROR, error.code))
                self.last_status = "unavailable"
            if not retryable or retry == self.config["retries"] or delay >= deadline - monotonic():
                raise error from None
            await asyncio.sleep(delay)
        raise ProviderError("llm_unavailable")
