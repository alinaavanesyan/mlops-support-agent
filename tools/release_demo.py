"""Offline agent restart and document replacement in a disposable schema."""

import json
import logging
import os
from pathlib import Path

import httpx

from nimbusdesk.bench.lab import DOCS, STATE, USERS, Lab
from nimbusdesk.domain.seed import seed
from nimbusdesk.identity import Principal
from nimbusdesk.rag.index import publish
from nimbusdesk.rag.search import SearchRequest, search
from nimbusdesk.settings import Settings


def account_script():
    # Simulate the planner and verifier only. HTTP observations come from NimbusDesk.
    replies = iter(
        [
            {"action": {"name": "get_account", "arguments": {}}},
            {
                "action": {
                    "name": "finish",
                    "arguments": {
                        "decision": "answer",
                        "claims": [
                            {
                                "text": "Тариф организации — Team.",
                                "documents": [],
                                "tools": [
                                    {"observation_id": "tool-1", "field": "plan", "value": "Team"}
                                ],
                            }
                        ],
                    },
                }
            },
            {
                "supported": True,
                "answers_question": True,
                "instruction_injection": False,
                "reason": "ok",
            },
        ]
    )

    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(next(replies))}}
                ]
            },
        )

    return httpx.MockTransport(respond)


def reseed(lab):
    headers = lab.headers("alice")
    with httpx.Client(base_url=lab.settings.domain_url, headers=headers, trust_env=False) as api:
        proposal = (
            api.post(
                "/v1/ticket-proposals",
                json={
                    "service_id": "upload",
                    "priority": "P2",
                    "subject": "Проверка сохранности",
                    "description": "Повторная загрузка данных",
                },
            )
            .raise_for_status()
            .json()
        )

        def confirm():
            return (
                api.post(
                    f"/v1/ticket-proposals/{proposal['proposal_id']}/confirm",
                    json={k: proposal[k] for k in ("version", "content_sha256")},
                    headers={"Idempotency-Key": "reseed-demo"},
                )
                .raise_for_status()
                .json()
            )

        before = confirm()
        seed(lab.engine, STATE)
        after = confirm()
        tickets = lab.snapshot()["tickets"]
        if before != after or len(tickets) != 1 or before["ticket_id"] != tickets[0]["id"]:
            raise RuntimeError("Seed changed the confirmed ticket")
        return {"before": before["ticket_id"], "after": after["ticket_id"], "tickets": len(tickets)}


def demonstrate(lab):
    turns = []
    args = {}
    for i, version in enumerate(["baseline", "candidate", "baseline"]):
        if i:
            lab.restart(version)
        lab.state.agent.client.transport = account_script()
        row = lab.message("alice", "Какой сейчас тариф нашей организации?", **args)
        if row["status"] != "answered" or row["history_turns"] != i:
            raise RuntimeError(f"History check failed: {row.get('reason')}")
        if row["config_version"] != version + "-v3":
            raise RuntimeError("Unexpected configuration")
        args.setdefault("conversation_id", row["conversation_id"])
        if args["conversation_id"] != row["conversation_id"]:
            raise RuntimeError("Conversation changed")
        spans = lab.spans(row["trace_id"])
        names = {s["name"] for s in spans}
        if (
            not {"GET /v1/account", "POST /v1/agent/messages", "history.finish", "answer.stream"}
            <= names
        ):
            raise RuntimeError(f"Incomplete trace: {names}")
        turns.append(
            {
                k: row[k]
                for k in (
                    "request_id",
                    "conversation_id",
                    "config_version",
                    "config_sha256",
                    "history_turns",
                    "trace_id",
                )
            }
            | {"spans": spans}
        )
    snapshot = lab.snapshot()["turns"]
    if [(t["id"], t["version"], t["state"]) for t in snapshot] != [
        (r["request_id"], r["config_version"], "completed") for r in turns
    ]:
        raise RuntimeError("Database does not match responses")

    cfg = lab.state.config["retrieval"]
    source = next(d for d in DOCS if d.document_id == "sso" and d.status == "current")
    updated = source.model_copy(
        update={"version": source.version + 1, "text": source.text + " Проверка новой редакции."}
    )
    docs = [d.model_copy(update={"status": "obsolete"}) if d == source else d for d in DOCS]

    def lookup():
        result = search(
            lab.engine,
            lab.embedder,
            cfg,
            Principal(**USERS["alice"]),
            SearchRequest(query="На каком тарифе доступен SAML SSO?"),
        )
        return {
            "index": result["index_id"],
            "versions": [
                m["version"] for m in result["matches"] if m["document_id"] == source.document_id
            ],
        }

    before = lookup()
    publish(lab.engine, docs + [updated], lab.embedder, cfg)
    after = lookup()
    if (
        before["versions"] != [source.version]
        or after["versions"] != [updated.version]
        or before["index"] == after["index"]
    ):
        raise RuntimeError("Document replacement failed")
    return {
        "provider": "scripted",
        "reseed": reseed(lab),
        "turns": turns,
        "database": snapshot,
        "sso": {"before": before, "after": after},
    }


if __name__ == "__main__":
    logging.disable(logging.INFO)
    lab = Lab(Settings(database_url=os.environ["DATABASE_URL"], llm_api_key="offline"), None)
    try:
        lab.start()
        report = demonstrate(lab)
        path = Path("artifacts/rollback.json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(path, report["database"], report["sso"])
    finally:
        lab.close()
