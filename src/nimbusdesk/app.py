import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text

from nimbusdesk.agent import prompts as agent_prompts
from nimbusdesk.agent.api import router as agent_router
from nimbusdesk.agent.models import Conversation, Fact, FactVector, Turn
from nimbusdesk.agent.service import AgentService, generation_config
from nimbusdesk.answers.api import router as answers_router
from nimbusdesk.answers.client import ChatClient
from nimbusdesk.answers.service import AnswerService
from nimbusdesk.db import build_engine
from nimbusdesk.rag.api import router
from nimbusdesk.rag.corpus import digest
from nimbusdesk.rag.embeddings import LocalEmbedder
from nimbusdesk.rag.index import pipeline
from nimbusdesk.rag.models import Generation, Head
from nimbusdesk.settings import Settings
from nimbusdesk.telemetry import install_telemetry


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    config = settings.configuration()
    engine = build_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app):
        yield
        await app.state.answers.client.close()
        await app.state.agent.client.close()
        provider.shutdown()
        engine.dispose()

    app = FastAPI(title="NimbusDesk support agent", version="0.6.0", lifespan=lifespan)
    provider = install_telemetry(app, "nimbusdesk-agent", config, settings.otlp_endpoint)
    app.state.settings = settings
    app.state.config = config
    app.state.engine = engine
    app.state.embedder = LocalEmbedder(config["retrieval"])
    app.state.tracer = provider.get_tracer("nimbusdesk.rag")
    app.state.answers = AnswerService(
        ChatClient(settings, config["generation"], app.state.tracer),
        config["generation"],
        app.state.tracer,
    )
    app.state.domain_transport = None
    app.state.agent = AgentService(
        ChatClient(
            settings,
            generation_config(config),
            app.state.tracer,
            prompt_version=config["agent"]["prompt_version"],
            prompt_sha256=agent_prompts.fingerprint(config["agent"]["prompt_version"]),
        ),
        config["agent"],
        app.state.tracer,
    )
    app.include_router(router)
    app.include_router(answers_router)
    app.include_router(agent_router)

    web = Path(__file__).with_name("web")
    app.mount("/web", StaticFiles(directory=web), name="web")

    @app.get("/", include_in_schema=False)
    def chat():
        return FileResponse(
            web / "index.html",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                    "base-uri 'none'; form-action 'self'; connect-src 'self'"
                ),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        errors = [{k: e[k] for k in ("loc", "msg", "type")} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.get("/health/live")
    def live():
        return {"status": "ok", "stage": "agent", "config_version": config["version"]}

    @app.get("/health/ready")
    async def ready():
        def database_check():
            try:
                with app.state.engine.connect() as connection:
                    for table in (Conversation, Turn, Fact, FactVector):
                        connection.execute(select(table).limit(0))
                    version = connection.scalar(
                        text("SELECT extversion FROM pg_extension WHERE extname='vector'")
                    )
                    signature = connection.scalar(
                        select(Generation.pipeline_sha256)
                        .join(Head, Head.index_id == Generation.index_id)
                        .where(Head.id == 1)
                    )
                return {
                    "database": "ok",
                    "vector": "ok" if version else "missing",
                    "index": "ok"
                    if signature == digest(pipeline(config["retrieval"]))
                    else "missing",
                    "embeddings": "ok" if app.state.embedder.available() else "unavailable",
                }
            except Exception:
                return {"database": "unavailable", "vector": "unavailable", "index": "unavailable"}

        async def probe(url):
            try:
                async with httpx.AsyncClient(timeout=config["http"]["timeout_seconds"]) as client:
                    response = await client.get(url)
                    return "ok" if response.is_success else "unavailable"
            except httpx.HTTPError:
                return "unavailable"

        database, domain, traces = await asyncio.gather(
            asyncio.to_thread(database_check),
            probe(f"{settings.domain_url}/health/ready"),
            probe(settings.traces_url),
        )
        dependencies = {**database, "nimbusdesk": domain, "traces": traces}
        healthy = all(status == "ok" for status in dependencies.values())
        return JSONResponse(
            status_code=200 if healthy else 503,
            content={
                "status": "ok" if healthy else "degraded",
                "stage": "agent",
                "config_version": config["version"],
                "dependencies": dependencies,
                # Readiness does not spend tokens; RAG stays available without an LLM key.
                "llm": app.state.answers.client.health(),
                "agent_llm": app.state.agent.client.health(),
            },
        )

    return app
