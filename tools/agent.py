"""CLI for the agent and explicit confirmation of a reviewed proposal snapshot."""

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from local_env import load_env


def request(path, *, user="alice", method="GET", body=None, key=None, stream=False):
    env = load_env()
    token = json.loads(env.get("NIMBUS_AUTH_TOKENS", "{}")).get(user)
    if not token:
        raise ValueError("No NimbusDesk token configured for this user")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    if stream:
        headers["Accept"] = "text/event-stream"
    req = urllib.request.Request(
        f"http://127.0.0.1:{env.get('APP_PORT', '8000')}/v1/agent" + path,
        data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            if stream:
                event = None
                for line in response:
                    if line.startswith(b"event: "):
                        event = line[7:].decode().strip()
                    if line.startswith(b"data: "):
                        value = json.loads(line[6:])
                        if event == "answer_delta":
                            print(value["text"], file=sys.stderr, end="", flush=True)
                        elif event == "done":
                            print(file=sys.stderr)
                            return value
                        elif event == "error":
                            raise ValueError(value["reason"])
                raise ValueError("Stream interrupted before completion")
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise ValueError(
            f"HTTP {error.code}: {json.load(error).get('detail', 'request_failed')}"
        ) from None


def snapshot(path):
    result = json.loads(path.read_text())
    proposal = result.get("proposal") or result
    encoded = json.dumps(
        proposal["content"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    if hashlib.sha256(encoded).hexdigest() != proposal["content_sha256"]:
        raise ValueError("Proposal snapshot content was changed; fetch and review a new snapshot")
    # Validate routing information read from a local response file, never accept a URL.
    proposal["proposal_id"] = str(UUID(proposal["proposal_id"]))
    return proposal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", default="alice")
    parser.add_argument("--output", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    message = commands.add_parser("message")
    message.add_argument("query")
    message.add_argument("--conversation", type=UUID)
    message.add_argument("--key")
    message.add_argument("--stream", action="store_true")
    commands.add_parser("conversations")
    commands.add_parser("history").add_argument("conversation", type=UUID)
    commands.add_parser("memories")
    commands.add_parser("recall").add_argument("query")
    commands.add_parser("rebuild-memory")
    for name in ("remember", "update-memory", "forget"):
        operation = commands.add_parser(name)
        operation.add_argument("key")
        if name != "forget":
            operation.add_argument("value")
        if name != "remember":
            operation.add_argument("--version", required=True, type=int)
    message.add_argument("--proposal", type=Path, help="Continue/edit this owned proposal")
    confirm = commands.add_parser("confirm")
    confirm.add_argument("proposal", type=Path, help="The exact proposal snapshot you reviewed")
    confirm.add_argument("--key", required=True, help="Reuse this key on retry")
    edit = commands.add_parser("edit")
    edit.add_argument("proposal", type=Path)
    edit.add_argument("content", type=Path, help="JSON with the four TicketContent fields")
    show = commands.add_parser("show")
    show.add_argument("proposal", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "message":
            body = {"query": args.query}
            if args.conversation:
                body["conversation_id"] = str(args.conversation)
            if args.proposal:
                body["proposal_id"] = snapshot(args.proposal)["proposal_id"]
            result = request(
                "/messages",
                user=args.user,
                method="POST",
                body=body,
                key=args.key,
                stream=args.stream,
            )
        elif args.command in {"conversations", "memories"}:
            result = request("/" + args.command, user=args.user)
        elif args.command == "history":
            result = request("/conversations/" + str(args.conversation), user=args.user)
        elif args.command == "remember":
            result = request(
                "/memories",
                user=args.user,
                method="POST",
                body={"key": args.key, "value": args.value},
            )
        elif args.command == "recall":
            result = request(
                "/memories/search", user=args.user, method="POST", body={"query": args.query}
            )
        elif args.command == "rebuild-memory":
            result = request("/memories/rebuild", user=args.user, method="POST")
        elif args.command in {"update-memory", "forget"}:
            body = {"expected_version": args.version}
            if args.command == "update-memory":
                body["value"] = args.value
            result = request(
                "/memories/" + quote(args.key, safe=""),
                user=args.user,
                method="PUT" if args.command == "update-memory" else "DELETE",
                body=body,
            )
        else:
            proposal = snapshot(args.proposal)
            path = "/proposals/" + proposal["proposal_id"]
            if args.command == "confirm":
                result = request(
                    path + "/confirm",
                    user=args.user,
                    method="POST",
                    key=args.key,
                    body={k: proposal[k] for k in ("version", "content_sha256")},
                )
            elif args.command == "edit":
                result = request(
                    path,
                    user=args.user,
                    method="PUT",
                    body={
                        "expected_version": proposal["version"],
                        "content": json.loads(args.content.read_text()),
                    },
                )
            else:
                result = request(path, user=args.user)
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from None
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
