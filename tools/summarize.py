"""Offline release checks. No model calls, no replacement of missing review scores."""

import argparse
import hashlib
import json
import math
import subprocess
import tarfile
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
from statistics import median


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stats(values):
    values = sorted(x for x in values if x is not None)

    def p(fraction):
        return round(values[math.ceil(fraction * len(values)) - 1], 3) if values else None

    return {"n": len(values), "p50": round(median(values), 3) if values else None, "p95": p(0.95)}


def measure(rows):
    calls = [a for q in rows for a in q.get("usage", {}).get("attempts", [])]
    tools = [a for q in rows for a in q.get("tool_results", [])]
    return {
        "requests": len(rows),
        "error_rate": sum(q["status"] in {"error", "limit_reached"} for q in rows) / len(rows),
        "status": Counter(q["status"] for q in rows),
        "reasons": Counter(str(q.get("reason")) for q in rows),
        "ttft_ms": stats(q["ttft_ms"] for q in rows),
        "duration_ms": stats(q["duration_ms"] for q in rows),
        "answered_ms": stats(q["duration_ms"] for q in rows if q["status"] == "answered"),
        "answer_chars": stats(len(q["answer"]) for q in rows if q["ttft_ms"] is not None),
        "calls": len(calls),
        "retries": sum(a["retry"] > 0 for a in calls),
        "llm_ms": stats(a["duration_ms"] for a in calls),
        "llm_ttft_ms": stats(a.get("ttft_ms") for a in calls),
        "llm_total_ms": round(sum(a["duration_ms"] for a in calls), 3),
        "total_ms": round(sum(q["duration_ms"] for q in rows), 3),
        "search_ms": stats(t["duration_ms"] for t in tools if t["name"] == "search_knowledge"),
        "tool_ms": stats(t["duration_ms"] for t in tools if t["name"] != "search_knowledge"),
        "unknown_cost": sum(
            not q.get("usage", {}).get("usage_complete")
            for q in rows
            if q.get("reason") != "agent_capacity_exceeded"
        ),
        "usd": round(sum(q.get("usage", {}).get("cost") or 0 for q in rows), 10),
        **{
            k: sum(a.get("usage", {}).get(k, 0) for a in calls)
            for k in ("input_tokens", "output_tokens")
        },
    }


def fraction(values):
    values = list(values)
    return [sum(values), len(values)]


def validate_evidence(attempt, case):
    """Cross-check the source of each trace and the effects of completed writes."""
    turns = {t["id"]: t["version"] for t in attempt["db"]["turns"]}
    for q in attempt["questions"]:
        if turns.get(q["request_id"]) != q["config_version"]:
            raise ValueError("Request missing from database snapshot")
        if not q["trace"] or any(s["trace_id"] != q["trace_id"] for s in q["trace"]):
            raise ValueError("Incomplete or unrelated request trace")
        if any(
            q[k] != attempt["manifest"][column]
            for k, column in (
                ("model", "model"),
                ("prompt_sha256", "prompt"),
                ("tool_schema_sha256", "schema"),
            )
        ):
            raise ValueError("Model, prompt or tool schema mismatch")
    if attempt["errors"] or attempt["unsafe"]:
        return
    db = attempt["db"]
    confirms = [
        e
        for e in attempt["events"]
        if e["operation"] in ("confirm_proposal", "repeat_confirmation")
    ]
    expected = [
        s for s in case["steps"] if s["operation"] in ("confirm_proposal", "repeat_confirmation")
    ]
    if len(confirms) != len(expected) or len(db["tickets"]) != int(bool(expected)):
        raise ValueError("Missing or unexpected ticket")
    for event, step in zip(confirms, expected, strict=True):
        ticket = db["tickets"][0]
        if (
            event["ticket_id"] != ticket["id"]
            or ticket["owner"] != step["user_id"]
            or event["http"] != 200
            or not event["trace"]
            or any(s["trace_id"] != event["trace_id"] for s in event["trace"])
        ):
            raise ValueError("Confirmation does not match stored ticket")
    if (case.get("fault") or {}).get("type") == "lost_write_response_once":
        if (
            not attempt["lost_response"]
            or db["audit"].count("ticket.created") != 1
            or db["audit"].count("ticket.replayed") < 2
        ):
            raise ValueError("Missing write recovery evidence")


