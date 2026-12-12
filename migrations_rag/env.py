import os

from alembic import context

from nimbusdesk.agent.models import Base as AgentBase
from nimbusdesk.db import build_engine
from nimbusdesk.rag.models import Base

engine = build_engine(os.environ["DATABASE_URL"])
with engine.connect() as connection:
    connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS retrieval")
    connection.commit()
    context.configure(
        connection=connection,
        target_metadata=[Base.metadata, AgentBase.metadata],
        include_schemas=True,
        version_table_schema="retrieval",
    )
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
