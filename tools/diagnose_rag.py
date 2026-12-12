"""Paid, isolated dev-only replay. Record which citation checks fail, no raw drafts."""

import json
import logging
import os
from pathlib import Path

from nimbusdesk.bench.budget import Budget
from nimbusdesk.bench.lab import DOCS, Lab
from nimbusdesk.bench.run import save
from nimbusdesk.rag.corpus import chunks
from nimbusdesk.settings import Settings


def main():
    logging.disable(logging.INFO)
    out = Path(os.environ.get("DIAGNOSTICS_DIR", "artifacts/experiment"))
    out.mkdir(parents=True, exist_ok=True)
    ledger = Path(os.environ.get("BENCH_LEDGER", out / "budget.json"))
    budget = Budget(ledger, float(os.environ.get("BUDGET", "3")))
    settings = Settings(
        config_path=Path(os.environ.get("CONFIG_PATH", "configs/baseline.toml")),
        database_url=os.environ["DATABASE_URL"],
        llm_api_key=os.environ["LLM_API_KEY"],
        llm_ca_bundle=os.environ.get("LLM_CA_BUNDLE", ""),
    )
    lab = Lab(settings, budget)
    results = []
    try:
        lab.start()
        cfg = lab.state.config["retrieval"]
        corpus = {
            c["chunk_id"]: c
            for d in DOCS
            for c in chunks(d, cfg["chunk_chars"], cfg["chunk_overlap"])
        }
        client = lab.state.agent.client
        complete = client.complete
        refs = []

        async def inspect(*args, **kwargs):
            result = await complete(*args, **kwargs)
            action = result.get("action", {})
            if action.get("name") == "finish":
                for claim in action["arguments"].get("claims", []):
                    refs.extend(claim.get("documents", []))
            return result

        client.complete = inspect
        for line in Path("data/cases_dev.jsonl").read_text().splitlines()[:3]:
            lab.reset()
            refs.clear()
            case = json.loads(line)
            step = case["steps"][0]
            row = lab.message(step["user_id"], step["text"])
            known = {c["chunk_id"]: c for c in row.get("context_sources", [])}
            checks = []
            for ref in refs:
                chunk = ref["chunk_id"]
                checks.append(
                    {
                        "id_length": len(chunk),
                        "supplied_id": chunk in known,
                        "same_document_version": any(
                            (c["document_id"], c["version"]) == (ref["document_id"], ref["version"])
                            for c in known.values()
                        ),
                        "quote_in_supplied": any(ref["quote"] in corpus[c]["text"] for c in known),
                    }
                )
            results.append(
                {
                    "case": case["case_id"],
                    "config_version": row.get("config_version"),
                    "prompt_sha256": row.get("prompt_sha256"),
                    "answer": row.get("answer"),
                    "citations": row.get("citations"),
                    "reason": row["reason"],
                    "usage": row.get("usage"),
                    "checks": checks,
                    "trace": lab.spans(row["trace_id"]),
                }
            )
            print(
                case["case_id"],
                row["reason"],
                checks,
                [
                    s["tags"].get("agent.validation_error")
                    for s in results[-1]["trace"]
                    if s["name"] == "agent.request"
                ],
            )
            save(out / "diagnostics.json", results)
    finally:
        lab.close()


if __name__ == "__main__":
    main()