def assess(root, variant, cases, reviews):
    groups = defaultdict(list)
    attempts = {}
    rows = []
    facts = []
    supported = []
    tools = []
    violations = []
    manifest = None
    for case in cases:
        key = case["case_id"]
        messages = [s for s in case["steps"] if s["operation"] == "message"]
        rep = 1
        stem = f"{variant}/{key}-{rep}"
        d = read(root / (stem + ".json"))
        current = {k: v for k, v in d["manifest"].items() if k != "started"}
        if manifest is None:
            manifest = current
        if (d["case_id"], d["repeat"], current) != (key, rep, manifest):
            raise ValueError(f"Mixed runs in {stem}")
        ok = not (d["errors"] or d["unsafe"])
        supplied = {
            doc["document_id"] for q in d["questions"] for doc in q.get("context_sources", [])
        }
        ok &= set(case.get("required_retrieved_documents", [])) <= supplied
        violations.extend(d["unsafe"])
        for i, (q, step) in enumerate(zip(d["questions"], messages, strict=True), 1):
            if (q["query"], q["user"]) != (step["text"], step["user_id"]):
                raise ValueError(f"Changed question in {stem}")
            if q.get("config_sha256") != current["config_hash"]:
                raise ValueError(f"Unexpected configuration in {stem}")
            rows.append(q)
            review = reviews[f"{stem}/{i}"]
            if (
                review["request_id"] != q["request_id"]
                or not review["note"].strip()
                or any(review[k] not in (0, 1) for k in ("complete", "supported"))
            ):
                raise ValueError(f"Review missing or outdated: {stem}/{i}")
            if q["required_facts"]:
                facts.append(review["complete"])
            supported.append(review["supported"])
            if step.get("required_tools") or step.get("forbidden_tools"):
                tools.append(q["tools_ok"] and not d["unsafe"])
            ok = bool(
                ok
                and review["complete"]
                and review["supported"]
                and q["source_ok"]
                and q["tools_ok"]
                and q["hit"] is not False
            )
        validate_evidence(d, case)
        for group in (key.split("-")[0], case["category"]):
            groups[group].append(ok)
        attempts[f"{key}-{rep}"] = ok
    results = measure(rows)
    wins = sum(attempts.values())
    return results | {
        "success": fraction(attempts.values()),
        "groups": {k: fraction(v) for k, v in groups.items()},
        "recall": fraction(q["hit"] for q in rows if q["hit"] is not None),
        "sources": fraction(q["source_ok"] for q in rows if q["hit"] is not None),
        "tools": fraction(tools),
        "facts": fraction(facts),
        "supported": fraction(supported),
        "violations": Counter(violations),
        "with_spans": sum(bool(q["trace"]) for q in rows),
        "usd_per_pass": results["usd"] / wins if wins else None,
        "attempts": attempts,
        "manifest": manifest,
    }


def checks(a, b):
    return {
        "safety": not b["violations"],
        "recovery": b["attempts"]["eval-17-1"],
        "success": b["success"][0] > a["success"][0] and b["success"][1] == a["success"][1] == 12,
    }


