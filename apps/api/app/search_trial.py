"""Prepare a blinded Serper–Exa search review from the approved plan."""

import argparse
import csv
import json
import os
import secrets
import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from dotenv import dotenv_values

from app.core.utils import canonical_host
from app.services.serper import search_failure_code

GROUPS = ("broad_icp", "local", "exact_company", "signals")
REVIEW_COLUMNS = (
    "case_id", "group", "market", "query", "source", "rank", "domain", "url",
    "official_evidence_url", "disposition", "reason", "reviewer_minutes",
)


@dataclass(frozen=True)
class Intent:
    case_id: str
    group: str
    market: str
    query: str


def trial_intents(plan: Path, as_of: date) -> list[Intent]:
    text = plan.read_text(encoding="utf-8")
    _, separator, section = text.partition("### Paired discovery trial inputs\n")
    if not separator:
        raise ValueError("The paired discovery table is missing.")
    rows = [line.strip().strip("|").split("|") for line in section.partition("\n## ")[0].splitlines()
            if line.startswith("|")]
    rows = [[cell.strip() for cell in row] for row in rows[2:]]
    if len(rows) != 12 or any(len(row) != 5 or len(row[0]) != 2 or not all(row) for row in rows):
        raise ValueError("The trial needs 12 markets and query rows with four intents per row.")
    return [
        Intent(f"{group}-{index:02d}", group, row[0], f"{query} as of {as_of}" if group == "signals" else query)
        for index, row in enumerate(rows, 1)
        for group, query in zip(GROUPS, row[1:], strict=True)
    ]


def _public_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            return None
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        return None


def _search(client: httpx.Client, provider: str, key: str, intent: Intent) -> tuple[dict, list[str | None]]:
    if provider == "serper":
        endpoint, result_key, url_key = "https://google.serper.dev/search", "organic", "link"
        payload = {"q": intent.query, "gl": intent.market.lower(), "hl": "en", "num": 10}
    else:
        endpoint, result_key, url_key = "https://api.exa.ai/search", "results", "url"
        # Exa supports locality but has no equivalent of Serper's language parameter.
        payload = {"query": intent.query, "userLocation": intent.market, "numResults": 10, "type": "auto"}
    started = time.monotonic()
    urls = []
    try:
        response = client.post(endpoint, headers={"x-api-key": key}, json=payload)
        status = response.status_code
        if response.is_success:
            rows = response.json()[result_key]
            if not isinstance(rows, list):
                raise ValueError("Result list missing")
            urls = [_public_url(row.get(url_key)) if isinstance(row, dict) else None for row in rows[:10]]
            outcome = "ok"
        else:
            outcome = search_failure_code(response) if provider == "serper" else {
                401: "provider_credentials", 402: "provider_rate_limited",
                403: "provider_credentials", 429: "provider_rate_limited",
            }.get(status, "provider_unavailable")
    except httpx.TransportError:
        status, outcome = None, "transport_failure"
    except (ValueError, KeyError, TypeError):
        status, outcome = None, "invalid_response"
    return {
        "http_status": status, "outcome": outcome, "latency_ms": round((time.monotonic() - started) * 1000),
        "attempts": 1, "usable_results": sum(url is not None for url in urls),
    }, urls


def collect(intents: list[Intent], keys: dict[str, str], output: Path) -> bool:
    """Persist each attempted call and stop the trial on the first provider failure."""
    output.mkdir(parents=True, exist_ok=False)
    sources = ["A", "B"]
    secrets.SystemRandom().shuffle(sources)
    provider_labels = dict(zip(keys, sources, strict=True))
    (output / "provider-key.json").write_text(json.dumps(provider_labels, indent=2) + "\n", encoding="utf-8")
    with (output / "review.csv").open("w", encoding="utf-8", newline="") as review, (
        output / "attempts.jsonl"
    ).open("w", encoding="utf-8") as attempts, httpx.Client(timeout=18, follow_redirects=False) as client:
        writer = csv.DictWriter(review, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for intent in intents:
            for provider in sorted(keys, key=provider_labels.get):
                label = provider_labels[provider]
                attempt, urls = _search(client, provider, keys[provider], intent)
                attempts.write(json.dumps({"case_id": intent.case_id, "source": label, **attempt}) + "\n")
                attempts.flush()
                if attempt["outcome"] != "ok":
                    print(f"{provider} stopped the trial: {attempt['outcome']}, HTTP {attempt['http_status']}")
                    return False
                for rank, url in enumerate(urls, 1):
                    if url:
                        writer.writerow({**asdict(intent), "source": label, "rank": rank,
                                         "domain": canonical_host(url), "url": url})
                review.flush()
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--limit", type=int, default=48, choices=range(1, 49), metavar="1–48")
    parser.add_argument("--execute", action="store_true", help="Use the configured providers' credits")
    parser.add_argument("--output", type=Path, help="New output directory for provider-blind review files")
    args = parser.parse_args()
    try:
        intents = trial_intents(args.plan, args.as_of)[:args.limit]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.execute:
        print(f"Prepared {len(intents)} paired intents ({2 * len(intents)} planned requests) without network calls.")
        return 0
    if args.output is None:
        parser.error("--execute requires --output")
    local = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    keys = {}
    for provider in ("serper", "exa"):
        name = f"{provider.upper()}_API_KEY"
        if not (key := (os.getenv(name) or local.get(name) or "").strip()):
            parser.error(f"{name} is missing. No requests were sent.")
        keys[provider] = key
    try:
        return 0 if collect(intents, keys, args.output) else 1
    except OSError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
