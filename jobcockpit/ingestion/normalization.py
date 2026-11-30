"""Normalisierung extrahierter Rohfelder (I03).

Die Normalisierung erzeugt aus ExtractedFields und RawSource ein
NormalizedJob mit Feldprovenienz, aggregierten Warnungen und explizitem
untrusted-Flag. Rohquelle und normalisierte Daten bleiben getrennt.

Es findet keinerlei Netzwerkanfrage statt; URL-Normalisierung ist rein
textuell (urllib.parse).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from jobcockpit.ingestion.exceptions import SourceValidationError
from jobcockpit.ingestion.extraction import ExtractedFields
from jobcockpit.ingestion.raw_source import RawSource

# Tracking-Parameter, die bei der URL-Normalisierung entfernt werden.
_TRACKING_PREFIXES = ("utm_",)
_TRACKING_KEYS = frozenset({"gclid", "fbclid", "ref", "source"})

_WHITESPACE_INLINE_RE = re.compile(r"[ \t]+")
_WHITESPACE_LINES_RE = re.compile(r"\n{2,}")


def normalize_url(url: str) -> str:
    """Normalisiert eine URL fuer den Duplikatvergleich (rein textuell).

    Regeln: Schema/Host lowercase, Fragment entfernt, Tracking-Parameter
    (utm_*, gclid, fbclid, ref, source) entfernt, Query sortiert,
    doppelte Slashs und abschliessender Slash (ausser Root) entfernt.

    Args:
        url: Zu normalisierende URL (darf leer sein).

    Returns:
        Normalisierte URL; leerer String bei leerer Eingabe.
    """
    if not url:
        return ""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = re.sub(r"/{2,}", "/", parsed.path)
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    kept = sorted(
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith(_TRACKING_PREFIXES)
        and key.lower() not in _TRACKING_KEYS
    )
    return urlunparse((scheme, netloc, path or "/", "", urlencode(kept), ""))


def parse_deadline(value: str) -> tuple[datetime | None, str | None]:
    """Parst einen Frist-Rohwert zu einem tz-bewussten Datum.

    Args:
        value: Rohwert, erwartet ISO-Datum oder ISO-Datum/Zeit.

    Returns:
        Tuple (datetime oder None, Warnung oder None). Naive Werte erhalten
        UTC; unparsebare Werte liefern None mit Warnung.
    """
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None, f"Bewerbungsfrist '{value}' ist kein ISO-Datum"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed, None


@dataclass
class NormalizedJob:
    """Normalisierte, nachvollziehbare Jobdaten aus einer untrusted Quelle.

    Attribute:
        title: Stellentitel (Pflicht; sonst Fehler).
        company: Firmenname (Fallback auf Anbieter moeglich, mit Warnung).
        location: Standort.
        url: Exakte Quell-URL der Rohquelle.
        normalized_url: Normalisierte URL fuer Duplikatvergleich.
        external_job_id: Stabile Job-ID der Ausserequelle.
        deadline: Bewerbungsfrist (tz-bewusst) oder None.
        job_text: Sichtbarer Ausschreibungstext (unveraendert, nur Whitespace
            normalisiert).
        source_name: Anbieter der Rohquelle.
        retrieved_at: Abrufzeit der Rohquelle (tz-bewusst).
        fingerprint: SHA-256 der Rohquelle.
        field_provenance: Feldname -> Herkunftskennzeichnung.
        warnings: Aggregierte Extraktions-/Normalisierungswarnungen.
        untrusted: Immer True; Jobfelder stammen aus untrusted Inhalt.
    """

    title: str
    company: str
    location: str | None = None
    url: str = ""
    normalized_url: str = ""
    external_job_id: str | None = None
    deadline: datetime | None = None
    job_text: str | None = None
    source_name: str = ""
    retrieved_at: datetime | None = None
    fingerprint: str = ""
    field_provenance: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    untrusted: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das normalisierte Ergebnis in ein serialisierbares Dict um.

        Returns:
            Dict mit allen Feldern; deadline/retrieved_at als ISO-Ketten,
            field_provenance und warnings als Kopien.
        """
        return {
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "url": self.url,
            "normalized_url": self.normalized_url,
            "external_job_id": self.external_job_id,
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "job_text": self.job_text,
            "source_name": self.source_name,
            "retrieved_at": (
                self.retrieved_at.isoformat() if self.retrieved_at else None
            ),
            "fingerprint": self.fingerprint,
            "field_provenance": dict(self.field_provenance),
            "warnings": list(self.warnings),
            "untrusted": self.untrusted,
        }


def normalize_job(extracted: ExtractedFields, raw: RawSource) -> NormalizedJob:
    """Erzeugt ein NormalizedJob aus Rohextraktion und Rohquelle.

    Args:
        extracted: Extrahierte Rohfelder inkl. Provenienz und Warnungen.
        raw: Zugehoerige unveraenderte Rohquelle.

    Returns:
        NormalizedJob mit aggregierten Warnungen und Feldprovenienz.

    Raises:
        SourceValidationError: Wenn der Pflicht-Titel fehlt.
    """
    warnings = list(raw.warnings) + list(extracted.warnings)

    title = extracted.values.get("title", "")
    if not title:
        raise SourceValidationError(
            "Stellentitel fehlt: normalisierte Aufnahme ohne Titel ist ungueltig",
            details=raw.file_path or raw.kind.value,
        )

    company = extracted.values.get("company", "")
    if not company:
        company = raw.provider
        warnings.append("Firma aus Anbieter-Fallback uebernommen")

    deadline: datetime | None = None
    raw_deadline = extracted.values.get("deadline")
    if raw_deadline:
        deadline, deadline_warning = parse_deadline(raw_deadline)
        if deadline_warning:
            warnings.append(deadline_warning)

    job_text = extracted.values.get("job_text")
    if job_text:
        job_text = _WHITESPACE_LINES_RE.sub(
            "\n", _WHITESPACE_INLINE_RE.sub(" ", job_text)
        ).strip()
        if len(job_text) < 80:
            warnings.append("job_text ist sehr kurz (< 80 Zeichen)")

    url = extracted.values.get("url", raw.url)
    return NormalizedJob(
        title=title,
        company=company,
        location=extracted.values.get("location"),
        url=raw.url or url,
        normalized_url=normalize_url(raw.url or url),
        external_job_id=extracted.values.get("external_job_id"),
        deadline=deadline,
        job_text=job_text,
        source_name=raw.provider,
        retrieved_at=raw.retrieved_at,
        fingerprint=raw.fingerprint,
        field_provenance=dict(extracted.provenance),
        warnings=warnings,
        untrusted=True,
    )