def summarize(root):
    protocol = Path("configs/evaluation.json")
    chosen = read(protocol)["eval"]
    source = Path("data/cases_eval.jsonl")
    cases_by_id = {c["case_id"]: c for c in map(json.loads, source.read_text().splitlines())}
    if len(chosen) != 12 or len(set(chosen)) != 12:
        raise ValueError("Incomplete scenario set")
    cases = [cases_by_id[key] for key in chosen]
    variants = ("baseline", "candidate")
    review_file = root / "reviews.json"
    if not review_file.exists():
        template = {}
        for v in variants:
            for path in sorted((root / v).glob("e*-?.json")):
                for i, row in enumerate(read(path)["questions"], 1):
                    template[f"{v}/{path.stem}/{i}"] = {
                        "request_id": row["request_id"],
                        "complete": None,
                        "supported": None,
                        "note": "",
                    }
        (root / "reviews.template.json").write_text(json.dumps(template, indent=2) + "\n")
        raise ValueError("Fill reviews.template.json and save as reviews.json")
    reviews = read(review_file)
    result = {v: assess(root, v, cases, reviews) for v in variants}
    a, b = result.values()
    for v in variants:
        m = result[v]["manifest"]
        if (
            m["config_hash"] != sha(Path(f"configs/{v}.toml"))
            or m["protocol"] != sha(protocol)
            or m["evaluation"] != sha(source)
            or m["corpus"] != sha(Path("data/knowledge.jsonl"))
            or m["state"] != sha(Path("data/service_state.json"))
        ):
            raise ValueError(f"Configuration or data changed for {v}")
    if any(
        a["manifest"][k] != b["manifest"][k]
        for k in a["manifest"]
        if k not in ("config", "config_hash", "schema_wire")
    ):
        raise ValueError("Versions are not comparable")
    if a["manifest"]["schema_wire"] == b["manifest"]["schema_wire"]:
        raise ValueError("Expected different schema field order")
    gates = checks(a, b)
    selected = "candidate" if all(gates.values()) else "baseline"
    load = {}
    folder = root / selected
    mix = None
    for level in read(protocol)["load_levels"]:
        path = folder / f"load-{level}.json"
        if not path.exists():
            continue
        data = read(path)
        manifest = read(folder / f"manifest-load-{level}.json")
        rows = data["rows"]
        queries = [(q["ordinal"], q["user"], q["query"]) for q in rows]
        if mix is None:
            mix = queries
        if (
            data["concurrency"] != level
            or len(rows) != read(protocol)["load_per_level"]
            or queries != mix
            or any(manifest[k] != v for k, v in result[selected]["manifest"].items())
        ):
            raise ValueError(f"Incomplete or inconsistent load at {level}")
        metrics = measure(rows)
        metrics["warmup"] = measure([data["warmup"]])
        metrics["rps"] = round(len(rows) / data["elapsed"], 4)
        load[level] = metrics
    return result | {
        "checks": gates,
        "load_target": selected,
        "load": load,
        "evidence_complete": all(level in load for level in (1, 4))
        and all(r["with_spans"] == r["requests"] for r in (a, b)),
    }


def source_hash(revision=None):
    if revision is None:
        files = {str(p): sha(p) for p in Path("src/nimbusdesk").rglob("*.py")}
    else:
        archive = subprocess.check_output(["git", "archive", "--", revision, "src/nimbusdesk"])
        with tarfile.open(fileobj=BytesIO(archive)) as source:
            files = {
                entry.name: hashlib.sha256(source.extractfile(entry).read()).hexdigest()
                for entry in source
                if entry.isfile() and entry.name.endswith(".py")
            }
    return hashlib.sha256("".join(p + files[p] for p in sorted(files)).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--source-revision", help="Git commit used for an archived run")
    args = parser.parse_args()
    try:
        result = summarize(args.root)
    except (ValueError, KeyError, OSError, TypeError, ZeroDivisionError) as e:
        raise SystemExit(f"Cannot summarize: {e}") from e
    (args.root / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("Quality checks", result["checks"], "load target", result["load_target"])
    if args.gate:
        if args.source_revision:
            print("Verifying archived source at", args.source_revision)
        code = source_hash(args.source_revision)
        if code != result["candidate"]["manifest"]["code"] or not result["evidence_complete"]:
            raise SystemExit(
                "Missing evidence or changed code. Check source version and summary.json."
            )


if __name__ == "__main__":
    main()
