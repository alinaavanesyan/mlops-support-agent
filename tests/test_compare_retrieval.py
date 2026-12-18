from tools.compare_retrieval import inputs, summarize


def test_retrieval_groups_only_include_current_public_targets():
    groups, allowed, manifest = inputs()
    assert manifest["retrieval"]["top_k"] == 5
    assert "ranking" not in manifest["retrieval"]
    assert [r["id"] for r in groups["dev"]] == [
        "dev-01",
        "dev-02",
        "dev-03",
        "dev-04",
        "dev-06",
        "dev-10",
    ]
    assert len(groups["probes"]) == 6
    assert all(r["expected"] in allowed for rows in groups.values() for r in rows)


def test_ranking_metrics_include_misses_and_detect_obsolete_or_unknown_sources():
    rows = [
        dict(expected="a@v2", dense=["b@v1", "a@v2"], hybrid=["a@v2", "b@v1"]),
        dict(expected="a@v2", dense=[], hybrid=["a@v1", "private@v1"]),
    ]
    report = summarize(rows, {"a@v2", "b@v1"})
    assert report["dense"] == {
        "recall@1": 0,
        "recall@5": 0.5,
        "mrr@5": 0.25,
        "invalid_hits": 0,
    }
    assert report["hybrid"] == {
        "recall@1": 0.5,
        "recall@5": 0.5,
        "mrr@5": 0.5,
        "invalid_hits": 2,
    }
    assert report["different_order_or_members"] == 2
    assert report["different_members"] == 1
