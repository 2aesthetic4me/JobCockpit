"""Duplikatkandidaten der Aufnahme (I03).

Duplikate werden anhand von SHA-256-Fingerprint (exakter Inhalt), externer
Job-ID und normalisierter URL erkannt. Der Index ist rein lokal und
netzwerkfrei; er referenziert fruehere Aufnahmen ueber eine Referenz-Kennung.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from jobcockpit.ingestion.normalization import normalize_url


class DuplicateReason(Enum):
    """Erkennungsgrund eines Duplikats, sortiert nach Beweiskraft.

    Werte:
        FINGERPRINT: identischer Rohinhalt (SHA-256) - exaktes Duplikat.
        EXTERNAL_ID: gleiche externe Job-ID einer Quelle.
        NORMALIZED_URL: gleiche normalisierte URL.
    """

    FINGERPRINT = "FINGERPRINT"
    EXTERNAL_ID = "EXTERNAL_ID"
    NORMALIZED_URL = "NORMALIZED_URL"


# Reihenfolge der Beweiskraft fuer die Grund-Ausgabe.
_REASON_ORDER: tuple[DuplicateReason, ...] = (
    DuplicateReason.FINGERPRINT,
    DuplicateReason.EXTERNAL_ID,
    DuplicateReason.NORMALIZED_URL,
)


@dataclass(frozen=True)
class DuplicateCandidate:
    """Gefundener Duplikatkandidat gegenueber einer bekannten Aufnahme.

    Attribute:
        ref: Referenzkennung der bekannten Aufnahme.
        reasons: Tuple der Erkennungsgruende (nach Beweiskraft sortiert).
    """

    ref: str
    reasons: tuple[DuplicateReason, ...]

    @property
    def is_exact(self) -> bool:
        """True, wenn der Rohinhalt identisch ist (Fingerprint-Treffer)."""
        return DuplicateReason.FINGERPRINT in self.reasons


class DuplicateIndex:
    """Lokaler Index bekannter Aufnahmen fuer den Duplikatvergleich."""

    def __init__(self) -> None:
        """Initialisiert leere Teilindizes fuer Fingerabdruck, ID und URL."""
        self._by_fingerprint: dict[str, str] = {}
        self._by_external_id: dict[str, str] = {}
        self._by_url: dict[str, str] = {}

    def register(
        self,
        ref: str,
        fingerprint: str,
        external_job_id: str | None = None,
        url: str | None = None,
    ) -> None:
        """Meldet eine Aufnahme im Index an.

        Args:
            ref: Referenzkennung der Aufnahme (z. B. Fingerprint-Kuerzel).
            fingerprint: SHA-256 der Rohquelle.
            external_job_id: Optionale externe Job-ID.
            url: Optionale URL (wird normalisiert indexiert).
        """
        self._by_fingerprint[fingerprint] = ref
        if external_job_id:
            self._by_external_id[external_job_id.strip().lower()] = ref
        if url:
            normalized = normalize_url(url)
            if normalized:
                self._by_url[normalized] = ref

    def find(
        self,
        fingerprint: str,
        external_job_id: str | None = None,
        url: str | None = None,
    ) -> DuplicateCandidate | None:
        """Sucht Duplikatkandidaten fuer eine neue Aufnahme.

        Args:
            fingerprint: SHA-256 der neuen Rohquelle.
            external_job_id: Optionale externe Job-ID der neuen Aufnahme.
            url: Optionale URL der neuen Aufnahme.

        Returns:
            DuplicateCandidate mit allen Gruenden oder None bei keinem Treffer.
        """
        hits: list[tuple[DuplicateReason, str]] = []
        if fingerprint in self._by_fingerprint:
            hits.append((DuplicateReason.FINGERPRINT, self._by_fingerprint[fingerprint]))
        if external_job_id:
            key = external_job_id.strip().lower()
            if key in self._by_external_id:
                hits.append((DuplicateReason.EXTERNAL_ID, self._by_external_id[key]))
        if url:
            normalized = normalize_url(url)
            if normalized and normalized in self._by_url:
                hits.append((DuplicateReason.NORMALIZED_URL, self._by_url[normalized]))
        if not hits:
            return None
        hits.sort(key=lambda hit: _REASON_ORDER.index(hit[0]))
        return DuplicateCandidate(
            ref=hits[0][1],
            reasons=tuple(reason for reason, _ in hits),
        )
