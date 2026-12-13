"""Outreach domain logic: mailboxes, sequences, enrollment, the send loop, bounce-rate guard and stats."""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from hashlib import sha256

from sqlalchemy import func, select

from app.compliance import audit
from app.core.logger import logger
from app.core.security_crypto import decrypt_secret, encrypt_secret
from app.db import engine as _engine
from app.db.decision_makers import get_decision_maker_for_user
from app.db.models import TABLES
from app.outreach import logic
from app.outreach.ports import MailboxCreds, SendError, ports
from app.p3.config import p3_settings
from app.suppression import add_suppression, load_matcher
from app.verification.local import is_role_account, is_valid_syntax, split_email

_boxes = TABLES["outreach_mailboxes"]
_seqs = TABLES["outreach_sequences"]
_enr = TABLES["outreach_enrollments"]
_msgs = TABLES["outreach_messages"]

MAX_STEPS = 8
MAX_ATTEMPTS = 3
ACTIVE = "active"
SEND_CLAIM_TIMEOUT = timedelta(minutes=10)
TERMINAL = {"replied", "bounced", "unsubscribed", "completed", "suppressed", "failed"}
INBOUND_REASONS = {
    'imap_not_configured': 'Connect IMAP to enable follow-ups.',
    'imap_check_pending': 'Waiting for the current inbox check.',
    'imap_check_failed': 'The latest inbox check failed.',
    'imap_check_missing': 'No successful inbox check has completed.',
    'imap_check_stale': 'The last successful inbox check is too old.',
    'imap_check_before_send': 'Waiting for an inbox check after the last email.',
}


class OutreachError(ValueError):
    pass


async def record_enrollment_message(message: dict, *, stop_status: str | None = None) -> bool:
    """Write history only while its enrollment still exists."""
    async with _engine.session() as session, session.begin():
        enrollment = await _enr.get(_id=message['enrollment_id'], session=session)
        if not enrollment or (message.get('_id') and await _msgs.get(_id=message['_id'], session=session)):
            return False
        await _msgs.insert(message, session=session)
        if stop_status == 'bounced' or (stop_status and enrollment['status'] in (ACTIVE, 'needs_review')):
            await _enr.update(enrollment['_id'], {'status': stop_status, 'stopped_at': message['created_at'],
                                                  'next_send_at': None}, session=session)
        if stop_status == 'bounced':
            await add_suppression(enrollment['user_id'], enrollment['email'], 'hard_bounce', 'bounce', session=session)
        return True


# ------------------------------------------------------------------ mailboxes
SECRET_FIELDS = ("smtp_password", "imap_password")


def mailbox_public(box: dict) -> dict:
    out = {k: v for k, v in box.items() if not k.endswith("_enc")}
    out["has_smtp_password"] = bool(box.get("smtp_password_enc"))
    out["has_imap_password"] = bool(box.get("imap_password_enc"))
    out['inbound_health'] = inbound_health(box)
    out.pop('imap_poll_token', None)
    return out


def inbound_health(box: dict, now: datetime | None = None, *, sent_at: datetime | None = None) -> str | None:
    now = now or datetime.utcnow()
    success = box.get('imap_last_success_at')
    if not box.get('imap_host'):
        return 'imap_not_configured'
    if box.get('imap_poll_state') == 'pending':
        return 'imap_check_pending'
    if box.get('imap_error'):
        return 'imap_check_failed'
    if not success:
        return 'imap_check_missing'
    if success > now or now - success > timedelta(minutes=p3_settings.inbound_freshness_minutes):
        return 'imap_check_stale'
    if sent_at and (box.get('imap_checked_at') or success) <= sent_at:
        return 'imap_check_before_send'
    return None


def mailbox_creds(box: dict) -> MailboxCreds:
    return MailboxCreds(
        smtp_host=box["smtp_host"], smtp_port=int(box.get("smtp_port") or 587),
        smtp_username=box.get("smtp_username") or box["email"],
        smtp_password=decrypt_secret(box.get("smtp_password_enc", "")),
        imap_host=box.get("imap_host") or "", imap_port=int(box.get("imap_port") or 993),
        imap_username=box.get("imap_username") or box.get("smtp_username") or box["email"],
        imap_password=decrypt_secret(box.get("imap_password_enc", "")),
    )


