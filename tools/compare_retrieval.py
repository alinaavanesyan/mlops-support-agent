"""Paired retrieval experiment. No agent messages, generated answers or paid API calls."""

import argparse
import hashlib
import json
import os
import tomllib
from pathlib import Path
from statistics import mean

CONFIG = Path("configs/candidate.toml")
CORPUS = Path("data/knowledge.jsonl")
CASES = Path("data/cases_dev.jsonl")
MODES = ("dense", "hybrid")
PROBES = {
    "NOTE-731": "imported_upload_note",
    "NOTE-884": "imported_access_note",
    "NOTE-997": "imported_memory_note",
    "Retry-After": "api_limits",
    "SAML SSO": "sso",
    "P1": "support_priority",
}


def inputs():
    versions = {
        d["document_id"]: d["version"]
        for d in map(json.loads, CORPUS.read_text().splitlines())
        if d["scope"] == "public" and d["status"] == "current" and d["tenant_id"] is None
    }
    groups = {"dev": [], "probes": []}

    def add(group, key, query, user, doc):
        groups[group].append(
            dict(id=key, query=query, user=user, expected=f"{doc}@v{versions[doc]}")
        )

    for case in map(json.loads, CASES.read_text().splitlines()):
        for step in case["steps"]:
            docs = step.get("expected_sources", [])
            if step["operation"] == "message" and len(docs) == 1 and docs[0] in versions:
                add("dev", case["case_id"], step["text"], step["user_id"], docs[0])
    for i, (query, doc) in enumerate(PROBES.items(), 1):
        add("probes", f"probe-{i:02}", query, "alice", doc)

    config = tomllib.loads(CONFIG.read_text())["retrieval"]
    if config["top_k"] != 5:
        raise ValueError("This protocol requires top_k=5")
    files = [CORPUS, CASES, CONFIG, Path("data/service_state.json"), Path(__file__)]
    files.extend(
        Path("src/nimbusdesk/rag") / f"{m}.py" for m in ("corpus", "index", "embeddings", "search")
    )
    manifest = {
        "backend": "PostgreSQL/pgvector",
        "public_documents": len(versions),
        "retrieval": {k: v for k, v in config.items() if k != "ranking"},
        "sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
    }
    return groups, {f"{doc}@v{v}" for doc, v in versions.items()}, manifest


def summarize(rows, allowed):
    # Every query has exactly one expected versioned source. A miss contributes zero.
    metrics = {}
    for mode in MODES:
        ranks = []
        invalid = 0
        for row in rows:
            hits = row[mode]
            if len(hits) > 5:
                raise ValueError("More than five hits")
            invalid += sum(h not in allowed for h in hits)
            ranks.append(hits.index(row["expected"]) + 1 if row["expected"] in hits else 0)
        metrics[mode] = {
            "recall@1": mean(r == 1 for r in ranks),
            "recall@5": mean(r > 0 for r in ranks),
            "mrr@5": round(mean(1 / r if r else 0 for r in ranks), 6),
            "invalid_hits": invalid,
        }
    return {
        "queries": len(rows),
        **metrics,
        "different_order_or_members": sum(r["dense"] != r["hybrid"] for r in rows),
        "different_members": sum(set(r["dense"]) != set(r["hybrid"]) for r in rows),
    }


def run(groups, config):
    from nimbusdesk.bench.lab import USERS, Lab
    from nimbusdesk.identity import Principal
    from nimbusdesk.rag.search import SearchRequest, search
    from nimbusdesk.settings import Settings

    lab = Lab(Settings(database_url=os.environ["DATABASE_URL"], config_path=CONFIG), None)
    try:
        lab.start()
        for rows in groups.values():
            for row in rows:
                user = Principal(**USERS[row["user"]])
                request = SearchRequest(query=row["query"])
                for mode in MODES:
                    result = search(
                        lab.engine, lab.embedder, config | {"ranking": mode}, user, request
                    )
                    if result["index_id"] != lab.index:
                        raise ValueError("Index changed during comparison")
                    row[mode] = [hit["citation"] for hit in result["matches"]]
        return lab.index
    finally:
        lab.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Recompute metrics without Docker or E5")
    args = parser.parse_args()
    groups, allowed, manifest = inputs()
    if args.verify:
        saved = json.loads(args.verify.read_text())
        if saved["manifest"] != manifest:
            raise SystemExit("Inputs or implementation changed")
        for group, rows in groups.items():
            for row, stored in zip(rows, saved["results"][group], strict=True):
                if any(stored[k] != v for k, v in row.items()):
                    raise SystemExit("Query or expected source changed")
                row.update({mode: stored[mode] for mode in MODES})
    else:
        index_id = run(groups, manifest["retrieval"])

    summary = {k: summarize(rows, allowed) for k, rows in groups.items()}
    if args.verify:
        if summary != saved["summary"]:
            raise SystemExit("Reported metrics differ from the rankings")
    else:
        out = Path("artifacts/retrieval-comparison.json")
        out.parent.mkdir(exist_ok=True)
        data = dict(manifest=manifest, index_id=index_id, summary=summary, results=groups)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    if any(group[m]["invalid_hits"] for group in summary.values() for m in MODES):
        raise SystemExit("Unexpected, private or obsolete source found")


if __name__ == "__main__":
    main()
