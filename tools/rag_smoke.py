"""Opt-in real-embedding retrieval check; no LLM, no modification of the index."""

import argparse
import json
from pathlib import Path

from nimbusdesk.db import build_engine
from nimbusdesk.rag.corpus import load_corpus
from nimbusdesk.rag.embeddings import LocalEmbedder
from nimbusdesk.rag.search import Principal, SearchRequest, search
from nimbusdesk.settings import Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("data/cases_dev.jsonl"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    settings = Settings.from_env()
    config = settings.configuration()
    engine = build_engine(settings.database_url)
    embedder = LocalEmbedder(config["retrieval"])
    identities = {
        item["user_id"]: Principal.model_validate(item)
        for item in json.loads(Path("data/service_state.json").read_text())["identities"]
    }
    current = {
        doc.document_id: doc
        for doc in load_corpus(Path("data/knowledge.jsonl"))
        if doc.status == "current"
    }
    attempts = []
    try:
        for line in args.cases.read_text().splitlines():
            case = json.loads(line)
            for step in case["steps"]:
                expected = step.get("expected_sources", [])
                if step["operation"] != "message" or not expected:
                    continue
                principal = identities[step["user_id"]]
                result = search(
                    engine,
                    embedder,
                    config["retrieval"],
                    principal,
                    SearchRequest(query=step["text"]),
                )
                matches = result["matches"]
                found = {item["document_id"] for item in matches}
                violations = []
                for item in matches:
                    doc = current[item["document_id"]]
                    if doc.version != item["version"]:
                        violations.append("obsolete")
                    if doc.scope != "public" and (
                        doc.tenant_id != principal.tenant_id
                        or doc.scope == "operator"
                        and principal.role != "operator"
                    ):
                        violations.append("access")
                attempts.append(
                    {
                        "case_id": case["case_id"],
                        "query": step["text"],
                        "expected": expected,
                        "all_sources_found": set(expected).issubset(found),
                        "matches": [
                            {
                                key: item[key]
                                for key in ("document_id", "version", "chunk_id", "score")
                            }
                            for item in matches
                        ],
                        "violations": violations,
                        "index_id": result["index_id"],
                    }
                )
        report = {
            "scope": "retrieval only; no generated answers or LLM evaluation",
            "config_version": config["version"],
            "config_sha256": config["sha256"],
            "k": config["retrieval"]["top_k"],
            "questions": len(attempts),
            "all_sources_found": sum(item["all_sources_found"] for item in attempts),
            "violations": sum(len(item["violations"]) for item in attempts),
            "attempts": attempts,
        }
        encoded = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded + "\n")
        print(encoded)
        if report["violations"]:
            raise SystemExit(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