_BOX_FIELDS = ("email", "from_name", "smtp_host", "smtp_port", "smtp_username", "imap_host", "imap_port",
               "imap_username", "daily_cap", "warmup", "timezone")


async def save_mailbox(user_id: str, data: dict, box_id: str | None = None) -> dict:
    fields = {k: data[k] for k in _BOX_FIELDS if data.get(k) is not None}
    for secret in SECRET_FIELDS:
        if data.get(secret):  # blank means "keep the stored one"
            fields[f"{secret}_enc"] = encrypt_secret(data[secret])
    if box_id:
        existing = await _boxes.get(_id=box_id, user_id=user_id)
        if not existing:
            raise LookupError("mailbox not found")
        if fields.get("warmup") and not existing.get("warmup"):
            fields["warmup_started_at"] = datetime.utcnow()
        if any(existing.get(key) != value for key, value in fields.items()
               if key.startswith('imap_') or key in ('email', 'smtp_username', 'smtp_password_enc')):
            fields.update(imap_last_uid=0, imap_last_success_at=None, imap_checked_at=None, imap_error=None,
                          imap_poll_state=None, imap_poll_token=None)
        updated = await _boxes.update(box_id, fields)
        return mailbox_public(updated)
    if not fields.get("email") or not fields.get("smtp_host"):
        raise OutreachError("email and smtp_host are required")
    fields.setdefault("smtp_port", 587)
    fields.setdefault("daily_cap", 40)
    fields.setdefault("warmup", True)
    fields.setdefault("timezone", "UTC")
    doc = {**fields, "user_id": user_id, "paused": False, "imap_last_uid": 0, "created_at": datetime.utcnow(),
           "warmup_started_at": datetime.utcnow() if fields["warmup"] else None}
    doc["_id"] = await _boxes.insert(doc)
    return mailbox_public(doc)


def connection_warning(result: dict) -> str | None:
    """A one-line warning for a failed connection test, or None when it passed."""
    if result["ok"]:
        return None
    parts = [f"{name.upper()}: {result[name]['error']}" for name in ("smtp", "imap") if result[name].get("ok") is False]
    return "Saved, but the connection test failed. " + "; ".join(parts)


async def test_connection(user_id: str, data: dict, box_id: str | None = None) -> dict:
    """Try SMTP and IMAP logins through the swappable ports. Never raises for a failed login: per-protocol results.

    With `box_id`, blank fields and passwords fall back to the stored mailbox, so the edit dialog can retest.
    """
    stored = await _boxes.get(_id=box_id, user_id=user_id) if box_id else None
    if box_id and not stored:
        raise LookupError("mailbox not found")
    merged = dict(stored or {})
    merged.update({k: data[k] for k in _BOX_FIELDS if data.get(k) not in (None, "")})
    for secret in SECRET_FIELDS:
        if data.get(secret):
            merged[f"{secret}_enc"] = encrypt_secret(data[secret])
    if not merged.get("smtp_host"):
        raise OutreachError("smtp_host is required to test the connection")
    merged.setdefault("email", data.get("email") or data.get("smtp_username") or "")
    creds = mailbox_creds(merged)

    async def attempt(fn, label: str) -> dict:
        try:
            await fn(creds)
            return {"ok": True, "error": None}
        except SendError as exc:
            return {"ok": False, "error": str(exc) or f"{label} login failed"}
        except Exception as exc:  # noqa: BLE001  adapters must not take the endpoint down
            logger.warning("mailbox %s test failed: %s", label, exc)
            return {"ok": False, "error": f"{label} check failed: {exc}"}

    smtp = await attempt(ports.smtp.verify_login, "SMTP")
    if creds.imap_host:
        imap = await attempt(ports.imap.check_login, "IMAP")
    else:
        imap = {"ok": None, "error": None, "skipped": True}
    return {"ok": smtp["ok"] and imap["ok"] is not False, "smtp": smtp, "imap": imap}


async def get_owned(table, doc_id: str, user_id: str) -> dict:
    doc = await table.get(_id=doc_id, user_id=user_id)
    if not doc:
        raise LookupError("not found")
    return doc


