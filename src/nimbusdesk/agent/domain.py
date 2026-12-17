import asyncio
from time import monotonic
from urllib.parse import urlsplit

import httpx
from opentelemetry import propagate
from pydantic import ValidationError

from nimbusdesk.answers.client import retry_delay
from nimbusdesk.domain.schemas import (
    AccountView,
    ProposalView,
    StatusView,
    TicketList,
    TicketSummary,
    TicketView,
)


class ToolError(Exception):
    def __init__(self, code, status=503):
        super().__init__(code)
        self.code, self.status = code, status


class DomainClient:
    """Fixed paths, per-request identity, bounded HTTP. No credentials in errors/traces."""

    def __init__(self, settings, token, principal, config, tracer, transport=None):
        url = urlsplit(settings.domain_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or any((url.username, url.password, url.query, url.fragment))
        ):
            raise ValueError("Invalid NimbusDesk base URL")
        self.principal, self.config, self.tracer = principal, config, tracer
        self.attempts = 0
        self.client = httpx.AsyncClient(
            base_url=settings.domain_url.rstrip("/"),
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    async def close(self):
        await self.client.aclose()

    async def request(self, method, path, schema, deadline, *, body=None, key=None, retry=True):
        # Callers only use validated IDs and constant route templates, never model URLs.
        headers = {}
        propagate.inject(headers)
        if key is not None:
            headers["Idempotency-Key"] = key
        for attempt in range((self.config["http_retries"] if retry else 0) + 1):
            if self.attempts >= self.config["max_http_attempts"]:
                raise ToolError("http_call_limit")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ToolError("agent_deadline_exceeded", 504)
            self.attempts += 1
            delay = self.config["http_retry_delay_seconds"]
            with self.tracer.start_as_current_span(
                "tool.http", record_exception=False, set_status_on_exception=False
            ) as span:
                span.set_attribute("tool.http_attempt", self.attempts)
                span.set_attribute("tool.http_retry", attempt)
                try:
                    timeout = min(self.config["http_timeout_seconds"], remaining)
                    async with (
                        asyncio.timeout(timeout),
                        self.client.stream(
                            method, path, json=body, headers=headers, timeout=timeout
                        ) as response,
                    ):
                        span.set_attribute("http.response.status_code", response.status_code)
                        if response.status_code >= 500 or response.status_code == 429:
                            delay = retry_delay(response.headers.get("Retry-After"), delay)
                            error = ToolError("domain_unavailable")
                        elif response.status_code not in {200, 201}:
                            codes = {
                                401: "authentication_required",
                                403: "tool_forbidden",
                                404: "resource_not_found",
                                409: "proposal_or_key_conflict",
                                422: "invalid_tool_arguments",
                            }
                            raise ToolError(
                                codes.get(response.status_code, "domain_protocol_error"),
                                response.status_code if response.status_code in codes else 502,
                            )
                        else:
                            data = bytearray()
                            async for chunk in response.aiter_bytes():
                                data.extend(chunk)
                                if len(data) > self.config["max_tool_response_bytes"]:
                                    raise ToolError("tool_response_too_large", 502)
                            try:
                                result = schema.model_validate_json(data)
                            except (ValidationError, ValueError):
                                raise ToolError("domain_protocol_error", 502) from None
                            self.validate_scope(result)
                            return result.model_dump()
                except (TimeoutError, httpx.HTTPError):
                    error = ToolError("domain_transport_error")
                span.set_attribute("tool.error", error.code)
            if not retry or attempt == self.config["http_retries"]:
                raise error
            if delay >= deadline - monotonic():
                raise ToolError("agent_deadline_exceeded", 504)
            await asyncio.sleep(delay)
        raise ToolError("domain_unavailable")

    def validate_scope(self, result):
        if isinstance(result, TicketList):
            for ticket in result.tickets:
                self.validate_scope(ticket)
        if isinstance(result, (AccountView, TicketView, TicketSummary)):
            if result.tenant_id != self.principal.tenant_id:
                raise ToolError("domain_scope_mismatch", 502)
        if isinstance(result, (TicketView, TicketSummary)) and (
            result.user_id != self.principal.user_id
        ):
            raise ToolError("domain_scope_mismatch", 502)

    async def read(self, name, args, deadline):
        if name == "get_account":
            return await self.request("GET", "/v1/account", AccountView, deadline)
        if name == "get_service_status":
            result = await self.request(
                "GET", f"/v1/services/{args['service_id']}/status", StatusView, deadline
            )
            if result["service_id"] != args["service_id"]:
                raise ToolError("domain_protocol_error", 502)
            return result
        if name == "get_ticket":
            result = await self.request(
                "GET", f"/v1/tickets/{args['ticket_id']}", TicketView, deadline
            )
            if result["ticket_id"] != args["ticket_id"]:
                raise ToolError("domain_protocol_error", 502)
            return result
        raise ToolError("unknown_tool", 422)

    async def proposal(self, proposal_id, deadline):
        return await self.request(
            "GET", f"/v1/ticket-proposals/{proposal_id}", ProposalView, deadline
        )

    async def prepare(self, content, proposal, deadline):
        if proposal:
            return await self.request(
                "PUT",
                f"/v1/ticket-proposals/{proposal['proposal_id']}",
                ProposalView,
                deadline,
                body={"expected_version": proposal["version"], "content": content},
                retry=False,
            )
        return await self.request(
            "POST", "/v1/ticket-proposals", ProposalView, deadline, body=content, retry=False
        )

    async def confirm(self, proposal_id, confirmation, key, deadline):
        # Only the authenticated confirmation route calls this method, never the planner.
        with self.tracer.start_as_current_span(
            "tool.create_ticket", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("tool.confirmation", "explicit_api")
            result = await self.request(
                "POST",
                f"/v1/ticket-proposals/{proposal_id}/confirm",
                TicketView,
                deadline,
                body=confirmation,
                key=key,
            )
            if result["user_id"] != self.principal.user_id:
                raise ToolError("domain_scope_mismatch", 502)
            span.set_attribute("tool.ticket_id", result["ticket_id"])
            return result
