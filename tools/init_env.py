"""Generate local-only credentials once. Never print their values."""

import json
import os
import secrets
from pathlib import Path

path = Path(".env")
if path.exists():
    print(".env already exists; left unchanged.")
else:
    state = json.loads(Path("data/service_state.json").read_text())
    tokens = {u["user_id"]: secrets.token_urlsafe(32) for u in state["identities"]}
    lines = [
        f"{name}={secrets.token_hex(24)}"
        for name in ("POSTGRES_PASSWORD", "NIMBUS_DB_PASSWORD", "AGENT_DB_PASSWORD")
    ]
    lines += [
        "NIMBUS_AUTH_TOKENS=" + json.dumps(tokens, separators=(",", ":")),
        "APP_PORT=8000",
        "NIMBUS_PORT=8001",
        "JAEGER_PORT=16686",
        "CONFIG_PATH=configs/candidate.toml",
        "LLM_API_KEY=",
        "LLM_MODEL=",
        "LLM_BASE_URL=https://api.openai.com/v1",
    ]
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write("\n".join(lines) + "\n")
    print("Created .env with random local credentials (mode 0600).")