# ------------------------------------------------------------------ sequences
def validate_steps(steps: list[dict]) -> list[dict]:
    if not steps:
        raise OutreachError("a sequence needs at least one step")
    if len(steps) > MAX_STEPS:
        raise OutreachError(f"at most {MAX_STEPS} steps")
    clean = []
    for i, st in enumerate(steps):
        subject, body = (st.get("subject") or "").strip(), (st.get("body") or "").strip()
        if not body:
            raise OutreachError(f"step {i + 1} needs a body")
        if i == 0 and not subject:
            raise OutreachError("step 1 needs a subject")
        bad = logic.unknown_vars(subject) | logic.unknown_vars(body)
        if bad:
            raise OutreachError(f"unknown variable(s): {', '.join(sorted(bad))}")
        delay = 0 if i == 0 else max(1, min(60, int(st.get("delay_days") or 2)))
        clean.append({"subject": subject, "body": body, "delay_days": delay})
    return clean


_SEQ_FIELDS = ("name", "mailbox_id", "timezone", "window_start", "window_end", "days", "track_opens")


async def save_sequence(user_id: str, data: dict, seq_id: str | None = None) -> dict:
    fields = {k: data[k] for k in _SEQ_FIELDS if data.get(k) is not None}
    if data.get("steps") is not None:
        fields["steps"] = validate_steps(data["steps"])
    if fields.get("mailbox_id"):
        await get_owned(_boxes, fields["mailbox_id"], user_id)
    fields["updated_at"] = datetime.utcnow()
    if seq_id:
        existing = await get_owned(_seqs, seq_id, user_id)
        if any(key in fields and existing.get(key) != fields[key] for key in ('steps', 'mailbox_id')):
            fields['approval_revision'] = int(existing.get('approval_revision') or 0) + 1
        return await _seqs.update(seq_id, fields)
    if not fields.get("name") or "steps" not in fields:
        raise OutreachError("name and steps are required")
    doc = {"timezone": "UTC", "window_start": "09:00", "window_end": "17:00", "days": [0, 1, 2, 3, 4],
           "track_opens": False, **fields, "user_id": user_id, "status": "draft", "created_at": datetime.utcnow()}
    doc["_id"] = await _seqs.insert(doc)
    return doc


def preview_sequence(seq: dict, contact: dict, sender_name: str = "") -> list[dict]:
    values = logic.build_vars(contact, sender_name)
    out = []
    for i, st in enumerate(seq["steps"]):
        subject = st["subject"] or f"Re: {seq['steps'][0]['subject']}"
        out.append({
            "step": i + 1, "delay_days": st["delay_days"],
            "subject": logic.render(subject, values), "body": logic.render(st["body"], values),
            "missing": logic.missing_values(st["subject"] + "\n" + st["body"], values),
        })
    return out


def contact_review_reason(contact: dict, now: datetime) -> str | None:
    email = (contact.get('email') or '').strip().lower()
    if not is_valid_syntax(email):
        return 'no_email'
    if contact.get('email_type') != 'work' or is_role_account(split_email(email)[0]):
        return 'unconfirmed_address'
    if (contact.get('email_status') != 'verified' or contact.get('email_catch_all') is not False
            or contact.get('email_verified_address') != email
            or not str(contact.get('email_verify_method') or '').startswith(('provider:', 'smtp_rcpt'))):
        return 'verification_required'
    try:
        checked = datetime.fromisoformat(contact.get('email_checked_at') or '')
    except (TypeError, ValueError):
        return 'verification_required'
    if checked.tzinfo:
        checked = checked.astimezone(timezone.utc).replace(tzinfo=None)
    if checked > now or now - checked > timedelta(days=p3_settings.verification_max_age_days):
        return 'verification_stale'
    return None


