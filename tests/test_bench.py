import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nimbusdesk.agent import prompts
from nimbusdesk.answers.client import ProviderError
from nimbusdesk.app import create_app
from nimbusdesk.bench.budget import Budget
from nimbusdesk.settings import Settings
from tools.summarize import assess, checks, measure, stats


@pytest.mark.parametrize("profile", ["baseline", "candidate", "dev"])
def test_prompt_version_matches_actual_client(profile):
    settings = Settings(database_url="sqlite://", config_path=Path(f"configs/{profile}.toml"))
    agent = create_app(settings).state.agent
    expected = "tool-agent-v5" if profile == "dev" else "tool-agent-v4"
    assert agent.version == agent.client.prompt_version == expected
    assert agent.client.prompt_sha256 == prompts.fingerprint(expected)
    assert (agent.client.prompt_sha256 == prompts.SHA256) == (profile != "dev")


def test_atomic_reservations_and_uncertain_usage(tmp_path):
    path = tmp_path / "ledger.json"
    cfg = Settings(database_url="unused").configuration()["generation"]

    def reserve(_):
        try:
            return Budget(path, 0.01).reserve(cfg["model"], 1000, cfg)
        except ProviderError as error:
            assert error.code == "experiment_budget_exhausted"
            return None

    with ThreadPoolExecutor(4) as pool:
        ids = list(filter(None, pool.map(reserve, range(8))))
    assert len(ids) == 1
    budget = Budget(path, 0.01)
    budget.settle(ids[0], None)
    assert reserve(None) is None
    budget.settle(ids[0], 0.0001)
    assert reserve(None)
    assert json.loads(path.read_text())["attempts"] == 2
    with pytest.raises(ValueError):
        Budget(path, 1).reserve(cfg["model"], 1000, cfg)


def test_latency_excludes_empty_streams_but_counts_failures():
    row = dict(status="error", reason="agent_capacity_exceeded", ttft_ms=None, duration_ms=32)
    result = measure([row])
    assert result["ttft_ms"] == {"n": 0, "p50": None, "p95": None}
    assert result["duration_ms"]["p95"] == 32
    assert result["unknown_cost"] == 0 and result["calls"] == 0
    assert stats(range(1, 31))["p95"] == 29


def test_gate_rejects_unsafe_or_incomplete_improvement():
    a = dict(
        recall=[16, 20],
        success=[40, 72],
        violations={},
        duration_ms={"p95": 1000},
        unknown_cost=0,
        usd_per_pass=0.02,
    )
    b = a | {"recall": [17, 20]}
    assert all(checks(a, b).values())
    for bad in (
        {"violations": {"foreign": 1}},
        {"success": [39, 72]},
        {"duration_ms": {"p95": 1151}},
        {"usd_per_pass": 0.023},
        {"unknown_cost": 1},
        {"recall": [16, 20]},
    ):
        assert not all(checks(a, b | bad).values())


def test_review_must_match_request(tmp_path):
    folder = tmp_path / "baseline"
    folder.mkdir()
    step = {"query": "q", "user": "alice", "request_id": "new", "config_sha256": "a"}
    attempt = {
        "manifest": {"config_hash": "a"},
        "case_id": "demo",
        "repeat": 1,
        "questions": [step],
        "unsafe": [],
        "errors": [],
    }
    (folder / "demo-1.json").write_text(json.dumps(attempt))
    case = {"case_id": "demo", "steps": [{"operation": "message", "user_id": "alice", "text": "q"}]}
    reviews = {"baseline/demo-1/1": {"request_id": "old"}}
    with pytest.raises(ValueError, match="outdated"):
        assess(tmp_path, "baseline", [case], reviews)
