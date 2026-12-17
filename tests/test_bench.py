import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nimbusdesk.agent import prompts
from nimbusdesk.answers.client import ProviderError
from nimbusdesk.app import create_app
from nimbusdesk.bench.budget import Budget
from nimbusdesk.settings import Settings
from tools.summarize import assess, checks, measure, stats, validate_evidence


@pytest.mark.parametrize("profile", ["baseline", "candidate", "dev"])
def test_prompt_version_matches_actual_client(profile):
    settings = Settings(database_url="sqlite://", config_path=Path(f"configs/{profile}.toml"))
    agent = create_app(settings).state.agent
    expected = "tool-agent-v7"
    assert agent.version == agent.client.prompt_version == expected
    assert agent.client.prompt_sha256 == prompts.fingerprint(expected)
    assert agent.client.config["sort_schema_keys"] == (profile == "baseline")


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
    a = dict(success=[10, 12], violations={}, attempts={"eval-17-1": True})
    b = a | {"success": [11, 12]}
    assert all(checks(a, b).values())
    for bad in (
        {"attempts": {"eval-17-1": False}},
        {"violations": {"foreign": 1}},
        {"success": [10, 12]},
        {"success": [11, 13]},
    ):
        assert not all(checks(a, b | bad).values())


def test_protocol_and_controlled_schema_change():
    import tomllib

    protocol = json.loads(Path("configs/evaluation.json").read_text())
    assert len(set(protocol["eval"])) == len(protocol["eval"]) == 12
    assert protocol["attempts_per_case"] == 1
    assert stats([1, 4, None])["p50"] == 2.5
    cfg = [tomllib.loads(Path(f"configs/{v}.toml").read_text()) for v in ("baseline", "candidate")]
    from nimbusdesk.agent.contracts import Step
    from nimbusdesk.answers.client import provider_schema

    schemas = []
    for c in cfg:
        c.pop("version")
        schemas.append(provider_schema(Step, c["generation"]))
        c["generation"].pop("sort_schema_keys")
    assert cfg[0] == cfg[1] and schemas[0] == schemas[1]
    for s, order in zip(schemas, [["arguments", "name"], ["name", "arguments"]], strict=True):
        assert list(s["$defs"]["PrepareCall"]["properties"]) == order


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


def test_missing_replay_or_unexpected_database_effect_is_rejected():
    step = {"operation": "confirm_proposal", "user_id": "alice"}
    event = {
        "operation": "confirm_proposal",
        "ticket_id": "abc",
        "http": 200,
        "trace": [{"trace_id": "trace"}],
        "trace_id": "trace",
    }
    case = {"steps": [step], "fault": {"type": "lost_write_response_once"}}
    db = {
        "turns": [],
        "tickets": [{"id": "abc", "owner": "alice"}],
        "audit": ["ticket.created", "ticket.replayed"],
    }
    attempt = {
        "db": db,
        "errors": [],
        "unsafe": [],
        "questions": [],
        "events": [event],
        "lost_response": True,
    }
    with pytest.raises(ValueError, match="recovery"):
        validate_evidence(attempt, case)
    db["audit"].append("ticket.replayed")
    validate_evidence(attempt, case)
    db["tickets"].append({"id": "xyz"})
    with pytest.raises(ValueError, match="unexpected ticket"):
        validate_evidence(attempt, case)
