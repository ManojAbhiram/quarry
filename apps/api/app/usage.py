"""Estimates and durable provider-call reservations for research runs."""
from __future__ import annotations

import math
import os
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Mapping

from sqlalchemy import func, select

from app.core.config import settings
from app.core.logger import logger
from app.db import engine as _engine
from app.db.models import TABLES
from app.db.models_trust import UsageEvent

SERPER_USD_PER_CALL = float(os.getenv("SERPER_USD_PER_CALL", "0.001"))
LLM_USD_PER_CALL = float(os.getenv("LLM_USD_PER_CALL", "0.002"))

_events = TABLES["usage_events"]
_MONTHLY_KIND = "monthly_budget"


class BudgetExceeded(RuntimeError):
    """The active research scope cannot start another provider call."""


def limits() -> dict[str, int]:
    return {
        "serper": settings.MAX_SEARCH_CALLS_PER_RUN,
        "llm": settings.MAX_LLM_CALLS_PER_RUN,
        "estimated_input_tokens": settings.MAX_ESTIMATED_INPUT_TOKENS_PER_RUN,
        "seconds": settings.MAX_RUN_SECONDS,
        "candidates": settings.MAX_LEADS_TO_PROCESS,
    }


def cost_of(serper_calls: int, llm_calls: int) -> float:
    return round(serper_calls * SERPER_USD_PER_CALL + llm_calls * LLM_USD_PER_CALL, 4)


# ── estimate ────────────────────────────────────────────────────────────────

def icp_size(icp_dimensions: Mapping[str, Any] | None) -> int:
    """How many distinct ICP criteria were given: non-empty lines across all dimensions."""
    total = 0
    for dim in (icp_dimensions or {}).values():
        text = dim.get("value") if isinstance(dim, Mapping) else dim
        total += sum(1 for line in str(text or "").splitlines() if line.strip(" \t-*•"))
    return total


