import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field

import httpx

from app.core.config import settings
from app import usage

# Per-request/per-pipeline Serper key. Entry points (lead pipeline, competitor
# pipeline, intent analysis) set this from the requesting user's stored key so
# that all nested Serper calls use the correct key without threading it through
# every function. Missing owner credentials fail before contacting Serper.
current_serper_key: ContextVar[str | None] = ContextVar("current_serper_key", default=None)
_locale: ContextVar[tuple[str | None, str | None]] = ContextVar("serper_locale", default=(None, None))


@dataclass
class _SearchSession:
    stack: AsyncExitStack
    retry: bool
    client: httpx.AsyncClient | None = None
    cache: dict = field(default_factory=dict)
    locks: dict = field(default_factory=dict)
    connect_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def transport(self) -> httpx.AsyncClient:
        async with self.connect_lock:
            if self.client is None:
                self.client = await self.stack.enter_async_context(httpx.AsyncClient(timeout=30.0))
            return self.client


_session: ContextVar[_SearchSession | None] = ContextVar("serper_session", default=None)


@asynccontextmanager
async def search_session(*, retry: bool = True):
    async with AsyncExitStack() as stack:
        token = _session.set(_SearchSession(stack, retry))
        try:
            yield
        finally:
            _session.reset(token)


@contextmanager
def search_location(country: str | None, language: str | None):
    token = _locale.set((country, language))
    try:
        yield
    finally:
        _locale.reset(token)


def get_serper_key() -> str:
    """Return the active owner's key; never borrow an operator credential."""
    key = current_serper_key.get()
    if key:
        return key
    raise RuntimeError('Add your Serper API key in Account settings before running a search.')


def search_failure_code(response: httpx.Response) -> str:
    code = response.status_code
    if code == 400:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        message = payload.get("message") if isinstance(payload, dict) else None
        if isinstance(message, str) and message.casefold().strip().startswith(
            ("not enough credits", "insufficient credits"),
        ):
            return "provider_rate_limited"
    return {
        401: "provider_credentials", 402: "provider_rate_limited", 403: "provider_credentials",
        429: "provider_rate_limited",
    }.get(code, "provider_unavailable")


async def _search(client, key: str, payload: dict, *, retry: bool) -> dict:
    headers = {"X-API-KEY": key, "Content-Type": "application/json"}
    for attempt in range(2 if retry else 1):
        await usage.reserve("serper")
        remaining = usage.remaining_seconds()
        timeout = min(30.0, remaining) if remaining is not None else 30.0
        try:
            response = await client.post(settings.SERPER_URL, headers=headers, content=json.dumps(payload), timeout=timeout)
            response.raise_for_status()
        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            if not retry or attempt or (
                isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in {429, 502, 503, 504}
            ):
                raise
            retry_after = exc.response.headers.get("Retry-After", "") if isinstance(exc, httpx.HTTPStatusError) else ""
            delay = max(0.25, float(retry_after)) if retry_after.isascii() and retry_after.isdecimal() else 0.25
            if delay > 2:
                raise
            await asyncio.sleep(delay)
        else:
            await usage.record_success("serper")
            return response.json()
    raise AssertionError("Serper attempts must either return or raise")


async def fetch_leads_from_serper(query: str, *, country: str | None = None, language: str | None = None) -> dict:
    key = get_serper_key()
    default_country, default_language = _locale.get()
    country, language = country or default_country, language or default_language
    payload = {"q": query}
    if country:
        payload["gl"] = country.lower()
    if language:
        payload["hl"] = language.lower()
    session = _session.get()
    if session is None:
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await _search(client, key, payload, retry=False)
    cache_key = (key, query.strip(), payload.get("gl"), payload.get("hl"))
    async with session.locks.setdefault(cache_key, asyncio.Lock()):
        if cache_key in session.cache:
            await usage.record_cache_hit()
            return deepcopy(session.cache[cache_key])
        result = await _search(await session.transport(), key, payload, retry=session.retry)
        session.cache[cache_key] = deepcopy(result)
        return result
