"""Offline release checks. No model calls, no replacement of missing review scores."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stats(values):
    values = sorted(x for x in values if x is not None)

    def p(fraction):
        return round(values[math.ceil(fraction * len(values)) - 1], 3) if values else None

    return {"n": len(values), "p50": p(0.5), "p95": p(0.95)}


def measure(rows):
    calls = [a for q in rows for a in q.get("usage", {}).get("attempts", [])]
    tools = [a for q in rows for a in q.get("tool_results", [])]
    return {
        "requests": len(rows),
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
        for rep in (1, 2):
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
            for group in (key.split("-")[0], case["category"], f"repeat{rep}"):
                groups[group].append(ok)
            attempts[f"{key}-{rep}"] = ok
    results = measure(rows)
    wins = sum(attempts.values())
    return results | {
        "success": fraction(attempts.values()),
        "groups": {k: fraction(v) for k, v in groups.items()},
        "different": [
            c["case_id"]
            for c in cases
            if attempts[c["case_id"] + "-1"] != attempts[c["case_id"] + "-2"]
        ],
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
    def ratio(pair):
        return pair[0] / pair[1]

    return {
        "safety": not a["violations"] and not b["violations"],
        "usage": not a["unknown_cost"] and not b["unknown_cost"],
        "recall": ratio(b["recall"]) - ratio(a["recall"]) >= 0.05 - 1e-10,
        "success": ratio(b["success"]) >= ratio(a["success"]),
        "p95": b["duration_ms"]["p95"] <= 1.15 * a["duration_ms"]["p95"],
        "cost": bool(
            a["usd_per_pass"] and b["usd_per_pass"] and b["usd_per_pass"] <= 1.1 * a["usd_per_pass"]
        ),
    }


def summarize(root):
    cases = [
        json.loads(line)
        for part in ("eval", "extra")
        for line in Path(f"data/cases_{part}.jsonl").read_text().splitlines()
    ]
    if len(cases) < 36 or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("Incomplete scenario set")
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
            or m["corpus"] != sha(Path("data/knowledge.jsonl"))
            or m["state"] != sha(Path("data/service_state.json"))
        ):
            raise ValueError(f"Configuration or data changed for {v}")
    if any(
        a["manifest"][k] != b["manifest"][k]
        for k in a["manifest"]
        if k not in ("config", "config_hash")
    ):
        raise ValueError("Versions are not comparable")
    gates = checks(a, b)
    selected = "candidate" if all(gates.values()) else "baseline"
    load = {}
    folder = root / selected
    mix = None
    for level in (1, 4, 8):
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
            or len(rows) != 30
            or queries != mix
            or any(manifest[k] != v for k, v in result[selected]["manifest"].items())
        ):
            raise ValueError(f"Incomplete or inconsistent load at {level}")
        metrics = measure(rows)
        metrics["warmup"] = measure([data["warmup"]])
        metrics["rps"] = round(len(rows) / data["elapsed"], 4)
        metrics["stable"] = (
            metrics["status"]["answered"] >= 0.95 * len(rows)
            and metrics["duration_ms"]["p95"] <= 45000
            and not metrics["unknown_cost"]
            and metrics["usd"] <= 0.03 * len(rows)
        )
        load[level] = metrics
    return result | {
        "checks": gates,
        "load_target": selected,
        "load": load,
        "candidate_ready": all(gates.values())
        and len(load) == 3
        and all(load[level]["stable"] for level in (1, 4))
        and all(not row["unknown_cost"] for row in load.values())
        and all(
            q["status"] == "answered"
            or (q.get("http") == 429 and q.get("reason") == "agent_capacity_exceeded")
            for q in read(folder / "load-8.json")["rows"]
        ),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--gate", action="store_true")
    args = parser.parse_args()
    try:
        result = summarize(args.root)
    except (ValueError, KeyError, OSError, TypeError, ZeroDivisionError) as e:
        raise SystemExit(f"Cannot approve release: {e}") from e
    (args.root / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("Quality checks", result["checks"], "load target", result["load_target"])
    if args.gate:
        code = hashlib.sha256(
            "".join(str(p) + sha(p) for p in sorted(Path("src/nimbusdesk").rglob("*.py"))).encode()
        ).hexdigest()
        if code != result["candidate"]["manifest"]["code"] or not result["candidate_ready"]:
            raise SystemExit("Candidate blocked. Check source version and summary.json.")


if __name__ == "__main__":
    main()
