"""Aufnahmeservice: manuell, HTML-Datei, JSON-Datei (I03).

Der IngestionService kombiniert Rohquelle, Extraktion, Normalisierung und
Duplikatpruefung zu einem IngestionResult. Er arbeitet ausschliesslich lokal:
keine HTTP-Anfrage, kein Browserzugriff, keine Abhaengigkeit ausserhalb der
Standardbibliothek.

Fehlerpfad: Rohquellen-/Extraktions-/Normalisierungsfehler werden als Typen
aus jobcockpit.ingestion.exceptions nach oben gereicht, nie verschluckt.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from jobcockpit.ingestion.duplicates import DuplicateCandidate, DuplicateIndex
from jobcockpit.ingestion.extraction import (
    ExtractedFields,
    extract_html_fields,
    extract_json_fields,
    extract_mapping_fields,
)
from jobcockpit.ingestion.normalization import NormalizedJob, normalize_job
from jobcockpit.ingestion.raw_source import (
    RawSource,
    html_file_source,
    json_file_source,
    manual_source,
)


@dataclass
class IngestionResult:
    """Komplettes Ergebnis einer Aufnahme.

    Attribute:
        raw_source: Unveraenderte Rohquelle mit Fingerprint und Provenienz.
        normalized: Normalisierte Jobdaten mit Feldprovenienz und Warnungen.
        duplicate: Duplikatkandidat gegen bekannte Aufnahmen oder None.
    """

    raw_source: RawSource
    normalized: NormalizedJob
    duplicate: DuplicateCandidate | None


class IngestionService:
    """Netzwerkfreier Aufnahme-Service fuer manuelle und lokale Quelldateien.

    Jede Aufnahme wird gegen den internen DuplicateIndex geprueft und danach
    dort registriert, sodass spaetere Aufnahmen dieselben Inhalte als Duplikat
    erkennen.
    """

    def __init__(self, duplicate_index: DuplicateIndex | None = None) -> None:
        """Initialisiert den Service, optional mit fremdem Duplikatindex.

        Args:
            duplicate_index: Vorhandener Index (z. B. aus Persistenz);
                Default ist ein frischer, leerer Index.
        """
        self._index = duplicate_index or DuplicateIndex()

    @property
    def duplicate_index(self) -> DuplicateIndex:
        """Liefert den verwendeten Duplikatindex."""
        return self._index

    def ingest_manual(
        self,
        payload: dict[str, Any],
        provider: str,
        url: str = "",
        retrieved_at: datetime | None = None,
    ) -> IngestionResult:
        """Nimmt manuell eingegebene strukturierte Daten auf.

        Args:
            payload: Fachlicher Dict; 'title' ist Pflicht, 'company' fehlt
                mit Warnung und Anbieter-Fallback.
            provider: Anbieter der manuellen Eingabe.
            url: Optionale exakte URL der Stelle.
            retrieved_at: Optionale tz-bewusste Abrufzeit.

        Returns:
            IngestionResult aus Rohquelle, Normalisierung und Duplikatbefund.

        Raises:
            SourceValidationError: Wenn Pflichtfelder fehlen, die URL ungueltig
                ist oder die Abrufzeit keine Zeitzone traegt.
        """
        raw = manual_source(payload, url=url, provider=provider,
                            retrieved_at=retrieved_at)
        extracted = extract_mapping_fields(payload, "manual")
        return self._finish(raw, extracted)

    def ingest_html_file(
        self,
        path: Path,
        url: str,
        provider: str,
        retrieved_at: datetime | None = None,
    ) -> IngestionResult:
        """Nimmt eine lokal gespeicherte HTML-Seite auf.

        Args:
            path: Pfad zur .html/.htm-Datei.
            url: Exakte URL, von der die Seite stammt.
            provider: Anbieter der Quelle.
            retrieved_at: Optionale tz-bewusste Abrufzeit.

        Returns:
            IngestionResult aus Rohquelle, Normalisierung und Duplikatbefund.

        Raises:
            RawFileError: Wenn die Datei fehlt, leer oder falsch typisiert ist.
            SourceValidationError: Wenn URL/Anbieter fehlen oder der Titel
                nach der Extraktion fehlt.
            ExtractionError: Wenn das HTML nicht parsebar ist.
        """
        raw = html_file_source(path, url=url, provider=provider,
                               retrieved_at=retrieved_at)
        extracted = extract_html_fields(raw.content, raw.provider, raw.url)
        return self._finish(raw, extracted)

    def ingest_json_file(
        self,
        path: Path,
        url: str,
        provider: str,
        retrieved_at: datetime | None = None,
    ) -> IngestionResult:
        """Nimmt eine lokal gespeicherte JSON-Datei auf.

        Args:
            path: Pfad zur .json-Datei.
            url: Exakte URL, von der die Datei stammt.
            provider: Anbieter der Quelle.
            retrieved_at: Optionale tz-bewusste Abrufzeit.

        Returns:
            IngestionResult aus Rohquelle, Normalisierung und Duplikatbefund.

        Raises:
            RawFileError: Wenn die Datei fehlt, leer, falsch typisiert oder
                das JSON nicht parsebar ist.
            SourceValidationError: Wenn URL/Anbieter fehlen oder der Titel
                nach der Extraktion fehlt.
            ExtractionError: Wenn die JSON-Wurzel kein Objekt ist.
        """
        raw = json_file_source(path, url=url, provider=provider,
                               retrieved_at=retrieved_at)
        extracted = extract_json_fields(raw.content)
        return self._finish(raw, extracted)

    def _finish(
        self, raw: RawSource, extracted: ExtractedFields
    ) -> IngestionResult:
        """Normalisiert, prueft Duplikate und registriert die Aufnahme.

        Args:
            raw: Validierte Rohquelle.
            extracted: Zugehoerige Rohextraktion.

        Returns:
            Vollstaendiges IngestionResult.

        Raises:
            SourceValidationError: Wenn die Normalisierung Pflichtfelder vermisst.
        """
        normalized = normalize_job(extracted, raw)
        duplicate = self._index.find(
            fingerprint=raw.fingerprint,
            external_job_id=normalized.external_job_id,
            url=normalized.url,
        )
        self._index.register(
            ref=raw.fingerprint[:16],
            fingerprint=raw.fingerprint,
            external_job_id=normalized.external_job_id,
            url=normalized.url,
        )
        return IngestionResult(
            raw_source=raw, normalized=normalized, duplicate=duplicate
        )
