"""CLI for the authenticated grounded-answer HTTP endpoint."""

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path

from local_env import load_env


def ask(query: str, user: str = "alice") -> dict:
    env = load_env()
    tokens = json.loads(env.get("NIMBUS_AUTH_TOKENS", "{}"))
    if user not in tokens:
        raise ValueError("No local NimbusDesk token configured for this user")
    request = urllib.request.Request(
        f"http://127.0.0.1:{env.get('APP_PORT', '8000')}/v1/answers",
        data=json.dumps({"query": query}, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + tokens[user]},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # The service returns sanitized errors, never dump request headers.
        detail = json.load(error).get("detail", "request_failed")
        raise ValueError(f"HTTP {error.code}: {detail}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--user", default="alice")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = ask(args.query, args.user)
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result["answer"])
    print(f"\nStatus: {result['status']}; request_id: {result['request_id']}")


if __name__ == "__main__":
    main()
