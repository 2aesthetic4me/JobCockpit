"""Provider routing for locally prepared job applications. No network or paid APIs.

No final browser submission is implemented without live field-schema/receipt tests.
All parsing is strict; unrecognized domains/jobs are rejected rather than guessed.
"""
from __future__ import annotations
from dataclasses import dataclass
from urllib.parse import urlsplit
import re

from .personio import BrowserDraftError, _personio_identity

@dataclass(frozen=True)
class PortalJob:
    provider: str
    host: str
    job_id: str


def identify_portal_job(url: str) -> PortalJob:
    u = urlsplit(url)
    if u.scheme != 'https' or u.username or u.password or u.port or not u.hostname:
        raise BrowserDraftError('Job-URL muss eine gueltige sichere HTTPS-Stelle sein.')
    host = u.hostname.lower()
    if host in ('join.com', 'www.join.com'):
        # Official employer hosted JOIN listing, not the generic JOIN landing page.
        m = re.fullmatch(r'/companies/([a-z0-9][a-z0-9-]*)/(\d+)(?:-[^/]+)?/?', u.path, re.I)
        if not m:
            raise BrowserDraftError('JOIN-Unternehmen oder Stellen-ID fehlt/ist uneindeutig.')
        return PortalJob('join', host, m.group(2))
    # Personio identity check already implements host allowlisting and ID matching.
    domain, job_id = _personio_identity(url)
    return PortalJob('personio', domain, job_id)


def identity(url: str) -> tuple[str, str, str]:
    entry = identify_portal_job(url)
    return entry.provider, entry.host, entry.job_id


def assert_same_job(requested_url: str, observed_url: str) -> PortalJob:
    requested, observed = identify_portal_job(requested_url), identify_portal_job(observed_url)
    if requested.provider != observed.provider or requested.job_id != observed.job_id:
        raise BrowserDraftError('Jobseite/Browserform ist auf eine andere Job-ID gewechselt.')
    if requested.provider == 'personio' and requested.host != observed.host:
        raise BrowserDraftError('Personio-Arbeitgeberhost geaendert; Formular gesperrt.')
    return requested


def require_safe_submission(*, approved_by_user: bool, exact_id: str, observed_url: str,
                            required_fields_filled: bool, documents_attached: bool,
                            blocked_or_unknown_fields: bool, confirmed_receipt: bool) -> bool:
    """Fail-closed receipt gate, not a click helper.

    True means only that user authorization and *already obtained* receipt evidence
    are adequate to record an application as sent. Never assumes that clicking is success.
    """
    job = identify_portal_job(observed_url)
    if not approved_by_user or exact_id != job.job_id:
        return False
    if not required_fields_filled or not documents_attached or blocked_or_unknown_fields:
        return False
    return bool(confirmed_receipt)
