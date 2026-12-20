"""
Shared utility functions used across the application.

Consolidates helpers for URL handling, text processing, and data manipulation
that were previously duplicated across service and DB modules.
"""

import re
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse


def normalize_url(url: str) -> str:
    """Keep explicit HTTP(S) and default bare or protocol-relative websites to HTTPS."""
    raw = (url or "").strip()
    if not raw or "\\" in raw or any(c.isspace() for c in raw):
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    elif not re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.I):
        raw = "https://" + raw
    try:
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            return ""
        if parsed.netloc.endswith(":") or parsed.port == 0:
            return ""
    except ValueError:
        return ""
    return parsed.geturl()


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


def domain_slug(url: str) -> str:
    """Convert a URL into a filesystem-safe slug based on the domain."""
    domain = urlparse(normalize_url(url)).netloc.replace("www.", "")
    return re.sub(r"[^a-zA-Z0-9]+", "_", domain).strip("_") or "unknown"


def extract_canonical_domain(url: str) -> str:
    """Extract the bare domain from a URL, stripping www/scheme/path/port."""
    if not url:
        return ""
    return canonical_host(url)


def canonical_host(url: str) -> str:
    """
    Canonicalize a URL to a host key for identity matching.

    Different paths on the same host (/, /about, /contact) resolve to the same key.
    Handles edge cases: missing scheme, www prefix, credentials, port numbers.
    """
    if not url:
        return ""

    candidate = url.strip()
    if not re.match(r"^(?:https?:)?//", candidate, re.I):
        candidate = "//" + candidate
    try:
        return (urlparse(candidate).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def canonical_website(url: str) -> str:
    """Keep the actual website origin for fetching. Only identity matching strips www and ports."""
    parsed = urlparse(normalize_url(url))
    return f"{parsed.scheme}://{parsed.netloc.lower()}" if parsed.hostname else ""


def clean_company_name(name: str) -> str:
    """Strip common corporate suffixes (Inc, Ltd, LLC, etc.) for cleaner search queries."""
    if not name:
        return ""
    suffixes = [
        r"\bpvt\b\.?", r"\bltd\b\.?", r"\binc\b\.?",
        r"\bllc\b\.?", r"\bco\b\.?", r"\bcorp\b(oration)?\.?"
    ]
    cleaned = re.sub(r"(?:\s+|,\s*)(?:private\s+limited|limited|incorporated)\.?$", "", name.strip(), flags=re.I)
    for suff in suffixes:
        cleaned = re.sub(suff, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip(",. \"'")


def extract_seller_name(icp_text: str) -> str:
    """
    Extract the seller's product/company name from ICP text by scanning for
    labelled fields such as 'Product Name: <value>' or 'Company Name: <value>'.

    Returns the extracted name lowercased, or empty string if not found.
    """
    if not icp_text:
        return ""
    m = re.search(
        r'(?:product|company|tool|service|our\s+product|our\s+company)\s+name\s*[:\-]\s*(.+)',
        icp_text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip().lower()
    m2 = re.search(
        r'(?:our\s+product|seller|vendor|client\s+name|product)\s*[:\-]\s*(.+)',
        icp_text,
        re.IGNORECASE,
    )
    if m2:
        return m2.group(1).strip().lower()
    return ""


def normalize_urls_list(raw: str) -> List[str]:
    """Split a comma/newline-separated string of URLs and prepend scheme if missing."""
    urls = []
    for token in raw.replace(",", "\n").split("\n"):
        if url := normalize_url(token):
            urls.append(url)
    return urls


def deduplicate_list_case_insensitive(items: list) -> list:
    """Deduplicate a list of strings case-insensitively, preserving original casing."""
    seen: set[str] = set()
    unique: list = []
    for item in items:
        if item and str(item).strip():
            clean = str(item).strip()
            normalized = clean.lower()
            if normalized not in seen:
                seen.add(normalized)
                unique.append(clean)
    return unique


def parse_employee_range(text: str) -> Optional[tuple[int, int]]:
    """Parse employee count strings like '50-200', '500+', or 'up to 100'."""
    if not text:
        return None
    m = re.search(r"(\d[\d,]*)\s*[-–]\s*(\d[\d,]*)", text)
    if m:
        return (int(m.group(1).replace(",", "")), int(m.group(2).replace(",", "")))
    m = re.search(r"(\d[\d,]*)\s*\+", text)
    if m:
        return (int(m.group(1).replace(",", "")), 10_000_000)
    m = re.search(r"(?:up\s+to|under|less\s+than)\s+(\d[\d,]*)", text, re.IGNORECASE)
    if m:
        return (1, int(m.group(1).replace(",", "")))
    return None


def ranges_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Check if two numeric ranges overlap."""
    return a[0] <= b[1] and b[0] <= a[1]
