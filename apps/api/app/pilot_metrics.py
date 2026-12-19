"""Summarize a manually reviewed pilot CSV without storing contact identities."""

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path


def nonnegative(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("Review time and cost must be finite and non-negative")
    return number


def summarize(rows: list[dict]) -> dict:
    def total(field: str) -> int:
        values = [row[field].strip().lower() for row in rows]
        if any(value not in {"yes", "no"} for value in values):
            raise ValueError(f"{field} must be yes or no on every row")
        return values.count("yes")

    def rate(numerator: float, denominator: int) -> float | None:
        return round(numerator / denominator, 4) if denominator else None

    correct = total("company_correct")
    sourced = total("has_first_party_evidence")
    named = total("named_contact_found")
    current = total("role_current")
    found = total("address_found")
    verified = total("address_verified")
    if any(
        (row["role_current"].strip().lower() == "yes" and row["named_contact_found"].strip().lower() != "yes")
        or (row["address_verified"].strip().lower() == "yes" and row["address_found"].strip().lower() != "yes")
        for row in rows
    ):
        raise ValueError("A current role requires a named contact, and a verified address requires an address.")
    minutes = sum(nonnegative(row["review_minutes"]) for row in rows)
    spend = sum(nonnegative(row["allocated_provider_cost_usd"]) for row in rows)
    # A verified mailbox and a correct company on different rows are never a usable match.
    same_row = sum(all(row[k].strip().lower() == "yes" for k in (
        "company_correct", "has_first_party_evidence", "named_contact_found", "role_current", "address_verified"
    )) for row in rows)
    extended = _buyer_metrics(rows, minutes, spend) if rows and "run_id" in rows[0] else {}
    return {
        **extended,
        "correct_current_verified_rows": same_row,
        "rows_reviewed": len(rows),
        "correct_companies": correct,
        "company_precision": rate(correct, len(rows)),
        "first_party_evidence_coverage": rate(sourced, len(rows)),
        "current_role_precision": rate(current, named),
        "addresses_found": found,
        "verified_addresses": verified,
        "verified_address_yield": rate(verified, len(rows)),
        "review_minutes": round(minutes, 2),
        "allocated_provider_cost_usd": round(spend, 4),
        "cost_per_correct_company_usd": rate(spend, correct),
        "cost_per_verified_address_usd": rate(spend, verified),
    }


def _buyer_metrics(rows: list[dict], minutes: float, spend: float) -> dict:
    """One row per primary suggestion, including a placeholder for firms without a buyer."""
    companies = {}
    people = set()
    matched, verified = set(), set()
    correct_people = 0
    for row in rows:
        firm = (row["run_id"].strip(), row["company_id"].strip())
        disposition = row["disposition"].strip().lower()
        if not all(firm) or disposition not in {"accepted", "needs_review", "excluded"}:
            raise ValueError("Provide run_id, company_id and an accepted, needs_review or excluded disposition.")
        for flag in ("requirements_met", "target_role", "work_address"):
            if row[flag].strip().lower() not in {"yes", "no"}:
                raise ValueError(f"{flag} must be yes or no")

        def yes(field, record=row):
            return record[field].strip().lower() == "yes"

        fit = yes("company_correct") and yes("has_first_party_evidence") and yes("requirements_met")
        if companies.setdefault(firm, (disposition, fit)) != (disposition, fit):
            raise ValueError("Conflicting company labels within a run.")
        person = row["contact_id"].strip()
        if bool(person) != yes("named_contact_found"):
            raise ValueError("Give each named contact an anonymous contact_id and leave other contact IDs blank.")
        if not person or disposition != "accepted":
            continue
        key = (*firm, person)
        if key in people:
            raise ValueError("Duplicate contact within a company and run.")
        people.add(key)
        if fit and yes("role_current") and yes("target_role"):
            correct_people += 1
            matched.add(firm)
            if yes("work_address") and yes("address_verified"):
                verified.add(firm)

    accepted = [fit for decision, fit in companies.values() if decision == "accepted"]

    def per(value, n):
        return round(value / n, 4) if n else None

    return {
        "accepted_companies": len(accepted), "accepted_company_precision": per(sum(accepted), len(accepted)),
        "primary_contacts": len(people), "target_buyer_precision": per(correct_people, len(people)),
        "companies_with_target_buyer": len(matched), "companies_with_verified_buyer": len(verified),
        "buyer_coverage_among_accepted": per(len(matched), len(accepted)),
        "cost_per_buyer_company_usd": per(spend, len(matched)),
        "cost_per_verified_buyer_company_usd": per(spend, len(verified)),
        "review_minutes_per_buyer_company": per(minutes, len(matched)),
    }


def _trial_key(row: dict) -> tuple[str, str]:
    case, source = row["case_id"], row["source"]
    if not isinstance(case, str) or not case.strip() or source not in {"A", "B"}:
        raise ValueError("Use case_id and the blinded source A or B for every attempt.")
    return case, source


def _paired_metrics(rows: list[dict], attempts: list[dict], costs: list[dict] | None) -> dict:
    """Join blinded case IDs, accounting for attempts that have no review rows."""
    records = {}
    cases = defaultdict(set)
    for attempt in attempts:
        case, source = key = _trial_key(attempt)
        if key in records or attempt.get("attempts", 1) != 1:
            raise ValueError("Expected one attempt per case and source.")
        group, _, index = case.rpartition("-")
        if group not in {"broad_icp", "local", "exact_company", "signals"} or not index.isdigit():
            raise ValueError("Use case IDs from the paired search trial.")
        count = attempt["usable_results"]
        if type(count) is not int or not 0 <= count <= 10:
            raise ValueError("Invalid usable_results in attempt log.")
        outcome = attempt["outcome"]
        if not isinstance(outcome, str) or not outcome.strip() or (outcome != "ok" and count):
            raise ValueError("Invalid outcome or results on a failed attempt.")
        records[key] = {
            "group": group, "latency": nonnegative(attempt["latency_ms"]), "count": count,
            "failed": outcome != "ok", "ranks": set(), "top1": False,
        }
        cases[case].add(source)
    if not cases or any(sources != {"A", "B"} for sources in cases.values()):
        raise ValueError("Balanced comparison requires one A and one B attempt per case, including empty searches.")

    for row in rows:
        record = records.get(_trial_key(row))
        if not record or record["group"] != row["group"]:
            raise ValueError("A review does not match a logged attempt and group.")
        rank = int(row["rank"])
        if rank not in range(1, 11) or rank in record["ranks"]:
            raise ValueError("Use unique result ranks from 1 to 10 per attempt.")
        record["ranks"].add(rank)
        if rank == 1 and row["disposition"].strip().lower() == "accepted":
            record["top1"] = True
    if any(len(record["ranks"]) != record["count"] for record in records.values()):
        raise ValueError("Review every usable result for each attempted search.")

    if costs is not None:
        for cost in costs:
            record = records.get(_trial_key(cost))
            if not record or "cost" in record:
                raise ValueError("Duplicate or unknown case/source in costs.")
            record["cost"] = nonnegative(cost["cost_usd"])
        if any("cost" not in record for record in records.values()):
            raise ValueError("Provide a cost for every attempt, including zero charges.")

    groups = defaultdict(list)
    for (_, source), record in records.items():
        groups[(record["group"], source)].append(record)
    metrics = {}
    for key, group_rows in groups.items():
        delays = sorted(item["latency"] for item in group_rows)
        n = len(delays)
        metrics[key] = {
            "queries_attempted": n,
            "empty_queries": sum(not item["failed"] and not item["count"] for item in group_rows),
            "failed_queries": sum(item["failed"] for item in group_rows),
            "latency_p50_ms": delays[math.ceil(0.50 * n) - 1],
            "latency_p95_ms": delays[math.ceil(0.95 * n) - 1],
        }
        if key[0] == "exact_company":
            metrics[key]["exact_top1_rate"] = round(sum(item["top1"] for item in group_rows) / n, 4)
        if costs is not None:
            metrics[key]["cost_usd"] = math.fsum(item["cost"] for item in group_rows)
    return metrics


def discovery_summary(rows: list[dict], attempts: list[dict] | None = None, costs: list[dict] | None = None) -> list[dict]:
    if costs is not None and attempts is None:
        raise ValueError("--costs requires --attempts for full query coverage.")
    paired = _paired_metrics(rows, attempts, costs) if attempts is not None else {}
    totals = defaultdict(lambda: {"queries": set(), "accepted": set(), "evidenced": set(), "minutes": 0.0})
    for row in rows:
        disposition = row["disposition"].strip().lower()
        if disposition not in {"accepted", "rejected", "needs_review"}:
            raise ValueError("Label each discovery result accepted, rejected, or needs_review")
        group = totals[(row["group"], row["source"])]
        group["queries"].add(row["case_id"])
        group["minutes"] += nonnegative(row["reviewer_minutes"])
        if disposition == "accepted":
            if not row["domain"].strip():
                raise ValueError("Accepted results require a company domain")
            result = (row["case_id"], row["domain"].strip().lower())
            group["accepted"].add(result)
            if row["official_evidence_url"].strip():
                group["evidenced"].add(result)
    for key, metrics in paired.items():
        count = len(totals[key]["accepted"])
        if costs is not None:
            metrics["cost_per_accepted_domain_usd"] = round(metrics["cost_usd"] / count, 6) if count else None
            metrics["cost_usd"] = round(metrics["cost_usd"], 6)
    return [
        {"group": group, "source": source, "queries_with_results": len(row["queries"]),
         "accepted_domains_across_queries": len(row["accepted"]), "with_first_party_evidence": len(row["evidenced"]),
         "review_minutes": round(row["minutes"], 2), **paired.get((group, source), {})}
        for (group, source), row in sorted(totals.items())
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviews", type=Path)
    parser.add_argument("--discovery", action="store_true", help="summarize the blinded provider trial review.csv")
    parser.add_argument("--attempts", type=Path, help="paired discovery attempts.jsonl, including empty and failed searches")
    parser.add_argument("--costs", type=Path, help="CSV of case_id,source,cost_usd for every logged attempt")
    args = parser.parse_args()
    if (args.attempts or args.costs) and not args.discovery:
        parser.error("--attempts and --costs apply only to --discovery")
    try:
        with args.reviews.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))
        if not rows and not args.attempts:
            raise ValueError("Add reviewed results before calculating metrics.")
        attempts, costs = None, None
        if args.attempts:
            with args.attempts.open(encoding="utf-8-sig") as source:
                attempts = [json.loads(line) for line in source if line.strip()]
        if args.costs:
            with args.costs.open(encoding="utf-8-sig", newline="") as source:
                costs = list(csv.DictReader(source))
        print(json.dumps(discovery_summary(rows, attempts, costs) if args.discovery else summarize(rows), indent=2))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
