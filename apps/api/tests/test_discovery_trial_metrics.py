import json
import sys

import pytest

from app.pilot_metrics import discovery_summary, main


def attempt(index, source, count=0, outcome="ok"):
    return {"case_id": f"exact_company-{index:02d}", "source": source, "usable_results": count,
            "outcome": outcome, "latency_ms": index * 100}


def review(rank):
    return {"case_id": "exact_company-01", "group": "exact_company", "source": "A", "rank": str(rank),
            "domain": "a.example", "official_evidence_url": "https://a.example", "disposition": "accepted",
            "reviewer_minutes": "1"}


def test_paired_cost_and_quality_includes_empty_and_failed_queries():
    attempts = [attempt(1, "A", 2), attempt(1, "B"), attempt(2, "A"), attempt(2, "B", outcome="transport_failure")]
    costs = [{**entry, "cost_usd": "0.01"} for entry in attempts]
    a, b = discovery_summary([review(1), review(3)], attempts, costs)
    assert a["queries_attempted"] == 2 and a["queries_with_results"] == 1
    assert a["exact_top1_rate"] == 0.5 and a["accepted_domains_across_queries"] == 1
    assert a["cost_per_accepted_domain_usd"] == 0.02
    assert a["latency_p50_ms"] == 100 and a["latency_p95_ms"] == 200
    assert b["exact_top1_rate"] == 0 and b["cost_per_accepted_domain_usd"] is None
    assert b["empty_queries"] == b["failed_queries"] == 1


def test_missing_rank_one_is_a_miss_and_legacy_reviews_still_work():
    a, _ = discovery_summary([review(2)], [attempt(1, "A", 1), attempt(1, "B")])
    assert a["exact_top1_rate"] == 0 and "cost_usd" not in a
    assert discovery_summary([review(2)])[0]["queries_with_results"] == 1


@pytest.mark.parametrize("rows,attempts,costs", [
    ([], [attempt(1, "A")], None),
    ([], [attempt(1, "A"), attempt(1, "B"), attempt(1, "B")], None),
    ([], [attempt(1, "A", 1), attempt(1, "B")], None),
    ([review(1), review(1)], [attempt(1, "A", 2), attempt(1, "B")], None),
    ([], [attempt(1, "A"), attempt(1, "B")], []),
    ([], [attempt(1, "A"), attempt(1, "B")], [{**attempt(1, "A"), "cost_usd": "nan"}]),
])
def test_reject_partial_or_invalid_data(rows, attempts, costs):
    with pytest.raises(ValueError):
        discovery_summary(rows, attempts, costs)


def test_cli_all_empty_queries(tmp_path, monkeypatch, capsys):
    review_file, log, costs = (tmp_path / name for name in ("review.csv", "attempts.jsonl", "costs.csv"))
    review_file.write_text("case_id,source,rank\n")
    log.write_text("\n".join(json.dumps(attempt(1, source)) for source in ("A", "B")))
    costs.write_text("case_id,source,cost_usd\nexact_company-01,A,0.1\nexact_company-01,B,0\n")
    monkeypatch.setattr(sys, "argv", ["pilot_metrics", "--discovery", str(review_file),
                                      "--attempts", str(log), "--costs", str(costs)])
    assert main() == 0
    a, b = json.loads(capsys.readouterr().out)
    assert a["cost_usd"] == 0.1 and b["cost_usd"] == 0
    assert a["empty_queries"] == b["empty_queries"] == 1
