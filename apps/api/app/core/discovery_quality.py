"""Evidence checks shared by discovery and saved request results."""

import re
from urllib.parse import unquote, urlsplit

from app.core.utils import canonical_host

_PUBLICATION_DOMAINS = {
    "arxiv.org", "doi.org", "researchgate.net", "semanticscholar.org",
    "sciencedirect.com", "springer.com", "ieee.org", "acm.org", "wiley.com",
    "mdpi.com", "frontiersin.org", "ijecs.in", "wjaets.com",
}
_CONTENT_PATH = re.compile(
    r"/(?:blog|blogs|news|articles?|journal|journals|papers?|white-?papers?|"
    r"courses?|certifications?|training|academics|admissions|encyclopedia)(?:/|$)"
    r"|/article/view/|\.(?:pdf|docx?|pptx?)$",
    re.I,
)
_LEADERSHIP = re.compile(
    r"\b(?:chief|c[a-z]{1,2}o|founder|owner|president|vp|director|head of|general manager|"
    r"managing partner|principal|team lead|engineering lead|technical lead)\b",
    re.I,
)


def is_non_company_page(url: str) -> bool:
    value = str(url or "").strip()
    if not value:
        return False
    try:
        parsed = urlsplit(value if "://" in value else f"https://{value}")
        host = parsed.hostname or ""
    except ValueError:
        return True
    return (
        parsed.scheme not in {"http", "https"}
        or any(host == domain or host.endswith(f".{domain}") for domain in _PUBLICATION_DOMAINS)
        or bool(_CONTENT_PATH.search(unquote(parsed.path).rstrip("/")))
    )


def match_score(item: dict) -> float:
    try:
        return float(str(item.get("match_score") or 0).split("/")[0])
    except (TypeError, ValueError):
        return 0


def is_qualified_company(item: dict) -> bool:
    name = str(item.get("company_name") or item.get("title") or "").strip()
    url = item.get("website") or item.get("url") or item.get("source_url") or ""
    origin = item.get("page_url") or item.get("source_url") or (
        (item.get("provenance") or {}).get("company_name") or {}
    ).get("source_url")
    if is_non_company_page(url) or is_non_company_page(origin):
        return False
    if item.get("enrichment_failed"):
        return True
    return bool(name and name.lower() not in {"null", "none", "unknown"} and canonical_host(url)
                and 55 <= match_score(item) <= 100)


def is_named_contact(contact: dict) -> bool:
    name = str(contact.get("name") or "").strip().casefold()
    return bool(
        name
        and name not in {"primary contact", "default contact", "general contact", "unknown", "null", "none", "n/a"}
        and not contact.get("is_fallback")
    )


def is_decision_maker_title(title: str, target_roles: list[str]) -> bool:
    title = str(title or "").strip()
    if _LEADERSHIP.search(title):
        return True
    return any(role and re.search(rf"(?<!\w){re.escape(role)}(?!\w)", title, re.I) for role in target_roles)
