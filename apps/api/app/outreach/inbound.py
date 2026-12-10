"""Inbound mail: reply threading, DSN bounce parsing and auto-reply filtering, driven by IMAP polling."""
from __future__ import annotations

import email
import re
import uuid
from datetime import datetime
from email import policy
from email.message import Message
from hashlib import sha256

from app.core.logger import logger
from app.db.models import TABLES
from app.outreach import service
from app.outreach.ports import ports

_boxes = TABLES["outreach_mailboxes"]
_enr = TABLES["outreach_enrollments"]
_msgs = TABLES["outreach_messages"]

_MSGID = re.compile(r"<[^<>\s]+>")
_AUTO_SUBJECT = re.compile(r"^\s*(auto(matic)?[ -]?reply|automatische antwort|out of office|autoreply|auto:)", re.I)
_STATUS = re.compile(r"^Status:\s*([245])\.\d+\.\d+", re.I | re.M)
_FINAL_RCPT = re.compile(r"^(?:Final|Original)-Recipient:\s*(?:rfc822;)?\s*(\S+)", re.I | re.M)


def message_ids(value: str | None) -> list[str]:
    return _MSGID.findall(value or "")


def is_auto_reply(msg: Message) -> bool:
    if (msg.get("Auto-Submitted") or "no").strip().lower() != "no":
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("X-Auto-Response-Suppress"):
        return True
    if (msg.get("Precedence") or "").strip().lower() in ("bulk", "auto_reply", "junk", "list"):
        return True
    return bool(_AUTO_SUBJECT.match(str(msg.get("Subject") or "")))


def parse_dsn(msg: Message) -> dict | None:
    """Return {hard, original_ids, recipient} for a delivery-status notification, else None."""
    sender = str(msg.get("From") or "").lower()
    report = msg.get_content_type() == "multipart/report" and "delivery-status" in str(msg.get_param("report-type") or "")
    if not (report or "mailer-daemon" in sender or "postmaster" in sender):
        return None
    status_text, original_ids, recipient = "", [], None
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "message/delivery-status":
            status_text += "\n".join(str(p) for p in part.get_payload())
        elif ctype in ("message/rfc822", "text/rfc822-headers"):
            payload = part.get_payload()
            inner = payload[0] if isinstance(payload, list) and payload else None
            raw = str(inner) if inner is not None else str(payload)
            original_ids += message_ids("\n".join(ln for ln in raw.splitlines() if ln.lower().startswith("message-id")))
    if not status_text:  # non-standard bounce: look in the body for an SMTP status
        body = msg.get_body(preferencelist=("plain",))
        status_text = body.get_content() if body else ""
    m = _STATUS.search(status_text)
    if not m and not report:
        if not re.search(r"\b5\d\d[ -]5?\.?\d?", status_text):
            return None
    r = _FINAL_RCPT.search(status_text)
    recipient = r.group(1).lower() if r else None
    original_ids += message_ids(msg.get("In-Reply-To")) + message_ids(msg.get("References"))
    hard = bool(m and m.group(1) == "5") or (m is None and bool(re.search(r"\b5\d\d\b", status_text)))
    return {"hard": hard, "original_ids": original_ids, "recipient": recipient}


async def _find_out(mids: list[str], box_id: str) -> dict | None:
    for mid in mids:
        hit = await _msgs.get(message_id=mid, direction='out', mailbox_id=box_id)
        if hit:
            return hit
    return None


