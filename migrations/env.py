import os

from alembic import context

from nimbusdesk.db import build_engine
from nimbusdesk.domain.models import Base


def run():
    engine = build_engine(os.environ["DATABASE_URL"])
    with engine.connect() as connection:
        # Schema exists before the namespaced Alembic version table is created.
        connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS nimbusdesk")
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            include_schemas=True,
            version_table_schema="nimbusdesk",
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run()
