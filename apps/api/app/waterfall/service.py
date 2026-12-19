"""Provider keys and the email enrichment waterfall."""
from __future__ import annotations

import asyncio

from app import usage
from app.core.discovery_quality import is_named_contact
from app.core.security_crypto import decrypt_secret, encrypt_secret, mask_secret
from app.db.decision_makers import EMAIL_FIELDS, get_decision_maker_for_user, save_email_evidence
from app.db.models import TABLES
from app.p3.config import p3_settings
from app.suppression import load_matcher
from app.verification import VerifierConfig, local, verify
from app.verification.types import utcnow_iso
from app.waterfall.providers import PROVIDER_ORDER, REGISTRY, Person

_keys = TABLES["provider_keys"]
_dms = TABLES["decision_makers"]
_leads = TABLES["leads"]
_lookups: dict[tuple[str, str], asyncio.Task] = {}
_PERSONAL_DOMAINS = frozenset({'gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com',
                              'yahoo.com', 'icloud.com', 'me.com', 'aol.com', 'proton.me', 'protonmail.com', 'gmx.com'})


async def set_key(user_id: str, provider: str, key: str) -> dict:
    if provider not in REGISTRY or not REGISTRY[provider].needs_key:
        raise ValueError("unknown provider")
    await _keys.upsert({"user_id": user_id, "provider": provider}, {"key_enc": encrypt_secret(key.strip())})
    return {"provider": provider, "masked": mask_secret(key.strip())}


async def delete_key(user_id: str, provider: str) -> bool:
    doc = await _keys.get(user_id=user_id, provider=provider)
    return bool(doc and await _keys.delete(doc["_id"]))


async def list_keys(user_id: str) -> list[dict]:
    rows = {r["provider"]: r for r in await _keys.find(_keys.model.user_id == user_id)}
    return [{"provider": n,
             "byo_key": mask_secret(decrypt_secret(rows[n]["key_enc"])) if n in rows else None,
             "platform_key": bool(p3_settings.platform_key(n))}
            for n, p in REGISTRY.items() if p.needs_key]


async def _resolve_key(user_id: str, provider: str, *, owner_key_only: bool = False) -> str:
    row = await _keys.get(user_id=user_id, provider=provider)
    if row:
        key = decrypt_secret(row["key_enc"])
        if key:
            return key
    return '' if owner_key_only else p3_settings.platform_key(provider)


# ------------------------------------------------------------------ waterfall
async def run_waterfall(user_id: str, person: Person, order: tuple[str, ...] | list[str] | None = None, *,
                        owner_key_only: bool = False) -> dict:
    """Try providers in order; stop at the first email."""
    tried: list[dict] = []
    for name in order or PROVIDER_ORDER:
        prov = REGISTRY.get(name)
        if not prov:
            continue
        key = ""
        if prov.needs_key:
            key = await _resolve_key(user_id, name, owner_key_only=owner_key_only)
            if not key:
                tried.append({"provider": name, "status": "skipped_no_key"})
                continue
        try:
            found = await prov.find_email(person, key)
        except Exception:  # noqa: BLE001 - a failing provider must not stop the waterfall
            tried.append({'provider': name, 'status': 'error'})
            continue
        if prov.needs_key:
            await usage.record_finder(user_id, name, hit=bool(found))
        if not found:
            tried.append({"provider": name, "status": "miss"})
            continue
        tried.append({"provider": name, "status": "hit"})
        return {"found": True, "email": found.email, "confidence": found.confidence, "provider": name,
                'email_type': found.address_type, 'email_source_url': found.source_url, 'tried': tried}
    return {"found": False, "email": None, "provider": None, "tried": tried}


def _missing(reason: str, **details) -> dict:
    return {'found': False, 'email': None, 'provider': None, 'tried': [], **details, 'reason': reason}