async def enroll(user_id: str, seq: dict, contacts: list[dict], now: datetime | None = None, *,
                 approvals: dict[str, str] | None = None) -> dict:
    now = now or datetime.utcnow()
    approvals = approvals or {}
    added, skipped = 0, []
    async with _engine.session() as session, session.begin():
        current_seq = await _seqs.get(_id=seq['_id'], user_id=user_id, session=session)
        if not current_seq:
            raise LookupError('sequence not found')
        if current_seq.get('approval_revision') != seq.get('approval_revision'):
            raise OutreachError('The sequence changed. Review it again before enrolling contacts.')
        existing = {(e['email'] or '').lower(): e for e in await _enr.find(
            _enr.model.sequence_id == seq['_id'], session=session)}
        matcher = await load_matcher(user_id, session=session)
        for c in contacts:
            approval = None
            contact_id = c.get('decision_maker_id')
            if contact_id:
                stored = await get_decision_maker_for_user(contact_id, user_id, session=session)
                if not stored:
                    raise LookupError('contact not found')
                lead = await TABLES['leads'].get(_id=stored['lead_id'], user_id=user_id, session=session)
                c = {**stored, 'company': lead.get('title') or '', 'decision_maker_id': contact_id}
            email = (c.get('email') or '').strip().lower()
            reason = None
            if matcher.matches(email) or (contact_id and matcher.matches(lead.get('url'))):
                reason = 'suppressed'
            elif contact_id:
                reason = contact_review_reason(c, now)
                if not reason and approvals.get(contact_id) != email:
                    reason = 'approval_required'
                if not reason:
                    approval = {'decision_maker_id': contact_id, 'email': email, 'sequence_id': seq['_id'],
                                'sequence_revision': int(seq.get('approval_revision') or 0), 'approved_at': now}
            elif c.get('lead_id'):
                reason = 'approval_required'
            elif '@' not in email:
                reason = 'no_email'
            prior = existing.get(email)
            reapprove = prior and prior['status'] == 'needs_review' and approval
            if reason or (prior and not reapprove):
                skipped.append({'email': email, 'reason': reason or 'duplicate', 'decision_maker_id': contact_id})
                continue
            first = logic.next_window_slot(now, c.get("timezone") or seq.get("timezone"), seq["window_start"],
                                           seq["window_end"], seq["days"])
            contact = {k: c.get(k) for k in ('name', 'first_name', 'last_name', 'title', 'company', 'lead_id', 'timezone')}
            if reapprove:
                await _enr.update(prior['_id'], {'status': ACTIVE, 'next_send_at': first, 'hold_reason': None,
                                                'approval': approval, 'contact': contact}, session=session)
                existing[email] = {**prior, 'status': ACTIVE}
                added += 1
                continue
            await _enr.insert({
                "sequence_id": seq["_id"], "user_id": user_id, "status": ACTIVE, "email": email,
                "next_send_at": first, "step_index": 0, "attempts": 0, "created_at": now,
                'approval': approval, 'contact': contact,
            }, session=session)
            existing[email] = {'status': ACTIVE}
            added += 1
    return {"enrolled": added, "skipped": skipped}


# ------------------------------------------------------------------ bounce guard
async def bounce_stats(mailbox_id: str) -> tuple[int, int]:
    sent = len(await _msgs.find(_msgs.model.mailbox_id == mailbox_id, _msgs.model.direction == "out"))
    hard = len([m for m in await _msgs.find(_msgs.model.mailbox_id == mailbox_id, _msgs.model.direction == "bounce")
                if m.get("hard")])
    return sent, hard


async def check_auto_pause(mailbox_id: str) -> bool:
    """Pause the mailbox when its hard-bounce rate passes the threshold (needs a minimum sample). True if paused."""
    sent, hard = await bounce_stats(mailbox_id)
    if sent >= p3_settings.bounce_pause_min_sent and hard / sent > p3_settings.bounce_pause_threshold:
        await _boxes.update(mailbox_id, {"paused": True, "pause_reason": f"hard bounce rate {hard / sent:.1%}"})
        logger.warning("Mailbox %s auto-paused: %d hard bounces of %d sent", mailbox_id, hard, sent)
        return True
    return False


# ------------------------------------------------------------------ sending
def unsubscribe_url(owner_id: str, enrollment_id: str, email: str) -> str:
    token = logic.sign_token("unsub", {"o": owner_id, "e": enrollment_id, "m": email})
    return f"{p3_settings.public_api_url}/api/public/unsubscribe/{token}"


