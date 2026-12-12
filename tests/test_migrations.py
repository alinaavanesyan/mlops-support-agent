import os
import subprocess
import sys
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from nimbusdesk.agent.models import Base as AgentBase
from nimbusdesk.domain.models import Base
from nimbusdesk.rag.models import Base as RagBase


@pytest.mark.postgres
@pytest.mark.parametrize("rag", [False, True])
def test_migration_roundtrip_and_model_consistency(rag):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Use make test to check real PostgreSQL migrations")
    # Create/drop only a fresh uniquely named database, never the supplied one.
    name = "migration_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    target = make_url(url).set(database=name)
    env = os.environ | {"DATABASE_URL": target.render_as_string(hide_password=False)}
    engine = create_engine(target)
    options = ["-c", "alembic-rag.ini"] if rag else []
    try:
        if rag:
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION vector"))
        for args in (("upgrade", "head"), ("upgrade", "head")):
            subprocess.run(
                [sys.executable, "-m", "alembic", *options, *args],
                env=env,
                check=True,
                capture_output=True,
            )
        with engine.connect() as conn:
            context = MigrationContext.configure(
                conn,
                opts={
                    "include_schemas": True,
                    "version_table_schema": "retrieval" if rag else "nimbusdesk",
                },
            )
            metadata = [RagBase.metadata, AgentBase.metadata] if rag else Base.metadata
            assert compare_metadata(context, metadata) == []
        subprocess.run(
            [sys.executable, "-m", "alembic", *options, "downgrade", "base"],
            env=env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [sys.executable, "-m", "alembic", *options, "upgrade", "head"],
            env=env,
            check=True,
            capture_output=True,
        )
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
