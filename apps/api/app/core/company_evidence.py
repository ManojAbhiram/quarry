"""Deterministic checks for claims about the company itself."""

import re

from app.core.utils import canonical_host, clean_company_name


def words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def names_match(left: str, right: str) -> bool:
    def key(name: str) -> str:
        short = re.sub(r"\b(?:limited|private|incorporated)\b", "", clean_company_name(name), flags=re.I)
        return words(short).replace(" ", "")

    return bool(key(left)) and key(left) == key(right)


def site_identity(source: dict) -> str | None:
    """A first-party name from metadata, or a title segment matching the host."""
    structured = source.get("structured") or {}
    name = structured.get("company_name")
    if isinstance(name, str) and name.strip() and len(name) <= 160:
        return name.strip()
    host = canonical_host(source.get("url") or "").split(".")[0]
    for segment in re.split(r"\s+[–—-]\s+|[|:]", structured.get("page_title") or ""):
        if 1 < len(segment.strip()) <= 100 and names_match(segment, host):
            return segment.strip()
    return None


def supports_identity(name: str, source: dict, excerpt: str) -> bool:
    """Do not promote customers or partners named in a passage to site owner."""
    known = site_identity(source)
    if known:
        return names_match(known, name)
    brand = words(clean_company_name(name)).replace(" ", "")
    host = words(canonical_host(source["url"]).split(".")[0]).replace(" ", "")
    if brand and host and (brand == host or (len(host) >= 4 and brand.startswith(host))):
        return True
    company = re.escape(words(name))
    return bool(company and re.search(
        rf"\b(?:we are|welcome to|about|our company is) {company}\b", words(excerpt)
    ))


_ACTIVITY = {
    "manufacturer": (r"manufactur(?:e|es)|produc(?:e|es)|fabricat(?:e|es)|assembl(?:e|es)", "manufacturer"),
    "supplier": (r"suppl(?:y|ies)|distribut(?:e|es)|wholesale[sd]?", "supplier|distributor|wholesaler"),
}


def activity_evidence(activity: str, name: str, text: str) -> str | None:
    """Return only a short, direct self-description. Customers' activities do not count."""
    if activity not in _ACTIVITY or not name:
        return None
    verbs, nouns = _ACTIVITY[activity]
    company = re.escape(words(clean_company_name(name)))
    subject = rf"(?:we|our company|{company})"
    claim = re.compile(
        rf"\b{subject} (?:(?:design[s]? and |also |directly )?(?:{verbs})\b|"
        rf"(?:are|is) (?:an? |the )?(?:\w+ ){{0,4}}(?:{nouns})s?\b)"
    )
    for sentence in re.split(r"(?<=[.!?])\s+|[\n;]", text):
        sentence = sentence.strip()
        if not sentence or len(sentence) > 350 or "[redacted]" in sentence:
            continue
        normalized = words(sentence)
        match = claim.search(normalized)
        if match and not re.search(
            r"\b(?:not|no|never|formerly|previously|if|whether|customers?|clients?|partners?|"
            r"searching|looking|seeking|for|supporting|serving|to|of)\b", normalized[:match.end()]
        ):
            return sentence
    return None


def supports_current_employer(company: str, title: str, headline: str, snippet: str) -> bool:
    """Require a direct role–employer link in the original result, independent of model text."""
    employer, role = re.escape(words(company)), re.escape(words(title))
    if not employer or not role:
        return False
    # A stale headline can still look current after a profile snippet records a departure.
    evidence = words(f"{headline} {snippet}".replace("@", " at "))
    job = rf"{role} (?:(?:at|for|with|of) )?{employer}"
    if re.search(rf"\b(?:(?:former|ex|previously|was) {job}|(?:previously at|was at|left) {employer})\b", evidence):
        return False
    for part in re.split(r"[\n;•]|(?<=[.!?])\s+", snippet):
        if (re.search(r"\b(?:19|20)\d{2}\s*[-–—]\s*(?:19|20)\d{2}\b", part)
                and re.search(rf"\b{job}\b", words(part.replace("@", " at ")))):
            return False
    # Preserve short fields so a role and employer in unrelated job descriptions cannot join.
    for part in re.split(r"[\n;•]|(?<=[.!?])\s+", f"{headline}\n{snippet}"):
        normalized = words(part.replace("@", " at "))
        if re.search(r"\b(?:former|formerly|ex|previously|past|left|was|until|alumni|alumnus)\b", normalized):
            continue
        if re.search(r"\b(?:19|20)\d{2}\s*[-–—]\s*(?:19|20)\d{2}\b", part):
            continue
        if re.search(rf"\b(?:{role} (?:(?:at|for|with|of) )?{employer}|{employer} {role})\b", normalized):
            return True
    return False