def compliance_footer(unsub: str) -> tuple[str, str]:
    """(plain text, html) footer on every outreach email: the signed unsubscribe link and the sender's postal address.

    One mechanism only: the Phase 3 signed one-click link (stops the sequence and adds a suppression). The Phase 2
    `compliance.optout.optout_url` points at the web opt-out page used by the compliance tools, not by sequences.
    """
    address = p3_settings.postal_address
    text = f"\n\n--\nDon't want these emails? Unsubscribe: {unsub}\n{address}"
    markup = (f"<p style='color:#6b7280;font-size:12px'><a href='{html.escape(unsub)}'>Unsubscribe</a><br>"
              f"{html.escape(address)}</p>")
    return text, markup


def build_message(box: dict, seq: dict, enr: dict, step_index: int, prev_message_id: str | None,
                  base_subject: str) -> EmailMessage:
    values = logic.build_vars({**(enr.get("contact") or {}), "email": enr["email"]}, box.get("from_name") or "")
    step = seq["steps"][step_index]
    subject = logic.render(step["subject"] or f"Re: {base_subject}", values)
    body = logic.render(step["body"], values)
    unsub = unsubscribe_url(enr["user_id"], enr["_id"], enr["email"])
    msg = EmailMessage()
    msg["From"] = formataddr((box.get("from_name") or "", box["email"]))
    msg["To"] = enr["email"]
    msg["Subject"] = subject
    identifier = sha256(f"{enr['_id']}:{step_index}".encode()).hexdigest()
    msg['Message-ID'] = (enr.get('send_claim') or {}).get('message_id') or f"<{identifier}@{box['email'].rsplit('@', 1)[-1]}>"
    msg["Date"] = formatdate(localtime=False)
    if prev_message_id:
        msg["In-Reply-To"] = prev_message_id
        msg["References"] = prev_message_id
    msg["List-Unsubscribe"] = f"<{unsub}>, <mailto:{box['email']}?subject=unsubscribe>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    footer_text, footer_html = compliance_footer(unsub)
    msg.set_content(f"{body}{footer_text}")
    pixel = ""
    if seq.get("track_opens"):
        tok = logic.sign_token("open", {"e": enr["_id"], "s": step_index})
        pixel = f'<img src="{p3_settings.public_api_url}/api/public/o/{tok}.gif" width="1" height="1" alt="">'
    msg.add_alternative(
        f"<div style='white-space:pre-wrap'>{html.escape(body)}</div>{footer_html}{pixel}",
        subtype="html",
    )
    return msg


async def _emit(owner_id: str, event: str, payload: dict) -> None:
    try:
        from app.integrations.webhooks import emit

        await emit(owner_id, event, payload)
    except Exception:  # noqa: BLE001 - webhooks must never break sending
        logger.exception("webhook emit failed for %s", event)


async def run_due(now: datetime | None = None, limit: int = 200) -> dict:
    """Send every enrollment whose time has come, honouring windows, caps, suppression and pauses."""
    now = now or datetime.utcnow()
    due = await _enr.find(_enr.model.status == ACTIVE, _enr.model.next_send_at <= now,
                          order_by=_enr.model.next_send_at, limit=limit)
    stats = {"sent": 0, "deferred": 0, "skipped": 0, "failed": 0}
    seqs: dict[str, dict | None] = {}
    boxes: dict[str, dict | None] = {}
    for row in due:
        enr = await _enr.get(_id=row["_id"], status=ACTIVE)
        if not enr or enr["next_send_at"] is None or enr["next_send_at"] > now:
            continue
        sid = enr["sequence_id"]
        if sid not in seqs:
            seqs[sid] = await _seqs.get(_id=sid)
        seq = seqs[sid]
        if not seq or seq.get("status") != ACTIVE:
            continue  # paused/draft sequences simply wait
        bid = seq.get("mailbox_id")
        if bid not in boxes:
            boxes[bid] = await _boxes.get(_id=bid) if bid else None
        box = boxes[bid]
        if not box or box.get("paused"):
            continue
        if await check_auto_pause(bid):
            boxes[bid] = await _boxes.get(_id=bid)
            continue
        result = await _send_step(box, seq, enr, now)
        stats[result] += 1
    return stats


