"""Erase owner-scoped research, enrollments, messages and webhook copies by email."""
from __future__ import annotations

import re
from urllib.parse import unquote

from sqlalchemy import delete, func, select

from app import suppression
from app.compliance import audit
from app.db import engine as _engine
from app.db.models import DecisionMaker, Lead, LeadEnrichment
from app.p3.models import OutreachEnrollment, OutreachMessage, Webhook, WebhookDelivery

_LEAD_EMAIL_FIELDS = {
    "email": None, "email_status": None, "email_checked_at": None, "email_status_reason": None,
    "email_catch_all": None, "email_verified": None, "email_confidence": None,
    "email_verify_method": None, "email_verify_reason": None,
    "email_verified_address": None, "email_verification_provider": None,
    "email_type": None, "email_source": None, "email_source_url": None, "email_observed_at": None,
    "email_finder_confidence": None,
}


def _matches_email(doc: dict, email: str) -> bool:
    return any(str(doc.get(field) or "").strip().lower() == email for field in ("email", "contact_email"))


def _without_email_evidence(data: dict, address: re.Pattern) -> dict:
    provenance = data.get("provenance")
    if not isinstance(provenance, dict):
        return data
    remaining = {
        field: entry for field, entry in provenance.items()
        if not isinstance(entry, dict) or not any(
            address.search(unquote(value)) for key in ("source_url", "evidence_text")
            if isinstance(value := entry.get(key), str)
        )
    }
    return {**data, "provenance": remaining} if len(remaining) < len(provenance) else data


def _clear_email_check(data: dict, email: str) -> dict:
    if str(data.get("email_verified_address") or "").strip().lower() != email:
        return data
    return {**data, **{field: None for field in _LEAD_EMAIL_FIELDS if field != "email"}}


async def _erase_outreach(s, owner_id: str, email: str) -> tuple[int, int]:
    matches = (OutreachEnrollment.user_id == owner_id, func.lower(func.trim(OutreachEnrollment.email)) == email)
    enrollment_ids = select(OutreachEnrollment.id).where(*matches)
    messages = await s.execute(delete(OutreachMessage).where(OutreachMessage.enrollment_id.in_(enrollment_ids)))
    enrollments = await s.execute(delete(OutreachEnrollment).where(*matches))
    return enrollments.rowcount, messages.rowcount


async def _erase_deliveries(s, owner_id: str, email: str) -> int:
    changed = 0
    rows = await s.scalars(select(WebhookDelivery).join(Webhook, WebhookDelivery.webhook_id == Webhook.id).where(
        Webhook.user_id == owner_id,
        WebhookDelivery.data["event"].as_string().in_(("leads.export", "outreach.reply", "outreach.bounce", "outreach.unsubscribe")),
    ))
    for row in rows:
        data = row.data or {}
        payload = data.get("payload") or {}
        if data["event"] == "leads.export":
            leads = payload.get("leads") or []
            remaining = [lead for lead in leads if not _matches_email(lead, email)]
            if len(remaining) == len(leads):
                continue
            if remaining:
                row.data = {**data, "payload": {**payload, "leads": remaining}}
            else:
                await s.delete(row)
        elif _matches_email(payload, email):
            await s.delete(row)
        else:
            continue
        changed += 1
    return changed


async def erase_person_by_email(owner_id: str, email: str, actor_id: str | None = None, add_to_suppression: bool = True) -> dict:
    kind, value = suppression.normalize(email)
    if kind != "email":
        raise ValueError("Enter the person's full email address.")
    owner_id = str(owner_id)
    address = re.compile(rf"(?<![\w.+-]){re.escape(value)}(?![\w-]|\.[\w])", re.IGNORECASE)

    async with _engine.session() as s, s.begin():
        lead_rows = (await s.execute(select(Lead).where(Lead.user_id == owner_id))).scalars().all()
        lead_ids = [r.id for r in lead_rows]
        dm_ids: list[str] = []
        if lead_ids:
            dms = (await s.execute(select(DecisionMaker).where(DecisionMaker.lead_id.in_(lead_ids)))).scalars().all()
            for dm in dms:
                data = dm.data or {}
                if _matches_email(data, value):
                    dm_ids.append(dm.id)
                else:
                    clean = _clear_email_check(_without_email_evidence(data, address), value)
                    if clean != data:
                        dm.data = clean
        if dm_ids:
            await s.execute(delete(DecisionMaker).where(DecisionMaker.id.in_(dm_ids)))

        leads_cleared = 0
        embedded_contacts_deleted = 0
        cleared_lead_ids: list[str] = []
        for row in lead_rows:
            old = row.data or {}
            data = _clear_email_check(_without_email_evidence(old, address), value).copy()
            embedded = data.get("decision_makers") or []
            remaining = [dm for dm in embedded if not _matches_email(dm, value)]
            if len(remaining) < len(embedded):
                data["decision_makers"] = remaining
                embedded_contacts_deleted += len(embedded) - len(remaining)
            if not _matches_email(data, value):
                if data != old:
                    row.data = data
                continue
            if _matches_email({"email": data.get("email")}, value):
                data.update(_LEAD_EMAIL_FIELDS)
            if _matches_email({"email": data.get("contact_email")}, value):
                data["contact_email"] = None
            data["contact_name"] = None
            data["contact_title"] = None
            prov = dict(data.get("provenance") or {})
            for f in ("email", "contact_email", "contact_name", "contact_title"):
                prov.pop(f, None)
            data["provenance"] = prov
            row.data = data
            cleared_lead_ids.append(row.id)
            leads_cleared += 1

        enrichments_cleared = 0
        cleared = set(cleared_lead_ids)
        owned_enrichments = select(LeadEnrichment).join(Lead, Lead.id == LeadEnrichment.lead_id).where(Lead.user_id == owner_id)
        for enr in await s.scalars(owned_enrichments):
            old = enr.data or {}
            clean = _clear_email_check(_without_email_evidence(old, address), value)
            if enr.lead_id in cleared or _matches_email(clean, value):
                clean = {**clean, "contact_name": None, "contact_title": None}
                if _matches_email({"email": clean.get("email")}, value):
                    clean.update(_LEAD_EMAIL_FIELDS)
                if _matches_email({"email": clean.get("contact_email")}, value):
                    clean["contact_email"] = None
            if clean != old:
                enr.data = clean
                enrichments_cleared += 1

        enrollments, messages = await _erase_outreach(s, owner_id, value)
        deliveries = await _erase_deliveries(s, owner_id, value)
        counts = {
            "decision_makers_deleted": len(dm_ids), "embedded_contacts_deleted": embedded_contacts_deleted,
            "leads_email_cleared": leads_cleared, "enrichments_cleared": enrichments_cleared,
            "outreach_enrollments_deleted": enrollments, "outreach_messages_deleted": messages,
            "webhook_deliveries_redacted": deliveries,
        }
        if add_to_suppression:
            await suppression.add_suppression(owner_id, value, "Erasure request", "erasure", session=s)
        entry = await audit.record(
            owner_id, "erase_person", actor_id,
            subject_hash=audit.subject_hash(value), subject_masked=audit.mask_email(value),
            suppressed=add_to_suppression, session=s, **counts,
        )
    return {**counts, "suppressed": add_to_suppression, "audit_id": entry["_id"]}

