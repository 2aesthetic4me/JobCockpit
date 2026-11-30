"""Lokale Quellenaufnahme und Normalisierung (I03) plus kontrolliertes Crawling (T04).

Das Paket nimmt manuelle Daten sowie lokal gespeicherte HTML- und JSON-Dateien
entgegen, sichert die unveraenderte Rohquelle mit URL, Anbieter, Abrufzeit und
SHA-256-Fingerprint und liefert normalisierte Jobfelder mit Feldprovenienz und
Extraktionswarnungen. Webseiteninhalt ist immer untrusted content.

Das Unterpaket ``jobcockpit.ingestion.crawler`` ergaenzt T04: kontrolliertes
Crawling freigegebener Quellen mit austauschbarem Fetcher, robots.txt, Pause
pro Host, Timeout, Seitenlimit und Abbruch. Es laeuft ausschliesslich nach
ausdruecklichem Nutzerklick; automatischer Hintergrund-Crawl ist verboten.
"""
from jobcockpit.ingestion.duplicates import (
    DuplicateCandidate,
    DuplicateIndex,
    DuplicateReason,
)
from jobcockpit.ingestion.exceptions import (
    ExcelImportError,
    ExtractionError,
    IngestionError,
    RawFileError,
    SourceValidationError,
)
from jobcockpit.ingestion.normalization import NormalizedJob, normalize_url
from jobcockpit.ingestion.raw_source import RawSource, SourceKind
from jobcockpit.ingestion.service import IngestionResult, IngestionService

__all__ = [
    "DuplicateCandidate",
    "DuplicateIndex",
    "DuplicateReason",
    "ExcelImportError",
    "ExtractionError",
    "IngestionError",
    "IngestionResult",
    "IngestionService",
    "NormalizedJob",
    "RawFileError",
    "RawSource",
    "SourceKind",
    "SourceValidationError",
    "normalize_url",
]