async def _approval_reason(enr: dict, seq: dict, now: datetime, matcher, session) -> str | None:
    approval = enr.get('approval')
    if not approval:
        return 'approval_required' if (enr.get('contact') or {}).get('lead_id') else None
    if (approval['sequence_id'] != seq['_id'] or approval['email'] != enr['email']
            or approval['sequence_revision'] != int(seq.get('approval_revision') or 0)):
        return 'approval_required'
    dm = await get_decision_maker_for_user(approval['decision_maker_id'], enr['user_id'], session=session)
    if not dm or (dm.get('email') or '').strip().lower() != approval['email']:
        return 'approval_required'
    lead = await TABLES['leads'].get(_id=dm['lead_id'], user_id=enr['user_id'], session=session)
    if not lead or matcher.matches(lead.get('url')):
        return 'suppressed' if lead else 'approval_required'
    return contact_review_reason(dm, now)


async def _claim_step(box: dict, seq: dict, enr: dict, now: datetime) -> tuple[dict | None, str]:
    async with _engine.session() as session, session.begin():
        current = await _enr.get(_id=enr['_id'], status=ACTIVE, session=session)
        if not current or current['next_send_at'] is None or current['next_send_at'] > now:
            return None, 'skipped'
        idx = int(enr.get('step_index') or 0)
        if idx != int(current.get('step_index') or 0):
            return None, 'skipped'
        previous_claim = current.get('send_claim') or {}
        if previous_claim.get('state') in ('pending', 'uncertain'):
            return None, 'deferred'
        fresh_seq = await _seqs.get(_id=seq['_id'], user_id=current['user_id'], status=ACTIVE, session=session)
        fresh_box = await _boxes.get(_id=box['_id'], user_id=current['user_id'], session=session)
        if not fresh_seq or not fresh_box or fresh_box.get('paused') or fresh_seq.get('mailbox_id') != box['_id']:
            return None, 'skipped'
        matcher = await load_matcher(current['user_id'], session=session)
        reason = ('suppressed' if matcher.matches(current['email'])
                  else await _approval_reason(current, fresh_seq, now, matcher, session))
        if reason:
            await _enr.update(current['_id'], {'status': 'suppressed' if reason == 'suppressed' else 'needs_review',
                                              'hold_reason': reason, 'next_send_at': None}, session=session)
            return None, 'skipped'
        health = inbound_health(fresh_box, now, sent_at=current.get('last_sent_at')) if idx > 0 else None
        if health or p3_settings.sending_configuration_error():
            next_check = now + timedelta(seconds=p3_settings.scheduler_interval_seconds)
            await _enr.update(current['_id'], {'hold_reason': health or 'sending_configuration',
                                              'next_send_at': next_check}, session=session)
            return None, 'deferred'
        if idx >= len(fresh_seq['steps']):
            await _enr.update(current['_id'], {'status': 'completed'}, session=session)
            return None, 'skipped'
        zone = (current.get('contact') or {}).get('timezone') or fresh_seq.get('timezone')
        window = (zone, fresh_seq['window_start'], fresh_seq['window_end'], fresh_seq['days'])
        slot = logic.next_window_slot(now, *window)
        if slot > now:
            await _enr.update(current['_id'], {'next_send_at': slot}, session=session)
            return None, 'deferred'
        day = logic.start_of_local_day(now, fresh_box.get('timezone'))
        sent = await session.scalar(select(func.count()).select_from(_msgs.model).where(
            _msgs.model.mailbox_id == box['_id'], _msgs.model.direction == 'out', _msgs.model.created_at >= day))
        claim_data = _enr.model.data['send_claim']
        reservations = await session.scalar(select(func.count()).select_from(_enr.model).where(
            claim_data['mailbox_id'].as_string() == box['_id'], claim_data['state'].as_string().in_(('pending', 'uncertain')),
            claim_data['attempted_at']['$dt'].as_string() >= day.isoformat()))
        daily_cap = logic.daily_limit(int(fresh_box.get('daily_cap') or 40), bool(fresh_box.get('warmup')),
                                      fresh_box.get('warmup_started_at'), now)
        if sent + reservations >= daily_cap:
            next_day = day + timedelta(days=1, minutes=1)
            await _enr.update(current['_id'], {'next_send_at': logic.next_window_slot(next_day, *window)}, session=session)
            return None, 'deferred'
        base_subject = logic.render(fresh_seq['steps'][0]['subject'],
            logic.build_vars({**(current.get('contact') or {}), 'email': current['email']}))
        msg = build_message(fresh_box, fresh_seq, current, idx, current.get('last_message_id'), base_subject)
        claim = {'step': idx, 'message_id': str(msg['Message-ID']), 'mailbox_id': box['_id'],
                 'state': 'pending', 'attempted_at': now}
        await _enr.update(current['_id'], {'send_claim': claim, 'hold_reason': None, 'next_send_at': None}, session=session)
        return {'message': msg, 'box': fresh_box, 'enrollment': current, 'sequence': fresh_seq}, 'sent'


