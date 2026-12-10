"""Phase 3 settings, read from the environment (kept out of core.config so that shared file stays untouched)."""
import ipaddress
import os
import re
from urllib.parse import urlsplit


def _bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes")


POSTAL_ADDRESS_PLACEHOLDER = "[Sender postal address: set OUTREACH_POSTAL_ADDRESS]"


class P3Settings:
    @property
    def public_api_url(self) -> str:
        """Absolute base URL of this API as seen by email recipients (used in unsubscribe links)."""
        return os.getenv("PUBLIC_API_URL", "http://localhost:8000").rstrip("/")

    @property
    def postal_address(self) -> str:
        """Sender postal address printed in every outreach footer (CAN-SPAM/GDPR style identification)."""
        return os.getenv("OUTREACH_POSTAL_ADDRESS", "").strip() or POSTAL_ADDRESS_PLACEHOLDER

    @property
    def inbound_freshness_minutes(self) -> int:
        return max(1, int(os.getenv('OUTREACH_INBOUND_FRESHNESS_MINUTES', '15')))

    @property
    def verification_max_age_days(self) -> int:
        return max(1, int(os.getenv('OUTREACH_VERIFICATION_MAX_AGE_DAYS', '30')))

    def sending_configuration_error(self) -> str | None:
        """Allow loopback development. Hosted campaigns require a public HTTPS origin and postal address."""
        from app.core.config import settings

        try:
            origin = urlsplit(self.public_api_url)
            hostname = (origin.hostname or '').rstrip('.')
            port = origin.port
        except ValueError:
            return 'Configure PUBLIC_API_URL as a public HTTPS unsubscribe origin.'
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        loopback = hostname == 'localhost' or bool(address and address.is_loopback)
        hosted = not loopback or urlsplit(settings.FRONTEND_URL).scheme == 'https' or _bool('OUTREACH_HOSTED')
        if not hosted and origin.scheme in ('http', 'https'):
            return None
        labels = hostname.split('.')
        public = (address.is_global if address else len(labels) > 1
                  and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)
                  and not hostname.endswith(('.localhost', '.local', '.internal', '.test', '.invalid', '.example')))
        if (origin.scheme != 'https' or not public or origin.username is not None or origin.password is not None
                or origin.path not in ('', '/') or origin.query or origin.fragment or port == 0):
            return 'Configure PUBLIC_API_URL as a public HTTPS unsubscribe origin.'
        if self.postal_address == POSTAL_ADDRESS_PLACEHOLDER:
            return 'Configure OUTREACH_POSTAL_ADDRESS before starting a hosted sequence.'
        return None

    @property
    def scheduler_enabled(self) -> bool:
        return _bool("P3_SCHEDULER", "true")

    @property
    def scheduler_interval_seconds(self) -> int:
        return int(os.getenv("P3_SCHEDULER_INTERVAL", "60"))

    @property
    def bounce_pause_threshold(self) -> float:
        return float(os.getenv("OUTREACH_BOUNCE_PAUSE_THRESHOLD", "0.02"))

    @property
    def bounce_pause_min_sent(self) -> int:
        return int(os.getenv("OUTREACH_BOUNCE_MIN_SAMPLE", "20"))

    @property
    def claude_batch_scoring(self) -> bool:
        return _bool("CLAUDE_BATCH_SCORING", "false")

    def platform_key(self, provider: str) -> str:
        return os.getenv(f"{provider.upper()}_API_KEY", "")


p3_settings = P3Settings()
