"""Signal detectors: hiring (careers-page diff), funding/news (RSS + classification) and tech-stack changes."""
from __future__ import annotations

import asyncio
import hashlib
import re
import xml.etree.ElementTree as ET
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from sqlalchemy import select

from app import usage
from app.core.logger import logger
from app.db import engine
from app.db.models import TABLES
from app.watch.ports import FetchedPage, keyword_label, news_feed_url, ports

_events = TABLES["signal_events"]
_snaps = TABLES["watch_snapshots"]
_leads = TABLES["leads"]

KINDS = ("hiring", "funding", "tech")
MAX_DOMAINS_PER_SCAN = 40
_active_scans: set[str] = set()


class SourceUnavailable(Exception):
    pass


def domain_of(url: str) -> str:
    try:
        host = (urlparse(url if "//" in url else f"//{url}").hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _key(user_id: str, kind: str, domain: str) -> str:
    return f"{user_id}|{kind}|{domain}"


async def _load(user_id: str, kind: str, domain: str) -> dict | None:
    return await _snaps.get(snapshot_key=_key(user_id, kind, domain))


async def _save(user_id: str, kind: str, domain: str, data: dict) -> None:
    await _snaps.upsert({"snapshot_key": _key(user_id, kind, domain)}, {"state": data, "updated_at": datetime.utcnow()})


def evidence_url(url: str) -> str | None:
    try:
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not (parsed.username or parsed.password):
            return parsed._replace(fragment="").geturl()
    except ValueError:
        pass
    return None


async def _record(user_id: str, domain: str, kind: str, summary: str, details: dict, *,
                  source_url: str | None = None, source_kind: str | None = None) -> dict:
    ev = {"user_id": user_id, "domain": domain, "kind": kind, "summary": summary, "details": details,
          "detected_at": datetime.utcnow()}
    if source_url and (source_url := evidence_url(source_url)):
        ev.update(source_url=source_url, source_kind=source_kind, observed_at=datetime.now(UTC).isoformat())
    ev["_id"] = await _events.insert(ev)
    try:
        from app.integrations.webhooks import emit

        await emit(user_id, "signal.detected", {k: ev[k] for k in (
            "domain", "kind", "summary", "source_url", "source_kind", "observed_at",
        ) if k in ev})
    except Exception:  # noqa: BLE001
        pass
    return ev


# ------------------------------------------------------------------ hiring
def extract_roles(html: str) -> set[str]:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    out = set()
    for el in soup.find_all(["a", "h2", "h3", "h4", "li"]):
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if 4 <= len(text) <= 90 and len(text.split()) <= 12:
            out.add(text.lower())
    return out


_ATS_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"}


def _employer_source(url: str, domain: str) -> bool:
    host = domain_of(url)
    return bool(evidence_url(url) and (host == domain or host.endswith(f".{domain}") or host in _ATS_HOSTS))


async def _fetch_html(url: str) -> FetchedPage | None:
    result = await ports.pages.get_html(url)
    return FetchedPage(url, result) if isinstance(result, str) and result else result or None


async def _careers_page(domain: str, known_url: str | None) -> FetchedPage:
    if known_url and _employer_source(known_url, domain):
        page = await _fetch_html(known_url)
        if page and _employer_source(page.url, domain):
            return page
        raise SourceUnavailable
    homepage = await _fetch_html(f"https://{domain}")
    if homepage and (domain_of(homepage.url) == domain or domain_of(homepage.url).endswith(f".{domain}")):
        for link in BeautifulSoup(homepage.text, "html.parser").find_all("a", href=True):
            url = urljoin(homepage.url, link["href"])
            if _employer_source(url, domain) and re.search(r"\b(careers?|jobs?|job openings)\b", link.get_text(" "), re.I):
                page = await _fetch_html(url)
                if page and _employer_source(page.url, domain):
                    return page
                break
    page = await _fetch_html(f"https://{domain}/careers")
    if page and _employer_source(page.url, domain):
        return page
    raise SourceUnavailable


def _job_ids(page: FetchedPage) -> dict[str, str]:
    jobs = {}
    for link in BeautifulSoup(page.text, "html.parser").find_all("a"):
        title = " ".join(link.get_text(" ").lower().split())[:90]
        job_id = link.get("data-job-id")
        if not job_id and domain_of(page.url) in _ATS_HOSTS and link.get("href"):
            target = urlparse(urljoin(page.url, link["href"]))
            if target.hostname == domain_of(page.url):
                match = re.search(r"/(\d{4,}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})(?:/|$)", target.path, re.I)
                if match:
                    job_id = match[1]
        if title and job_id and len(job_id) <= 120:
            jobs[job_id] = title
    return jobs


async def _scan_hiring(user_id: str, domain: str) -> dict | None:
    prev = await _load(user_id, "hiring", domain)
    old = prev["state"] if prev else {}
    page = await _careers_page(domain, old.get("source_url"))
    jobs = _job_ids(page)
    roles = set(jobs.values()) if jobs else extract_roles(page.text)
    if not roles:
        raise SourceUnavailable
    added_ids = set(jobs) - set(old.get("jobs") or {})
    using_ids = bool(jobs and old.get("jobs") and old.get("source_url") == page.url)
    if using_ids:
        added = [jobs[job_id] for job_id in sorted(added_ids)]
    else:
        added = sorted(roles - set(old.get("roles") or ()))
    result = None
    if prev and added and (using_ids or len(added) <= max(15, int(len(old["roles"]) * 0.8))):
        detail = {"added": added[:5], "count": len(added)}
        if using_ids:
            detail["external_job_ids"] = sorted(added_ids)[:5]
        result = await _record(user_id, domain, "hiring", f"{len(added)} new careers-page item(s): {', '.join(added[:3])}",
                               detail, source_url=page.url, source_kind="employer_careers")
    await _save(user_id, "hiring", domain, {"roles": sorted(roles), "jobs": jobs, "source_url": page.url})
    return result


async def scan_hiring(user_id: str, domain: str) -> dict | None:
    try:
        return await _scan_hiring(user_id, domain)
    except SourceUnavailable:
        return None


# ------------------------------------------------------------------ funding / news
def parse_feed(xml_text: str) -> list[dict]:
    return _parse_feed(xml_text) or []


def _parse_feed(xml_text: str) -> list[dict] | None:
    if re.search(r"<!(DOCTYPE|ENTITY)", xml_text or "", re.I):
        return None  # never parse feeds that declare entities
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    if root.tag != "rss" or root.find("channel") is None:
        return None
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if title and evidence_url(link):
            items.append({"title": title, "link": link, "published": (it.findtext("pubDate") or "").strip()})
    return items[:15]


async def set_news_preference(user_id: str, enabled: bool) -> None:
    await _save(user_id, "preferences", "", {"ai_news_enabled": enabled})


async def _ai_news_enabled(user_id: str) -> bool:
    preferences = await _load(user_id, "preferences", "")
    return bool(preferences and preferences["state"].get("ai_news_enabled"))


async def _scan_news(user_id: str, domain: str, company: str) -> list[dict]:
    xml_text = await ports.feeds.get_xml(news_feed_url(company or domain))
    items = _parse_feed(xml_text) if xml_text else None
    if items is None:
        raise SourceUnavailable
    prev = await _load(user_id, "news", domain)
    seen = prev["state"]["seen"] if prev else []
    by_id = {hashlib.sha1(item["link"].encode()).hexdigest()[:16]: item for item in items}
    fresh = [item for key, item in by_id.items() if key not in seen]
    out = []
    if prev and fresh:
        if not await _ai_news_enabled(user_id):
            labels = [keyword_label(item["title"]) for item in fresh]
        else:
            async with usage.tracked(user_id):
                labels = await ports.classifier.classify(company or domain, fresh)
        if len(labels) != len(fresh):
            raise SourceUnavailable
        for item, label in zip(fresh, labels, strict=True):
            if label in ("funding", "acquisition", "launch", "layoffs"):
                kind = "funding" if label in ("funding", "acquisition") else "news"
                out.append(await _record(user_id, domain, kind, item["title"],
                                         {"label": label, "link": item["link"], "published": item["published"]},
                                         source_url=item["link"], source_kind="news_report"))
    await _save(user_id, "news", domain, {"seen": list(dict.fromkeys([*seen, *by_id]))[-200:]})
    return out


async def scan_news(user_id: str, domain: str, company: str) -> list[dict]:
    try:
        return await _scan_news(user_id, domain, company)
    except SourceUnavailable:
        return []


# ------------------------------------------------------------------ tech
async def _scan_tech(user_id: str, domain: str) -> dict | None:
    source_url = f"https://{domain}"
    stack = sorted(set(await ports.tech.detect(source_url)))
    if not stack:
        raise SourceUnavailable
    prev = await _load(user_id, "tech", domain)
    await _save(user_id, "tech", domain, {"stack": stack})
    if prev is None:
        return None
    old = set(prev["state"]["stack"])
    added, removed = sorted(set(stack) - old), sorted(old - set(stack))
    if not added and not removed:
        return None
    parts = ([f"adopted {', '.join(added[:4])}"] if added else []) + ([f"dropped {', '.join(removed[:4])}"] if removed else [])
    return await _record(user_id, domain, "tech", "Tech stack: " + "; ".join(parts), {"added": added, "removed": removed},
                         source_url=source_url, source_kind="company_site")


async def scan_tech(user_id: str, domain: str) -> dict | None:
    try:
        return await _scan_tech(user_id, domain)
    except SourceUnavailable:
        return None


# ------------------------------------------------------------------ orchestration
async def user_domains(user_id: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    model = _leads.model
    cursor = ""
    while rows := await _leads.find(model.user_id == user_id, model.id > cursor, order_by=model.id, limit=500):
        for lead in rows:
            if lead.get("rejected_at") or lead.get("qualification_status") in ("needs_review", "excluded"):
                continue
            domain = domain_of(lead.get("url") or "")
            if domain:
                out.setdefault(domain, {"company": lead.get("title") or domain, "lead_ids": []})
                out[domain]["lead_ids"].append(lead["_id"])
        cursor = rows[-1]["_id"]
    return out


async def scan_user(user_id: str, kinds: tuple[str, ...] = KINDS) -> dict:
    from app.services.connections import owner_scope

    if user_id in _active_scans:
        return {"hiring": 0, "funding": 0, "tech": 0, "news": 0, "domains": 0, "scan": await scan_status(user_id)}
    _active_scans.add(user_id)
    try:
        async with owner_scope(user_id), usage.tracked(user_id):
            return await _scan_user(user_id, kinds)
    finally:
        _active_scans.discard(user_id)


async def scan_status(user_id: str) -> dict:
    saved = await _load(user_id, "scan", "")
    state = saved["state"] if saved else {}
    if state.get("status") == "running" and user_id not in _active_scans:
        state = {**state, "status": "interrupted", "error": "The last scan was interrupted"}
    return {"status": "not_run", "last_attempt_at": None, "last_success_at": None, "scanned_domains": 0,
            "attempted_domains": 0, "error": None, **state, "domain_limit": MAX_DOMAINS_PER_SCAN,
            "ai_news_enabled": await _ai_news_enabled(user_id)}


async def _scan_user(user_id: str, kinds: tuple[str, ...] = KINDS) -> dict:
    previous = await scan_status(user_id)
    state = {"last_attempt_at": datetime.now(UTC).isoformat(), "last_success_at": previous["last_success_at"],
             "scanned_domains": 0, "attempted_domains": 0, "status": "running", "error": None}
    await _save(user_id, "scan", "", state)
    found = {"hiring": 0, "funding": 0, "tech": 0, "news": 0, "domains": 0}
    failures = 0
    try:
        domains = await user_domains(user_id)
        state["eligible_domains"] = len(domains)
        rotation = await _load(user_id, "rotation", "")
        ordered = sorted(domains)
        start = bisect_right(ordered, rotation["state"]["cursor"]) if rotation else 0
        for domain in (ordered[start:] + ordered[:start])[:MAX_DOMAINS_PER_SCAN]:
            info = domains[domain]
            found["domains"] += 1
            checks = {
                "hiring": (_scan_hiring, (user_id, domain)),
                "funding": (_scan_news, (user_id, domain, info["company"])),
                "tech": (_scan_tech, (user_id, domain)),
            }
            scanned = False
            for kind, (detector, args) in checks.items():
                if kind not in kinds:
                    continue
                try:
                    result = await detector(*args)
                except SourceUnavailable:
                    failures += 1
                    continue
                except Exception as exc:  # noqa: BLE001 - other sources can still supply evidence
                    failures += 1
                    logger.warning("Watch %s source check failed (%s)", kind, type(exc).__name__)
                    continue
                scanned = True
                for event in result if isinstance(result, list) else [result]:
                    if event:
                        found[event["kind"]] += 1
            state["scanned_domains"] += int(scanned)
            await _save(user_id, "rotation", "", {"cursor": domain})
    except asyncio.CancelledError:
        await _save(user_id, "scan", "", {**state, "attempted_domains": found["domains"], "status": "interrupted",
                                         "error": "The last scan was interrupted"})
        raise
    except Exception as exc:  # noqa: BLE001 - persist safe status if lead loading fails
        logger.warning("Watch scan could not run (%s)", type(exc).__name__)
        failures += 1
    state["attempted_domains"] = found["domains"]
    if failures:
        state.update(status="partial" if state["scanned_domains"] else "failed", error="Some signal sources were unavailable")
    else:
        state.update(status="succeeded", last_success_at=datetime.now(UTC).isoformat())
    await _save(user_id, "scan", "", state)
    found["scan"] = await scan_status(user_id)
    return found


async def scan_all_users() -> int:
    async with engine.read_session() as session:
        ids = list((await session.scalars(select(_leads.model.user_id).distinct().where(
            _leads.model.user_id.is_not(None),
        ))).all())
    for uid in ids:
        try:
            await scan_user(uid)
        except Exception as error:
            logger.warning("Watch scan failed (%s)", type(error).__name__)
    return len(ids)


async def recent_signals(user_id: str, domain: str | None = None, kind: str | None = None, days: int = 60,
                         limit: int = 100) -> list[dict]:
    since = datetime.utcnow() - timedelta(days=days)
    where = [_events.model.user_id == user_id, _events.model.detected_at >= since]
    if domain:
        where.append(_events.model.domain == domain)
    if kind:
        where.append(_events.model.kind == kind)
    return await _events.find(*where, order_by=_events.model.detected_at.desc(), limit=limit)
