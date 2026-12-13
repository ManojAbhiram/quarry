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
    return {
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


def discovery_summary(rows: list[dict]) -> list[dict]:
    totals = defaultdict(lambda: {"queries": set(), "accepted": set(), "evidenced": set(), "minutes": 0.0})
    for row in rows:
        disposition = row["disposition"].strip().lower()
        if disposition not in {"accepted", "rejected", "needs_review"}:
            raise ValueError("Label each discovery result accepted, rejected, or needs_review")
        group = totals[(row["group"], row["source"])]
        group["queries"].add(row["case_id"])
        group["minutes"] += nonnegative(row["reviewer_minutes"])
        if disposition == "accepted":
            if not row["domain"]:
                raise ValueError("Accepted results require a company domain")
            result = (row["case_id"], row["domain"].strip().lower())
            group["accepted"].add(result)
            if row["official_evidence_url"].strip():
                group["evidenced"].add(result)
    return [
        {"group": group, "source": source, "queries_with_results": len(row["queries"]),
         "accepted_domains_across_queries": len(row["accepted"]), "with_first_party_evidence": len(row["evidenced"]),
         "review_minutes": round(row["minutes"], 2)}
        for (group, source), row in sorted(totals.items())
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviews", type=Path)
    parser.add_argument("--discovery", action="store_true", help="summarize the blinded provider trial review.csv")
    args = parser.parse_args()
    try:
        with args.reviews.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))
        if not rows:
            raise ValueError("Add reviewed results before calculating metrics.")
        print(json.dumps(discovery_summary(rows) if args.discovery else summarize(rows), indent=2))
    except (OSError, KeyError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