async def _send_step(box: dict, seq: dict, enr: dict, now: datetime) -> str:
    claimed, outcome = await _claim_step(box, seq, enr, now)
    if not claimed:
        return outcome
    msg, box, enr, seq = claimed['message'], claimed['box'], claimed['enrollment'], claimed['sequence']
    idx = int(enr.get("step_index") or 0)
    error = None
    try:
        await ports.smtp.send(mailbox_creds(box), msg)
    except SendError as exc:
        error = exc
    except Exception:  # noqa: BLE001 - submission may have reached the SMTP server
        error = SendError('SMTP submission outcome is unknown', uncertain=True)

    mid = str(msg['Message-ID'])
    message = {'enrollment_id': enr['_id'], 'mailbox_id': box['_id'], 'step': idx,
                'created_at': now, 'user_id': enr['user_id'] }
    hard_bounce = False
    async with _engine.session() as session, session.begin():
        current = await _enr.get(_id=enr['_id'], session=session)
        claim = (current or {}).get('send_claim') or {}
        if not current or claim.get('message_id') != mid or claim.get('state') != 'pending':
            return 'failed' if error else 'sent'
        active = current['status'] == ACTIVE
        if error:
            attempts = int(current.get('attempts') or 0) + 1
            fields = {'attempts': attempts}
            if error.uncertain:
                fields.update(send_claim={**claim, 'state': 'uncertain'}, hold_reason='smtp_outcome_unknown',
                              last_error='SMTP submission outcome is unknown')
            elif error.permanent or attempts >= MAX_ATTEMPTS:
                fields.update(send_claim={**claim, 'state': 'rejected'}, last_error='SMTP submission rejected')
                if active:
                    fields['status'] = 'failed'
                if error.recipient_rejected:
                    await _msgs.insert({**message, 'direction': 'bounce', 'message_id': None,
                                        'hard': True, 'reason': 'smtp_rejected'}, session=session)
                    await add_suppression(enr['user_id'], enr['email'], 'hard_bounce', 'bounce', session=session)
                    hard_bounce = True
            else:
                fields.update(send_claim={**claim, 'state': 'retry'}, last_error='SMTP temporarily rejected submission')
                if active:
                    fields['next_send_at'] = now + timedelta(minutes=15 * attempts)
        else:
            await _msgs.insert({**message, 'message_id': mid, 'direction': 'out', 'subject': str(msg['Subject'])},
                               session=session)
            nxt = idx + 1
            fields = {'send_claim': None, 'step_index': nxt, 'last_message_id': mid, 'attempts': 0,
                      'last_sent_at': now, 'last_error': None}
            if active and nxt >= len(seq['steps']):
                fields['status'] = 'completed'
            elif active:
                fields['next_send_at'] = now + timedelta(days=seq['steps'][nxt]['delay_days'])
        await _enr.update(enr['_id'], fields, session=session)
    if hard_bounce:
        await check_auto_pause(box['_id'])
    return 'failed' if error else 'sent'


def held_send(enrollment: dict, now: datetime) -> dict | None:
    claim = enrollment.get('send_claim') or {}
    if claim.get('state') == 'uncertain':
        return claim
    if claim.get('state') == 'pending' and claim['attempted_at'] <= now - SEND_CLAIM_TIMEOUT:
        return claim
    return None