async def process_message(box: dict, raw: bytes, now: datetime) -> str:
    """Handle one inbound message. Returns one of: reply, hard_bounce, soft_bounce, auto_reply, ignored."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    record_id = sha256(box['_id'].encode() + b':' + raw).hexdigest()
    dsn = parse_dsn(msg)
    if dsn:
        out = await _find_out(dsn['original_ids'], box['_id'])
        if not out:
            return "ignored"
        enr = await _enr.get(_id=out["enrollment_id"])
        if not await service.record_enrollment_message({
            '_id': record_id,
            "enrollment_id": out["enrollment_id"], "mailbox_id": box["_id"], "direction": "bounce",
            "message_id": None, "hard": dsn["hard"], "step": out.get("step", 0), "created_at": now,
            "user_id": out.get("user_id"),
        }, stop_status='bounced' if dsn['hard'] else None):
            return "ignored"
        if dsn["hard"] and enr:
            await service.check_auto_pause(box["_id"])
            await service._emit(enr["user_id"], "outreach.bounce", {"email": enr["email"], "sequence_id": enr["sequence_id"]})
        return "hard_bounce" if dsn["hard"] else "soft_bounce"
    refs = message_ids(msg.get("In-Reply-To")) + message_ids(msg.get("References"))
    out = await _find_out(refs, box['_id'])
    if not out:
        return "ignored"
    if is_auto_reply(msg):
        return "auto_reply"
    mid = (message_ids(msg.get("Message-ID")) or [None])[0]
    if mid and await _msgs.get(message_id=mid, direction='reply', mailbox_id=box['_id']):
        return "ignored"  # already processed (re-poll)
    enr = await _enr.get(_id=out["enrollment_id"])
    if not await service.record_enrollment_message({
        '_id': record_id,
        "enrollment_id": out["enrollment_id"], "mailbox_id": box["_id"], "direction": "reply",
        "message_id": mid, "step": out.get("step", 0), "created_at": now, "user_id": out.get("user_id"),
        "snippet": _snippet(msg),
    }, stop_status='replied'):
        return "ignored"
    if enr:
        await service._emit(enr["user_id"], "outreach.reply", {"email": enr["email"], "sequence_id": enr["sequence_id"]})
    return "reply"


def _snippet(msg: Message) -> str:
    body = msg.get_body(preferencelist=("plain", "html"))
    try:
        text = body.get_content() if body else ""
    except (LookupError, UnicodeDecodeError):
        text = ""
    return " ".join(text.split())[:240]


_polling: set[str] = set()


async def poll_mailbox(box: dict, now: datetime | None = None) -> dict:
    box_id = box['_id']
    if box_id in _polling:
        return {}
    _polling.add(box_id)
    try:
        return await _poll_mailbox(box_id, now)
    finally:
        _polling.discard(box_id)


async def _poll_mailbox(box_id: str, now: datetime | None) -> dict:
    attempted = now or datetime.utcnow()
    token = uuid.uuid4().hex
    box = await _boxes.modify(box_id, lambda doc: {'imap_poll_token': token, 'imap_poll_state': 'pending',
                                                 'imap_checked_at': attempted} if doc.get('imap_host') else {})
    if not box or box.get('imap_poll_token') != token:
        return {}
    last = int(box.get('imap_last_uid') or 0)
    counts: dict[str, int] = {}
    try:
        fetched = await ports.imap.fetch_new(service.mailbox_creds(box), last)
        for uid, raw in sorted(fetched, key=lambda row: row[0]):
            if uid <= last:
                continue
            current = await _boxes.get(_id=box_id)
            if not current or current.get('imap_poll_token') != token:
                return counts
            kind = await process_message(box, raw, attempted)
            counts[kind] = counts.get(kind, 0) + 1
            last = uid
            await _boxes.modify(box_id, lambda doc, cursor=last: {'imap_last_uid': cursor}
                                if doc.get('imap_poll_token') == token else {})
    except Exception:  # noqa: BLE001 - a failed fetch or reply handler cannot record a healthy inbox
        logger.warning('IMAP poll failed for mailbox %s', box_id)
        await _boxes.modify(box_id, lambda doc: {'imap_error': 'Inbound inbox check failed', 'imap_poll_state': 'failed'}
                            if doc.get('imap_poll_token') == token else {})
        return counts
    await _boxes.modify(box_id, lambda doc: {'imap_last_success_at': now or datetime.utcnow(),
                        'imap_poll_state': 'success', 'imap_error': None} if doc.get('imap_poll_token') == token else {})
    return counts


async def poll_all(now: datetime | None = None) -> dict:
    total: dict[str, int] = {}
    for box in await _boxes.find():
        for k, v in (await poll_mailbox(box, now)).items():
            total[k] = total.get(k, 0) + v
    return total
