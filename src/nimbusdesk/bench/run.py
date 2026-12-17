"""Run against ephemeral schemas and real loopback HTTP. No production service tokens."""

import argparse
import hashlib
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, Queue

from nimbusdesk.agent.contracts import Step
from nimbusdesk.agent.service import SCHEMA_SHA256
from nimbusdesk.answers.client import provider_schema
from nimbusdesk.bench.budget import Budget
from nimbusdesk.bench.cases import evaluate
from nimbusdesk.bench.lab import Lab
from nimbusdesk.settings import Settings

MIX = [
    "Какой сейчас тариф нашей организации?",
    "Можно ли загрузить 800 МиБ на Team?",
    "Что со статусом загрузки в нашем регионе?",
    "Какой статус у моего обращения T100?",
    "На Team корзина очищается через сколько дней?",
] * 2
PROTOCOL = Path("configs/evaluation.json")


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def metadata(lab):
    return dict(
        config=lab.state.config["version"],
        config_hash=lab.state.config["sha256"],
        index=lab.index,
        protocol=sha(PROTOCOL),
        evaluation=sha(Path("data/cases_eval.jsonl")),
        corpus=sha(Path("data/knowledge.jsonl")),
        state=sha(Path("data/service_state.json")),
        prompt=lab.state.agent.client.prompt_sha256,
        schema=SCHEMA_SHA256,
        schema_wire=hashlib.sha256(
            json.dumps(
                provider_schema(Step, lab.state.agent.client.config),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        model=lab.state.agent.client.model,
        code=hashlib.sha256(
            "".join(str(p) + sha(p) for p in sorted(Path("src/nimbusdesk").rglob("*.py"))).encode()
        ).hexdigest(),
        pricing=lab.state.config["generation"]["pricing"],
        started=time.time(),
    )


def load(lab, output, level):
    if output.exists():
        raise ValueError(f"{output} already exists. Choose a new RUN.")
    warm = lab.message("alice", MIX[0])
    rows = []

    def invoke(item):
        i, q = item
        result = lab.message("alice", q)
        result["ordinal"] = i
        return result

    begin = time.monotonic()
    with ThreadPoolExecutor(level) as pool:
        for row in pool.map(invoke, enumerate(MIX, 1)):
            rows.append(row)
            save(
                output,
                dict(concurrency=level, warmup=warm, rows=rows, elapsed=time.monotonic() - begin),
            )
    print("load", level, len(rows), sum(r["status"] == "answered" for r in rows), flush=True)


def run(args, settings, budget, path):
    queue = Queue()
    if args.mode == "eval":
        split = "dev" if args.dev else "eval"
        selected = json.loads(PROTOCOL.read_text())[split]
        if len(set(selected)) != len(selected) or (split == "eval" and len(selected) != 12):
            raise ValueError("Invalid scenario selection")
        lines = Path(f"data/cases_{split}.jsonl").read_text().splitlines()
        cases = {case["case_id"]: case for case in map(json.loads, lines)}
        for key in selected:
            filename = path / f"{key}-1.json"
            if not filename.exists():
                queue.put((cases[key], filename))

    def worker(index):
        lab = Lab(settings, budget)
        try:
            lab.start()
            manifest = metadata(lab)
            if args.mode == "load":
                if (path / f"load-{args.level}.json").exists():
                    raise ValueError("Load already measured. Choose a new RUN.")
                save(path / f"manifest-load-{args.level}.json", manifest)
                load(lab, path / f"load-{args.level}.json", args.level)
                return
            while True:
                try:
                    case, filename = queue.get_nowait()
                except Empty:
                    return
                result = evaluate(lab, case)
                result.update(manifest=manifest, repeat=1)
                save(filename, result)
                print(
                    filename.stem,
                    [q["status"] for q in result["questions"]],
                    result["errors"],
                    result["unsafe"],
                    flush=True,
                )
                reasons = {q.get("reason") for q in result["questions"]}
                if reasons & {
                    "experiment_budget_exhausted",
                    "llm_not_configured",
                    "unpriced_model",
                    "llm_transport_error",
                    "llm_unavailable",
                }:
                    raise RuntimeError(f"Experiment stopped: {reasons}")
        finally:
            lab.close()

    with ThreadPoolExecutor(args.workers if args.mode == "eval" else 1) as pool:
        list(pool.map(worker, range(args.workers if args.mode == "eval" else 1)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["eval", "load"])
    parser.add_argument("--config", choices=["baseline", "candidate"], default="baseline")
    parser.add_argument("--level", type=int, choices=[1, 4, 8], default=4)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("artifacts/experiment"))
    parser.add_argument("--budget", type=float, default=3)
    parser.add_argument("--ledger", type=Path)
    args = parser.parse_args()
    logging.disable(logging.INFO)
    path = (args.out / "dev" if args.dev else args.out) / args.config
    path.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.ledger or args.out / "budget.json", args.budget)
    settings = Settings(
        database_url=os.environ["DATABASE_URL"],
        config_path=Path(f"configs/{args.config}.toml"),
        llm_api_key=os.environ.get("LLM_API_KEY", ""),
        llm_ca_bundle=os.environ.get("LLM_CA_BUNDLE", ""),
    )
    if not settings.llm_api_key:
        parser.error("Set LLM_API_KEY for real evaluation")
    run(args, settings, budget, path)


if __name__ == "__main__":
    main()