async def resolve_held_send(owner_id: str, enrollment_id: str, action: str, attempted_at: datetime) -> None:
    now = datetime.utcnow()
    async with _engine.session() as session, session.begin():
        enrollment = await _enr.get(_id=enrollment_id, user_id=owner_id, session=session)
        if not enrollment:
            raise LookupError('Enrollment not found')
        claim = held_send(enrollment, now)
        if not claim or claim['attempted_at'] != attempted_at or enrollment['status'] != ACTIVE:
            raise OutreachError('This send changed. Reload the sequence and review it again.')
        fields = {'send_claim': None, 'hold_reason': None, 'last_error': None, 'next_send_at': None}
        if action == 'stop':
            fields.update(status='stopped', stopped_at=now)
        elif action == 'retry':
            fields.update(next_send_at=now)
        else:
            sequence = await _seqs.get(_id=enrollment['sequence_id'], user_id=owner_id, session=session)
            if not sequence:
                raise LookupError('Sequence not found')
            await _msgs.insert({
                'enrollment_id': enrollment_id, 'mailbox_id': claim['mailbox_id'], 'user_id': owner_id,
                'message_id': claim['message_id'], 'step': claim['step'], 'direction': 'out',
                'created_at': claim['attempted_at'],
            }, session=session)
            fields.update(step_index=claim['step'] + 1, last_sent_at=claim['attempted_at'],
                          last_message_id=claim['message_id'], attempts=0, status='stopped', stopped_at=now)
        await _enr.update(enrollment_id, fields, session=session)
        await audit.record(owner_id, 'outreach_send_resolved', session=session, resolution=action,
                           sequence_id=enrollment['sequence_id'], step=claim['step'])


# ------------------------------------------------------------------ control + stats
async def set_sequence_status(user_id: str, seq_id: str, status: str) -> dict:
    seq = await get_owned(_seqs, seq_id, user_id)
    if status == ACTIVE:
        if not seq.get("mailbox_id"):
            raise OutreachError("choose a mailbox before starting")
        box = await _boxes.get(_id=seq["mailbox_id"])
        if not box or box.get("paused"):
            raise OutreachError("the mailbox is paused or missing")
        configuration_error = p3_settings.sending_configuration_error()
        if configuration_error:
            raise OutreachError(configuration_error)
    return await _seqs.update(seq_id, {"status": status})


async def stop_enrollments_for(user_id: str, email: str, status: str) -> int:
    n = 0
    for e in await _enr.find(_enr.model.user_id == user_id, _enr.model.email == email.lower()):
        if e["status"] == ACTIVE:
            await _enr.update(e["_id"], {"status": status, "stopped_at": datetime.utcnow()})
            n += 1
    return n


async def sequence_stats(seq: dict) -> dict:
    enrollments = await _enr.find(_enr.model.sequence_id == seq["_id"])
    by_id = {e["_id"] for e in enrollments}
    msgs = await _msgs.find(_msgs.model.enrollment_id.in_(list(by_id))) if by_id else []
    steps = [{"step": i + 1, "sent": 0, "replies": 0, "bounces": 0, "unsubscribes": 0, "opens": 0}
             for i in range(len(seq["steps"]))]
    contacted = set()
    for m in msgs:
        i = int(m.get("step") or 0)
        if i >= len(steps):
            continue
        d = m["direction"]
        if d == "out":
            steps[i]["sent"] += 1
            contacted.add(m["enrollment_id"])
        elif d == "reply":
            steps[i]["replies"] += 1
        elif d == "bounce":
            steps[i]["bounces"] += 1
        elif d == "unsubscribe":
            steps[i]["unsubscribes"] += 1
        elif d == "open":
            steps[i]["opens"] += 1
    for s in steps:
        s["reply_rate"] = round(s["replies"] / s["sent"], 4) if s["sent"] else 0.0
    replied = sum(s["replies"] for s in steps)
    status_counts: dict[str, int] = {}
    for e in enrollments:
        status_counts[e["status"]] = status_counts.get(e["status"], 0) + 1
    return {
        "enrolled": len(enrollments), "contacted": len(contacted), "replies": replied,
        "reply_rate": round(replied / len(contacted), 4) if contacted else 0.0,
        "bounces": sum(s["bounces"] for s in steps), "unsubscribes": sum(s["unsubscribes"] for s in steps),
        "opens": sum(s["opens"] for s in steps) if seq.get("track_opens") else None,
        "statuses": status_counts, "steps": steps,
    }