def estimate_run(num_leads: int, icp_dimensions: Mapping[str, Any] | None = None) -> dict:
    """A launch estimate from the number of leads wanted and the size of the ICP.

    Assumptions (shown to the user): a richer ICP means more search queries; about 3 candidate pages are scraped per
    lead wanted (many are filtered out); each enriched lead costs about 9 searches (firmographics, funding and job
    signals, decision-maker lookup, posts) and 5 LLM calls. `low`/`high` bracket the typical figure.
    """
    n = max(1, int(10 if num_leads is None else num_leads))
    size = icp_size(icp_dimensions)
    queries = min(20, max(6, 6 + size // 2))
    candidates = n * 3
    search = queries + n * 9
    llm = 2 + math.ceil(candidates / 20) + candidates + n * 5
    typical = cost_of(search, llm)
    return {
        "num_leads": n,
        "icp_size": size,
        "search_calls": search,
        "llm_calls": llm,
        "limits": limits(),
        "cost_usd": {"low": round(typical * 0.6, 3), "typical": round(typical, 3), "high": round(typical * 1.5, 3)},
        "assumptions": [
            f"{queries} search queries, from {size} ICP criteria",
            f"about {candidates} candidate pages scraped for {n} leads wanted",
            "about 9 searches and 5 language-model calls per enriched lead",
            f"prices: ${SERPER_USD_PER_CALL:g} per search, ${LLM_USD_PER_CALL:g} per model call (estimates)",
        ],
    }


def estimate_direct(num_companies: int) -> dict:
    """Direct-companies flow: no discovery, just decision-maker lookups (about 4 searches and 2 model calls each)."""
    n = max(1, int(num_companies or 1))
    search, llm = n * 4, n * 2
    typical = cost_of(search, llm)
    return {
        "num_leads": n, "icp_size": 0, "search_calls": search, "llm_calls": llm,
        "limits": limits(),
        "cost_usd": {"low": round(typical * 0.6, 3), "typical": round(typical, 3), "high": round(typical * 1.5, 3)},
        "assumptions": [f"{n} companies, about 4 searches and 2 model calls each"],
    }


# ── metering ────────────────────────────────────────────────────────────────

@dataclass
class _Tracker:
    user_id: str
    request_id: str | None
    event_id: str | None = None
    call_limits: dict[str, int] = field(default_factory=limits)
    started_at: datetime | None = None
    denied_stage: str | None = None
    counts: dict[str, int] = field(default_factory=lambda: {"serper": 0, "llm": 0})


_tracker: ContextVar[_Tracker | None] = ContextVar("usage_tracker", default=None)
_stage: ContextVar[str] = ContextVar("usage_stage", default="research")


@contextmanager
def stage(name: str):
    token = _stage.set(name)
    try:
        yield
    finally:
        _stage.reset(token)


def remaining_seconds() -> float | None:
    tracker = _tracker.get()
    if tracker is None or tracker.started_at is None:
        return None
    elapsed = (datetime.utcnow() - tracker.started_at).total_seconds()
    return max(0.0, tracker.call_limits["seconds"] - elapsed)


def current_request_id() -> str | None:
    tracker = _tracker.get()
    return tracker.request_id if tracker else None


def budget_exhausted() -> bool:
    tracker = _tracker.get()
    return tracker is not None and (tracker.denied_stage is not None or remaining_seconds() == 0)


def _deny_reservation(tracker: _Tracker, message: str) -> None:
    if tracker.denied_stage is None:
        tracker.denied_stage = _stage.get()
    raise BudgetExceeded(message)


def count(kind: str, n: int = 1) -> None:
    """Add to the active run's counters (kind: 'serper' | 'llm'). No-op outside a tracked run."""
    t = _tracker.get()
    if t is not None:
        t.counts[kind] = t.counts.get(kind, 0) + n


async def begin_run(user_id: str, request_id: str, estimate: dict | None = None) -> None:
    """Record a launch up front, at its estimated cost, so in-flight runs appear in the summary."""
    est = estimate or {}
    async with _engine.session() as session, session.begin():
        match = {"user_id": str(user_id), "kind": "run", "request_id": request_id}
        if await _events.get(session=session, **match) is None:
            await _events.insert({
                **match, "serper_calls": est.get("search_calls", 0), "llm_calls": est.get("llm_calls", 0),
                "cost_usd": (est.get("cost_usd") or {}).get("typical", 0.0),
                "estimated": True, "created_at": datetime.utcnow(),
            }, session=session)


async def _event(session, tracker: _Tracker, now: datetime) -> UsageEvent:
    if tracker.event_id:
        row = await session.get(UsageEvent, tracker.event_id)
        if row is None:
            raise BudgetExceeded("This research run was removed.")
        return row
    if tracker.request_id:
        row = await session.scalar(select(UsageEvent).where(
            UsageEvent.user_id == tracker.user_id, UsageEvent.kind == "run", UsageEvent.request_id == tracker.request_id,
        ).limit(1))
        if row is not None:
            tracker.event_id = row.id
            return row
    identifier = await _events.insert({
        "user_id": tracker.user_id, "request_id": tracker.request_id,
        "kind": "run" if tracker.request_id else "other", "created_at": now,
    }, session=session)
    await session.flush()
    return await session.get(UsageEvent, identifier)


def _monthly_limits() -> dict[str, int]:
    return {"serper": settings.MAX_MONTHLY_SEARCH_CALLS_PER_USER, "llm": settings.MAX_MONTHLY_LLM_CALLS_PER_USER}


def _meter(data: dict, provider: str, field: str, amount: int, model: str | None = None) -> dict:
    providers = dict(data.get("providers") or {})
    totals = dict(providers.get(provider) or {})
    totals[field] = totals.get(field, 0) + amount
    if model:
        models = dict(totals.get("models") or {})
        counts = dict(models.get(model) or {})
        counts[field] = counts.get(field, 0) + amount
        totals["models"] = {**models, model: counts}
    stages = dict(totals.get("stages") or {})
    name = _stage.get()
    breakdown = dict(stages.get(name) or {})
    breakdown[field] = breakdown.get(field, 0) + amount
    totals["stages"] = {**stages, name: breakdown}
    return {**data, "providers": {**providers, provider: totals}}


def _apply_attempts(row: UsageEvent, data: dict, attempts: dict) -> None:
    search, llm = attempts.get("serper", 0), attempts.get("llm", 0)
    row.cost_usd = cost_of(search, llm)
    row.data = {**data, "attempts": attempts, "serper_calls": search, "llm_calls": llm,
                "estimated": False, "cost_is_estimate": True}


async def reserve(kind: str, *, provider: str | None = None, model: str | None = None,
                  estimated_input_tokens: int = 0) -> None:
    """Durably reserve one attempt before a transport call. SQLite serializes competing reservations."""
    tracker = _tracker.get()
    if tracker is None:
        return
    now = datetime.utcnow()
    async with _engine.session() as session, session.begin():
        row = await _event(session, tracker, now)
        data = row.data or {}
        tracker.started_at = data.get("started_at") or now
        if (now - tracker.started_at).total_seconds() >= tracker.call_limits["seconds"]:
            _deny_reservation(tracker, "The research time limit was reached.")
        attempts = dict(data.get("attempts") or {})
        if attempts.get(kind, 0) >= tracker.call_limits[kind]:
            _deny_reservation(tracker, f"The run's {'search' if kind == 'serper' else 'AI'} call limit was reached.")
        estimated_tokens = int(data.get("estimated_input_tokens") or 0) + max(0, estimated_input_tokens)
        if estimated_tokens > tracker.call_limits["estimated_input_tokens"]:
            _deny_reservation(tracker, "The run's estimated AI input-token limit was reached.")
        month = _month_start(now)
        period = await session.scalar(select(UsageEvent).where(
            UsageEvent.user_id == tracker.user_id, UsageEvent.kind == _MONTHLY_KIND, UsageEvent.created_at == month,
        ).limit(1))
        monthly = dict((period.data or {}).get("attempts") or {}) if period else {}
        cap = _monthly_limits()[kind]
        if cap and monthly.get(kind, 0) >= cap:
            _deny_reservation(tracker, f"The monthly {'search' if kind == 'serper' else 'AI'} call limit was reached.")
        monthly[kind] = monthly.get(kind, 0) + 1
        if period:
            period.data = {"attempts": monthly}
        else:
            await _events.insert({
                "user_id": tracker.user_id, "kind": _MONTHLY_KIND, "created_at": month, "attempts": monthly,
            }, session=session)
        attempts[kind] = attempts.get(kind, 0) + 1
        measured = _meter(
            {**data, "started_at": tracker.started_at, "estimated_input_tokens": estimated_tokens},
            provider or kind, "attempted", 1, model,
        )
        _apply_attempts(row, measured, attempts)
    tracker.event_id = row.id


async def _record(kind: str, measurements: dict[str, int], *, provider: str | None = None,
                  model: str | None = None) -> None:
    tracker = _tracker.get()
    if tracker is None or tracker.event_id is None:
        return
    try:
        async with _engine.session() as session, session.begin():
            row = await session.get(UsageEvent, tracker.event_id)
            if row is not None:
                data = row.data or {}
                for name, value in measurements.items():
                    data = _meter(data, provider or kind, name, value, model)
                row.data = data
    except Exception:  # noqa: BLE001 - accounting after provider success must not turn a result into a retry
        logger.warning("Could not update provider usage for request %s", tracker.request_id)


async def record_success(kind: str, *, provider: str | None = None, model: str | None = None, input_tokens: int | None = None,
                         output_tokens: int | None = None) -> None:
    values = {"succeeded": 1}
    if isinstance(input_tokens, int) and input_tokens >= 0:
        values["input_tokens"] = input_tokens
    if isinstance(output_tokens, int) and output_tokens >= 0:
        values["output_tokens"] = output_tokens
    await _record(kind, values, provider=provider, model=model)


async def record_cache_hit() -> None:
    await _record("serper", {"cached": 1})


async def _finish(tracker: _Tracker) -> None:
    if tracker.event_id is None and not any(tracker.counts.values()):
        return
    now = datetime.utcnow()
    async with _engine.session() as session, session.begin():
        row = await _event(session, tracker, now)
        data = row.data or {}
        if any(tracker.counts.values()):
            attempts = {kind: int((data.get("attempts") or {}).get(kind, 0)) + value
                        for kind, value in tracker.counts.items()}
            _apply_attempts(row, {**data, "finished_at": now}, attempts)
        else:
            row.data = {**data, "finished_at": now}


@asynccontextmanager
async def tracked(user_id: str, request_id: str | None = None, *, event_id: str | None = None,
                  call_limits: dict[str, int] | None = None):
    """Count calls made inside the block against `user_id`. Nested use joins the outer run."""
    outer = _tracker.get()
    if outer is not None and outer.user_id == str(user_id):
        yield
        return
    from app.services.serper import search_session

    t = _Tracker(str(user_id), request_id, event_id=event_id, call_limits={**limits(), **(call_limits or {})})
    token = _tracker.set(t)
    try:
        async with search_session(retry=t.call_limits["serper"] > 1):
            yield
    finally:
        _tracker.reset(token)
        try:
            await _finish(t)
        except Exception:  # noqa: BLE001 - metering must never fail a run after completion
            logger.warning("Could not record usage for request %s", request_id)


async def reserve_sample(user_id: str, daily_limit: int) -> str:
    now = datetime.utcnow()
    async with _engine.session() as session, session.begin():
        used = await session.scalar(select(func.count()).select_from(UsageEvent).where(
            UsageEvent.user_id == str(user_id), UsageEvent.kind == "sample", UsageEvent.created_at >= now - timedelta(days=1),
        ))
        if used >= daily_limit:
            raise BudgetExceeded("Sample limit reached for today. Try again tomorrow.")
        return await _events.insert({
            "user_id": str(user_id), "kind": "sample", "created_at": now, "serper_calls": 0, "llm_calls": 0,
            "cost_usd": 0.0, "estimated": False, "cost_is_estimate": True,
        }, session=session)


async def sample_usage(user_id: str, identifier: str) -> dict:
    row = await _events.get(_id=identifier, user_id=str(user_id), kind="sample")
    return row or {}


# ── summary ───────────────────────────────────────────────────────

def _month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.utcnow()
    return datetime(now.year, now.month, 1)


def _next_month(start: datetime) -> datetime:
    return datetime(start.year + (start.month == 12), start.month % 12 + 1, 1)


async def get_summary(user_id: str, now: datetime | None = None) -> dict:
    start = _month_start(now)
    rows = await _events.find(UsageEvent.user_id == str(user_id), UsageEvent.created_at >= start)
    month = next((r for r in rows if r.get("kind") == _MONTHLY_KIND and r.get("created_at") == start), {})
    rows = [r for r in rows if r.get("kind") != _MONTHLY_KIND]
    runs = [r for r in rows if r.get("kind") == "run"]
    monthly_limits = _monthly_limits()
    remaining = {kind: max(0, cap - (month.get("attempts") or {}).get(kind, 0)) if cap else None
                 for kind, cap in monthly_limits.items()}
    cost = round(sum(float(r.get("cost_usd") or 0) for r in rows), 4)
    recent = sorted(rows, key=lambda r: r.get("created_at") or datetime.min, reverse=True)[:10]
    return {
        "period_start": start.isoformat(), "period_end": _next_month(start).isoformat(),
        "runs": len(runs), "samples": sum(1 for r in rows if r.get("kind") == "sample"),
        "search_calls": sum(int(r.get("serper_calls") or 0) for r in rows),
        "llm_calls": sum(int(r.get("llm_calls") or 0) for r in rows),
        "cost_usd": cost,
        "monthly_remaining": remaining,
        "recent": [
            {"kind": r.get("kind"), "request_id": r.get("request_id"), "search_calls": r.get("serper_calls") or 0,
             "llm_calls": r.get("llm_calls") or 0, "cost_usd": r.get("cost_usd") or 0, "estimated": bool(r.get("estimated")),
             "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
             "providers": r.get("providers") or {}}
            for r in recent
        ],
        "unit_prices": {"search_call_usd": SERPER_USD_PER_CALL, "llm_call_usd": LLM_USD_PER_CALL},
    }
