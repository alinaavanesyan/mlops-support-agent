import argparse
import json
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from nimbusdesk.db import build_engine
from nimbusdesk.domain.models import Account, Identity, ServiceStatus, Ticket
from nimbusdesk.settings import Settings


def seed(engine, source: Path) -> None:
    state = json.loads(source.read_text())
    insert = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
    with Session(engine) as db, db.begin():
        for model, key in (
            (Account, "accounts"),
            (Identity, "identities"),
            (ServiceStatus, "service_statuses"),
            (Ticket, "tickets"),
        ):
            # Existing rows (including changed statuses) and new tickets survive reseeding.
            db.execute(insert(model).values(state[key]).on_conflict_do_nothing())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path("data/service_state.json"))
    args = parser.parse_args()
    engine = build_engine(Settings.from_env().database_url)
    try:
        seed(engine, args.source)
        print("NimbusDesk state seeded; existing records preserved.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
