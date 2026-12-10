"""Local checks that need no third party: syntax, disposable domains, role accounts and DNS MX."""
from __future__ import annotations

import re
from dataclasses import dataclass

import dns.exception
import dns.resolver  # dnspython

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")

# Mailbox names that reach a team or a shared inbox, not a person. Risky to mail and convert worse.
ROLE_LOCALS = frozenset(
    {
        "admin", "administrator", "info", "contact", "sales", "support", "help", "hello", "office", "billing",
        "accounts", "accounting", "hr", "jobs", "careers", "press", "media", "marketing", "team", "enquiries",
        "inquiries", "webmaster", "postmaster", "abuse", "noreply", "no-reply", "donotreply", "privacy", "legal",
        "security", "service", "feedback", "mail", "orders", "booking", "reception",
    }
)

# A short list of well-known throwaway providers. Not exhaustive; paid providers cover the long tail.
DISPOSABLE_DOMAINS = frozenset(
    {
        "mailinator.com", "guerrillamail.com", "guerrillamail.net", "10minutemail.com", "10minutemail.net",
        "tempmail.com", "temp-mail.org", "throwawaymail.com", "yopmail.com", "trashmail.com", "getnada.com",
        "sharklasers.com", "maildrop.cc", "dispostable.com", "fakeinbox.com", "mintemail.com", "mohmal.com",
        "mailnesia.com", "spamgourmet.com", "tempinbox.com", "emailondeck.com", "moakt.com", "tmpmail.org",
    }
)


def is_valid_syntax(email: str) -> bool:
    email = (email or "").strip()
    return bool(email) and len(email) <= 254 and bool(_EMAIL_RE.match(email)) and ".." not in email


def split_email(email: str) -> tuple[str, str]:
    local, _, domain = (email or "").strip().rpartition("@")
    return local.lower(), domain.lower()


def is_disposable(domain: str) -> bool:
    domain = (domain or "").lower()
    return domain in DISPOSABLE_DOMAINS or any(domain.endswith("." + d) for d in DISPOSABLE_DOMAINS)


def is_role_account(local: str) -> bool:
    return (local or "").lower().split('+', 1)[0] in ROLE_LOCALS


def get_mx_records(domain: str) -> list[str]:
    """MX hostnames, preserving the empty exchange of a Null MX."""
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=5)
        return [str(r.exchange).rstrip(".") for r in sorted(answers, key=lambda r: r.preference)]
    except dns.resolver.NXDOMAIN:
        return []


@dataclass(frozen=True)
class MailRoute:
    host: str | None
    method: str
    reason: str
    inconclusive: bool = False


def get_mail_route(domain: str) -> MailRoute:
    try:
        hosts = get_mx_records(domain)
    except dns.resolver.NoAnswer:
        # RFC 5321 implicit MX applies only in the absence of an MX RRset.
        temporary_failure = False
        for kind in ('A', 'AAAA'):
            try:
                if dns.resolver.resolve(domain, kind, lifetime=5):
                    return MailRoute(domain, 'dns_implicit_mx', 'Implicit mail route found')
            except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
                continue
            except dns.exception.DNSException:
                temporary_failure = True
        if temporary_failure:
            return MailRoute(None, 'dns_implicit_mx', 'Mail routing DNS lookup did not complete', True)
    except dns.exception.DNSException:
        return MailRoute(None, 'dns_mx', 'Mail routing DNS lookup did not complete', True)
    else:
        if hosts and hosts[0]:
            return MailRoute(hosts[0], 'dns_mx', 'MX record found')
        if hosts:
            return MailRoute(None, 'dns_mx', 'Null MX indicates that the domain does not receive mail')
    return MailRoute(None, 'dns_mx', 'No MX or implicit mail route was found')
