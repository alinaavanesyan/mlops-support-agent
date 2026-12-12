import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from nimbusdesk.domain.api import create_app
from nimbusdesk.domain.models import Base
from nimbusdesk.domain.seed import seed
from nimbusdesk.settings import Settings

TOKENS = {user: f"test-only-{user}-" + "x" * 40 for user in ("alice", "anton", "olga", "boris")}
ROOT = Path(__file__).resolve().parents[1]


def headers(user="alice"):
    return {"Authorization": f"Bearer {TOKENS[user]}"}


@pytest.fixture(params=["sqlite", "postgres"])
def domain(request, tmp_path):
    postgres_url = os.environ.get("TEST_DATABASE_URL")
    if request.param == "postgres" and not postgres_url:
        pytest.skip("Use make test or set TEST_DATABASE_URL for PostgreSQL integration checks")
    url = postgres_url if request.param == "postgres" else f"sqlite:///{tmp_path}/domain.db"
    settings = Settings(database_url=url, tokens=TOKENS, config_path=ROOT / "configs/baseline.toml")
    app = create_app(settings)
    engine = app.state.engine
    schema = None
    if request.param == "postgres":
        schema = "test_" + uuid4().hex
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = engine.execution_options(schema_translate_map={"nimbusdesk": schema})
        app.state.engine = engine
    Base.metadata.create_all(engine)
    seed(engine, ROOT / "data/service_state.json")
    try:
        with TestClient(app) as client:
            yield client, engine, settings, schema
    finally:
        if schema:
            with engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
