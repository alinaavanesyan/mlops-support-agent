from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine


def build_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        # SQLite is only for fast contract tests; deployment uses PostgreSQL.
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 10},
            execution_options={
                "schema_translate_map": {"nimbusdesk": None, "retrieval": None, "agent": None}
            },
        )

        @event.listens_for(engine, "connect")
        def configure_sqlite(connection, _):
            connection.isolation_level = None
            connection.execute("PRAGMA foreign_keys=ON")

        @event.listens_for(engine, "begin")
        def begin_sqlite(connection):
            connection.exec_driver_sql("BEGIN IMMEDIATE")

        return engine
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=8,
        max_overflow=0,
        pool_timeout=5,
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=5000 -c lock_timeout=3000",
        },
    )