async def _lookup(user_id: str, lead: dict, dm: dict, user: dict | None, selected: bool,
                  allow_fallback: bool = False) -> dict:
    from app.watch.signals import domain_of

    url = lead.get('url') or ''
    domain = domain_of(url)
    matcher = await load_matcher(user_id)
    if matcher.matches(url) or matcher.matches(dm.get('email')):
        return _missing('suppressed')
    if dm.get('email'):
        return {'found': True, 'email': dm['email'], 'provider': dm.get('email_source'), 'tried': [],
                **{key: dm.get(key) for key in EMAIL_FIELDS}}
    if not domain or not is_named_contact(dm):
        return _missing('missing_company_or_name')
    person = Person(name=dm.get('name') or '', domain=domain, company=lead.get('title') or '',
                    linkedin_url=dm.get('linkedin_url') or '')
    result = await run_waterfall(user_id, person, order=('hunter', 'pdl') if selected else None, owner_key_only=selected)
    checked = await _check_candidate(user_id, result, url, dm, domain, user)
    # Only one additional finder and only after a local rejection. Suppressions,
    # ownership changes and negative verification results never trigger extra calls.
    if selected and allow_fallback and checked.get('reason') == 'unconfirmed_address' and result['provider'] == 'hunter':
        matcher = await load_matcher(user_id)
        if matcher.matches(url):
            return _missing('suppressed')
        fallback = await run_waterfall(user_id, person, order=('pdl',), owner_key_only=True)
        attempts = [*result['tried'], *fallback['tried']]
        if fallback['found']:
            checked = await _check_candidate(user_id, fallback, url, dm, domain, user)
        checked['tried'] = attempts
    return checked


async def _check_candidate(user_id: str, result: dict, url: str, dm: dict, domain: str, user: dict | None) -> dict:
    if not result['found']:
        statuses = {attempt['status'] for attempt in result['tried']}
        configured = any(t['provider'] != 'scrape' and t['status'] != 'skipped_no_key' for t in result['tried'])
        reason = 'finder_unavailable' if 'error' in statuses else ('no_match' if configured else 'finder_not_configured')
        return {**result, 'reason': reason}

    raw_email = result['email']
    if not isinstance(raw_email, str) or not local.is_valid_syntax(raw_email):
        return _missing('unconfirmed_address', provider=result['provider'], tried=result['tried'])
    email = raw_email.strip().lower()
    matcher = await load_matcher(user_id)
    if matcher.matches(email) or matcher.matches(url):
        return _missing('suppressed')
    local_part, email_domain = local.split_email(email)
    email_type = result['email_type']
    if local.is_role_account(local_part):
        email_type = 'generic'
    elif email_domain in _PERSONAL_DOMAINS or local.is_disposable(email_domain):
        email_type = 'personal'
    elif email_domain != domain and not email_domain.endswith('.' + domain):
        email_type = 'unconfirmed'
    if email_type != 'work':
        return _missing('unconfirmed_address', email_type=email_type, provider=result['provider'], tried=result['tried'])

    verification = await verify(email, VerifierConfig.from_user(user))
    evidence = {'email_type': email_type, 'email_source': result['provider'],
                'email_source_url': result['email_source_url'], 'email_observed_at': utcnow_iso(),
                'email_finder_confidence': result['confidence'], **verification.lead_fields()}
    outcome = await save_email_evidence(user_id, dm, email, {'email': email, **evidence}, lead_url=url)
    if outcome != 'saved':
        return _missing(outcome)
    return {**result, 'email': email, **evidence}


async def enrich_lead(user_id: str, lead_id: str, decision_maker_id: str | None = None, *,
                      user: dict | None = None, allow_fallback: bool = False) -> dict:
    """Fill missing addresses for owned contacts, or check the selected row only."""
    lead = await _leads.get(_id=lead_id, user_id=user_id)
    if not lead:
        raise LookupError("lead not found")
    selected = decision_maker_id is not None
    if selected:
        dm = await get_decision_maker_for_user(decision_maker_id, user_id)
        if not dm or dm['lead_id'] != lead_id:
            raise LookupError('contact not found')
        rows = [dm]
    else:
        rows = [dm for dm in await _dms.find(_dms.model.lead_id == lead_id) if not dm.get('email')]
    results = []
    for dm in rows:
        key = user_id, dm['_id']
        task = _lookups.get(key)
        if task is None:
            task = asyncio.create_task(_lookup(user_id, lead, dm, user, selected, allow_fallback))
            _lookups[key] = task
            task.add_done_callback(lambda finished, lookup_key=key: _lookups.pop(lookup_key, None))
        result = await asyncio.shield(task)
        results.append({'decision_maker': dm.get('name'), 'decision_maker_id': dm['_id'], **result})
    return {"lead_id": lead_id, "results": results}
