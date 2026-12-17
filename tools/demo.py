"""Exercise the real domain API. Creates exactly one new ticket per invocation."""

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from local_env import load_env


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-existing", action="store_true")
    args = parser.parse_args()
    env = load_env()
    tokens = json.loads(env["NIMBUS_AUTH_TOKENS"])
    base = f"http://127.0.0.1:{env.get('NIMBUS_PORT', '8001')}"

    def call(method, path, body=None, user="alice", key=None, expected=200):
        headers = {"Authorization": f"Bearer {tokens[user]}", "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(
            base + path,
            method=method,
            headers=headers,
            data=json.dumps(body).encode() if body is not None else None,
        )
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            payload = json.load(response)
            assert response.status == expected, (method, path, response.status, payload)
            return payload

    artifact = Path("artifacts/demo.json")
    if args.verify_existing:
        saved = json.loads(artifact.read_text())
        proposal = saved["proposal"]
        confirmation = {k: proposal[k] for k in ("version", "content_sha256")}
        ticket = call("GET", f"/v1/tickets/{saved['ticket']['ticket_id']}")
        replay = call(
            "POST",
            f"/v1/ticket-proposals/{proposal['proposal_id']}/confirm",
            confirmation,
            key=saved["idempotency_key"],
        )
        assert replay == ticket == saved["ticket"]
        print("Existing ticket and idempotent result survived seed/restart.")
        return

    account = call("GET", "/v1/account")
    status = call("GET", "/v1/services/upload/status")
    denied = call("GET", "/v1/tickets/T200", expected=404)
    operator = call("GET", "/v1/tickets/T101", user="olga", expected=404)
    proposal = call(
        "POST",
        "/v1/ticket-proposals",
        {
            "service_id": "upload",
            "subject": "Проверка демонстрации",
            "description": "Медленная загрузка report.csv",
            "priority": "P2",
        },
        expected=201,
    )
    path = f"/v1/ticket-proposals/{proposal['proposal_id']}/confirm"
    confirmation = {k: proposal[k] for k in ("version", "content_sha256")}
    key = f"demo-{uuid4()}"
    created = call("POST", path, confirmation, key=key)
    replayed = call("POST", path, confirmation, key=key)
    other_key = call("POST", path, confirmation, key=f"{key}-retry")
    assert created == replayed == other_key
    result = {
        "account": account,
        "status": status,
        "denied": denied,
        "operator_denied": operator,
        "proposal": proposal,
        "ticket": created,
        "same_result_on_both_retries": True,
        "idempotency_key": key,
    }
    artifact.parent.mkdir(exist_ok=True)
    artifact.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"Demo passed: ticket {created['ticket_id']}; both retries returned the same ticket.")
    print(f"Saved {artifact}; tokens are not included.")


if __name__ == "__main__":
    main()
