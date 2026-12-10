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
_ADDITIONAL_COUNTRIES = {
    "US": {"united states", "united states of america", "usa", "us"},
    "AU": {"australia"},
    "NZ": {"new zealand"},
    "BR": {"brazil"},
    "MX": {"mexico"},
    "JP": {"japan"},
    "CN": {"china"},
    "SG": {"singapore"},
    "AE": {"united arab emirates", "uae"},
    "ZA": {"south africa"},
}


def _qualification_region(location: str) -> str | None:
    from app.compliance.region import infer_region

    region = infer_region(None, location=location)["region"]
    if region:
        return region
    components = {part.strip().casefold().rstrip(".") for part in re.split(r"[,;\n]", location)}
    return next((code for code, names in _ADDITIONAL_COUNTRIES.items() if names & components), None)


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
    disposition = item.get("qualification_status")
    if disposition:
        return disposition == "accepted"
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


def required_criterion_reason(item: dict, dimensions: dict) -> tuple[str, str] | None:
    """Use observed values for criteria. An unconfirmed criterion requires review."""
    unknown = None
    for field in ("location", "industry"):
        wanted = dimensions.get(f"required_{field}")
        if not wanted:
            continue
        value = item.get(field)
        evidence = (item.get("provenance") or {}).get(field) or {}
        if not value or evidence.get("evidence_status") != "observed":
            unknown = unknown or ("needs_review", f"required_{field}_unconfirmed")
            continue
        actual_tokens = " ".join(re.findall(r"\w+", value.casefold()))
        wanted_tokens = " ".join(re.findall(r"\w+", wanted.casefold()))
        if f" {wanted_tokens} " in f" {actual_tokens} ":
            continue
        if field == "location":
            actual_region = _qualification_region(value)
            wanted_region = _qualification_region(wanted)
            if actual_region and wanted_region and actual_region != wanted_region:
                return "excluded", "required_location_mismatch"
            # A single office does not rule out another office in a city or state.
            unknown = unknown or ("needs_review", "required_location_unconfirmed")
        else:
            unknown = unknown or ("needs_review", "required_industry_unconfirmed")
    return unknown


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
