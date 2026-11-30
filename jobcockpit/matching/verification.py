"""Live-Verifikation von Stellenanzeigen (T06, tasks/PHASE2.md).

Nur Arbeitgeber-Karriereseiten oder offizielle Bewerbungssysteme (ATS) gelten
als Nachweis dafuer, dass eine Anzeige aktuell existiert. Aggregatoren,
Jobboersen, PDFs und Mails sind reine Entdeckungshilfen. Jede Anzeige traegt
den Status verifiziert oder nicht verifiziert; nicht verifizierte Stellen
werden nicht als Treffer berichtet und scheitern am harten Gate (Grund 1).

Die Bewertung ist eine deterministische Funktion ohne Netzwerkzugriff: Sie
nutzt ausschliesslich URL, Quellenangabe und den gespeicherten
Verifikationszeitpunkt. Naive und zeitbewusste Zeitpunkte werden ueber
``jobcockpit.matching.timestamps`` vergleichbar gemacht.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from jobcockpit.matching.application_route import (
    AGGREGATOR_HOSTS,
    ats_route_for_url,
    host_of,
    is_aggregator_url,
)
from jobcockpit.matching.timestamps import hours_between

#: Standard-Gueltigkeit einer Verifikation in Stunden (PHASE2: 'aktuell
#: verifiziert'). Konfigurierbar ueber den Parameter ``max_age_hours``.
DEFAULT_MAX_VERIFICATION_AGE_HOURS = 72

#: Quellenangaben, die auf eine reine Entdeckungshilfe deuten (PDF, Mail).
DISCOVERY_SOURCE_MARKERS: tuple[str, ...] = (
    "pdf",
    "mail",
    "email",
    "manuell",
    "aggregator",
    "jobboerse",
    "job boerse",
)


class VerificationStatus(Enum):
    """Verifikationsstatus einer Anzeige (PHASE2.md).

    Attribute:
        VERIFIZIERT: Die exakte Anzeige ist aktuell auf einem Nachweispfad
            (Karriereseite oder ATS) bestaetigt.
        NICHT_VERIFIZIERT: Kein aktueller Nachweis; die Stelle darf nicht als
            Treffer berichtet werden.
    """

    VERIFIZIERT = "verifiziert"
    NICHT_VERIFIZIERT = "nicht verifiziert"


@dataclass(frozen=True)
class VerificationAssessment:
    """Bewertung der Live-Verifikation einer Anzeige.

    Attribute:
        status: verifiziert oder nicht verifiziert.
        reason: Menschenlesbare Begruendung inkl. Textstelle/Quelle.
        proof_url: Nachweis-URL bei verifiziert, sonst None.
        is_discovery_only: True, wenn Quelle nur Entdeckungshilfe ist.
    """

    status: VerificationStatus
    reason: str
    proof_url: str | None = None
    is_discovery_only: bool = False

    @property
    def is_verified(self) -> bool:
        """True, wenn die Anzeige als aktuell verifiziert gilt."""
        return self.status is VerificationStatus.VERIFIZIERT


def is_proof_host(url: str) -> bool:
    """Prueft, ob eine URL als Nachweispfad gelten kann.

    Nachweispfade sind das bekannte Bewerbungssystem (ATS) oder eine fremde
    Arbeitgeber-Domain, die nicht als Aggregator gefuehrt wird.

    Args:
        url: Anzeige-URL.

    Returns:
        True bei ATS oder Nicht-Aggregator-Host mit Host-Angabe.
    """
    host = host_of(url)
    if not host:
        return False
    if ats_route_for_url(url) is not None:
        return True
    return not is_aggregator_url(url)


def is_discovery_only_source(url: str, source_name: str | None) -> bool:
    """Prueft, ob die Entdeckungsquelle nur ein Hinweis ohne Nachweis ist.

    Args:
        url: Anzeige-URL.
        source_name: Name der Quelle (z. B. 'LinkedIn', 'PDF-Import').

    Returns:
        True bei Aggregator-Host oder Quellenangabe mit PDF-/Mail-/Boersen-
        Hinweis.
    """
    if is_aggregator_url(url):
        return True
    if not source_name:
        return False
    lowered = source_name.casefold()
    return any(marker in lowered for marker in DISCOVERY_SOURCE_MARKERS)


def assess_verification(
    url: str | None,
    source_name: str | None = None,
    verified_at: datetime | None = None,
    now: datetime | None = None,
    max_age_hours: int = DEFAULT_MAX_VERIFICATION_AGE_HOURS,
) -> VerificationAssessment:
    """Bestimmt den Verifikationsstatus einer Anzeige deterministisch.

    Args:
        url: Anzeige-URL oder None.
        source_name: Name der Entdeckungsquelle oder None.
        verified_at: Zeitpunkt der letzten Live-Verifikation oder None.
        now: Referenzzeitpunkt; None prueft die Aktualitaet nicht.
        max_age_hours: Maximale Alter einer Verifikation in Stunden.

    Returns:
        VerificationAssessment mit Status, Begruendung und Nachweis-URL.

    Raises:
        ValueError: Wenn ``max_age_hours`` negativ ist.
    """
    if max_age_hours < 0:
        raise ValueError(
            f"max_age_hours darf nicht negativ sein, ist {max_age_hours}"
        )
    if not url or not url.strip():
        return VerificationAssessment(
            status=VerificationStatus.NICHT_VERIFIZIERT,
            reason="keine Anzeige-URL gespeichert; Nachweis nicht moeglich",
        )
    cleaned = url.strip()
    discovery_only = is_discovery_only_source(cleaned, source_name)
    if discovery_only:
        blocked = ", ".join(sorted(AGGREGATOR_HOSTS))
        return VerificationAssessment(
            status=VerificationStatus.NICHT_VERIFIZIERT,
            reason=(
                f"Quelle {source_name or host_of(cleaned) or cleaned} ist nur "
                "eine Entdeckungshilfe (Aggregator, Jobboerse, PDF oder Mail); "
                f"Nachweis nur auf Karriereseite oder ATS (Blockliste: {blocked})"
            ),
            is_discovery_only=True,
        )
    if not is_proof_host(cleaned):
        return VerificationAssessment(
            status=VerificationStatus.NICHT_VERIFIZIERT,
            reason=f"Host {host_of(cleaned)} ist kein Nachweispfad",
        )
    if verified_at is None:
        return VerificationAssessment(
            status=VerificationStatus.NICHT_VERIFIZIERT,
            reason="Anzeige wurde noch nicht live verifiziert",
        )
    if now is not None:
        # Crawl-Zeiten sind aware UTC, UI- und Testwerte oft naive Lokalzeit:
        # der Vergleich normalisiert beide Seiten, sonst bricht die Subtraktion.
        age_hours = hours_between(verified_at, now)
        if age_hours < 0:
            return VerificationAssessment(
                status=VerificationStatus.NICHT_VERIFIZIERT,
                reason=(
                    "Verifikationszeitpunkt liegt in der Zukunft "
                    f"({verified_at.isoformat()})"
                ),
            )
        if age_hours > max_age_hours:
            return VerificationAssessment(
                status=VerificationStatus.NICHT_VERIFIZIERT,
                reason=(
                    f"Verifikation vom {verified_at.isoformat()} ist "
                    f"{age_hours:.0f} h alt und damit aelter als "
                    f"{max_age_hours} h"
                ),
            )
    return VerificationAssessment(
        status=VerificationStatus.VERIFIZIERT,
        reason=(
            f"Anzeige ist auf dem Nachweispfad {cleaned} am "
            f"{verified_at.isoformat()} verifiziert"
        ),
        proof_url=cleaned,
    )
