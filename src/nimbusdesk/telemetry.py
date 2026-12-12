import json
import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from opentelemetry import context, propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from starlette.datastructures import MutableHeaders

logger = logging.getLogger("nimbusdesk.requests")


def install_telemetry(app: FastAPI, service_name: str, config: dict, endpoint: str | None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logger.setLevel(logging.INFO)
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if endpoint:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    tracer = provider.get_tracer("nimbusdesk")

    app.state.trace_provider = provider
    app.add_middleware(RequestTrace, tracer=tracer, config=config)
    return provider


class RequestTrace:
    """Keep the request span open through the last ASGI body frame."""

    def __init__(self, app, tracer, config):
        self.app, self.tracer, self.config = app, tracer, config

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        rid = request.state.request_id = str(uuid4())
        request.state.started = started = perf_counter()
        token = context.attach(propagate.extract(dict(request.headers)))
        try:
            with self.tracer.start_as_current_span(
                "http.request",
                kind=trace.SpanKind.SERVER,
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                request.state.trace_id = f"{span.get_span_context().trace_id:032x}"
                status = 500

                async def forward(message):
                    nonlocal status
                    if message["type"] == "http.response.start":
                        status = message["status"]
                        h = MutableHeaders(scope=message)
                        h["X-Request-ID"] = rid
                        h["X-Trace-ID"] = request.state.trace_id
                        h["X-Config-Version"] = self.config["version"]
                    await send(message)

                try:
                    await self.app(scope, receive, forward)
                finally:
                    route = getattr(scope.get("route"), "path", "unmatched")
                    duration = round((perf_counter() - started) * 1000, 3)
                    span.update_name(f"{request.method} {route}")
                    span.set_attributes(
                        {
                            "request.id": rid,
                            "config.version": self.config["version"],
                            "config.sha256": self.config["sha256"],
                            "http.request.method": request.method,
                            "http.route": route,
                            "http.response.status_code": status,
                            "http.duration_ms": duration,
                        }
                    )
                    logger.info(
                        json.dumps(
                            dict(
                                request_id=rid,
                                route=route,
                                method=request.method,
                                status=status,
                                duration_ms=duration,
                                config_version=self.config["version"],
                            )
                        )
                    )
        finally:
            context.detach(token)
