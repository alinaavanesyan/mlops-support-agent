"""Read our generated .env without evaluating shell expressions."""

import os
from pathlib import Path


def load_env() -> dict[str, str]:
    values = {}
    path = Path(".env")
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key] = value.strip().strip("'\"")
    return values | dict(os.environ)
