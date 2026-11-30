"""Gesehen-Liste (Ledger) und Export als neue Datei (T06).

Das Ledger schreibt jede berichtete Stelle in die Tabelle ``seen_jobs`` mit
Erstdatum, Firma, Titel, Ort, URL, Quelle, Fit-Klasse, Hauptluecke,
Disposition 'Bereits gesehen' und Letztdatum. Ausgeschlossene Stellen werden
nicht als berichtet gespeichert.

Der Export erzeugt immer eine **neue** Datei. Existiert das Ziel bereits, wird
abgelehnt; die vom Nutzer gepflegte Original-Excel bleibt damit unveraendert.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional, Sequence
from urllib.parse import urlsplit

from jobcockpit.matching.eligibility_gate import KnownJobMatch
from jobcockpit.reporting.daily_report import DailyReport
from jobcockpit.storage.seen_jobs import SeenJobRecord, SeenJobStore, fold_text

__all__ = [
    "DISPOSITION_SEEN",
    "LedgerEntry",
    "LedgerExportError",
    "SeenJobLookup",
    "SeenLedger",
    "canonical_url",
    "title_mirror_key",
    "export_ledger",
]

#: Disposition fuer Stellen, die im Tagesbericht berichtet wurden.
DISPOSITION_SEEN = "Bereits gesehen"

#: Erlaubte Exportformate des Ledgers.
_EXPORT_SUFFIXES = (".xlsx", ".csv")

#: Query-Parameter, die keine eigene Stelle kennzeichnen.
_TRACKING_PREFIXES = ("utm_", "ref", "gclid", "fbclid", "share")

#: Geschlechtskuerzel und Fuellwoerter in Stellentiteln.
_TITLE_STOPWORDS = frozenset(
    {
        "m",
        "w",
        "d",
        "x",
        "mwd",
        "mw",
        "der",
        "die",
        "das",
        "und",
        "mit",
        "von",
        "fuer",
        "in",
        "a",
        "b",
    }
)

#: Spaltenreihenfolge des Exports.
_EXPORT_COLUMNS: tuple[str, ...] = (
    "first_seen",
    "company",
    "title",
    "location",
    "url",
    "source",
    "fit_class",
    "main_gap",
    "disposition",
    "last_seen",
)


class LedgerExportError(Exception):
    """Der Ledger-Export wurde sicherheitshalber abgelehnt.

    Args:
        message: Menschlich lesbare Begruendung der Ablehnung.
    """

    def __init__(self, message: str) -> None:
        """Speichert die Ablehnung mit lesbarer Begruendung."""
        super().__init__(message)
        self.message = message


def canonical_url(url: str) -> str:
    """Baut den kanonischen Schluessel einer Anzeige-URL.

    Args:
        url: URL der Stellenanzeige.

    Returns:
        Kleingeschriebener Schluessel ohne Schema, ohne 'www', ohne
        Tracking-Parameter und ohne abschliessenden Schraegstrich. Leer bei
        leerer Eingabe.
    """
    if not url.strip():
        return ""
    parts = urlsplit(url.strip())
    host = (parts.netloc or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    query_pairs = [
        pair
        for pair in parts.query.split("&")
        if pair
        and not pair.lower().startswith(_TRACKING_PREFIXES)
    ]
    path = parts.path.strip("/").casefold()
    key = host
    if path:
        key = f"{key}/{path}"
    if query_pairs:
        key = f"{key}?{'&'.join(sorted(query_pairs))}"
    return key


def title_mirror_key(title: str) -> str:
    """Baut einen schluesselwortunabhaengigen Titelvergleichsschluessel.

    Args:
        title: Stellentitel, zum Beispiel 'Ingenieur Berechnung (m/w/d)'.

    Returns:
        Sortierte, normalisierte Wortfolge; 'Berechnung Ingenieur' und
        'Ingenieur Berechnung (m/w/d)' ergeben denselben Schluessel.
    """
    cleaned = "".join(
        char if char.isalnum() else " " for char in fold_text(title)
    )
    words = sorted(
        word for word in cleaned.split() if word and word not in _TITLE_STOPWORDS
    )
    return " ".join(words)


class SeenJobLookup:
    """Adapter: die Tabelle ``seen_jobs`` als Nachschlagewerk fuer das Gate.

    Args:
        store: Store auf die Tabelle ``seen_jobs``.
    """

    def __init__(self, store: SeenJobStore) -> None:
        """Nimmt den bestehenden Store; es wird nichts geschrieben."""
        self._store = store

    def find_known(
        self, company: str, title: str, url: Optional[str]
    ) -> Optional[KnownJobMatch]:
        """Sucht die Stelle in der Gesehen-Liste.

        Args:
            company: Firmenname der Stelle.
            title: Stellentitel.
            url: Anzeige-URL oder None.

        Returns:
            KnownJobMatch bei einem Treffer, sonst None.
        """
        records = self._store.list_all()
        probe = canonical_url(url or "")
        if probe:
            for record in records:
                if (
                    record.url
                    and canonical_url(record.url) == probe
                    and fold_text(record.company_name) == fold_text(company)
                    and title_mirror_key(record.title) == title_mirror_key(title)
                ):
                    # Eine allgemeine Karriereseite kann viele verschiedene
                    # Stellen enthalten. URL allein beweist keine Dublette.
                    return KnownJobMatch(
                        matched_by="kanonische URL",
                        detail=self._detail(record),
                    )
        exact = self._store.find(company, title)
        if exact is not None:
            return KnownJobMatch(
                matched_by="Firma und Titel", detail=self._detail(exact)
            )
        mirror = title_mirror_key(title)
        company_key = fold_text(company)
        if mirror:
            for record in records:
                if (
                    fold_text(record.company_name) == company_key
                    and title_mirror_key(record.title) == mirror
                ):
                    return KnownJobMatch(
                        matched_by="gespiegelter Titel",
                        detail=f"{record.title} ({self._detail(record)})",
                    )
        return None

    @staticmethod
    def _detail(record: SeenJobRecord) -> str:
        """Formuliert Disposition und Letztdatum eines Treffers."""
        parts = [part for part in (record.disposition, record.last_seen) if part]
        return ", ".join(parts)


@dataclass(frozen=True)
class LedgerEntry:
    """Ein zu speichernder Ledger-Eintrag.

    Args:
        company: Firmenname.
        title: Exakter Stellentitel.
        location: Ort oder leer.
        url: Anzeige-URL oder leer.
        source: Quelle oder leer.
        fit_class: Fit-Klasse als Text.
        main_gap: Wichtigste nicht verpflichtende Luecke oder leer.
        seen_on: Datum der Meldung.
    """

    company: str
    title: str
    location: str
    url: str
    source: str
    fit_class: str
    main_gap: str
    seen_on: date


class SeenLedger:
    """Schreibt berichtete Stellen in die Gesehen-Liste.

    Args:
        store: Store auf die Tabelle ``seen_jobs``.
    """

    def __init__(self, store: SeenJobStore) -> None:
        """Nimmt den bestehenden Store; die Tabelle wird nicht angelegt."""
        self._store = store

    def record(self, entry: LedgerEntry) -> tuple[int, bool]:
        """Speichert eine berichtete Stelle mit Disposition 'Bereits gesehen'.

        Args:
            entry: Ledger-Eintrag der Stelle.

        Returns:
            Tuple aus Zeilen-ID und True nur bei neu angelegtem Eintrag.

        Raises:
            ValueError: Wenn Firma oder Titel leer sind (vom Store gemeldet).
            RepositoryError: Bei SQL-Fehlern.
        """
        day = entry.seen_on.isoformat()
        return self._store.upsert(
            company_name=entry.company,
            title=entry.title,
            location=entry.location or None,
            url=entry.url or None,
            source=entry.source or None,
            fit_class=entry.fit_class or None,
            disposition=DISPOSITION_SEEN,
            note=entry.main_gap or None,
            first_seen=day,
            last_seen=day,
        )

    def record_report(self, report: DailyReport) -> int:
        """Speichert alle Stellen eines Tagesberichts.

        Args:
            report: Fertiger Tagesbericht.

        Returns:
            Anzahl geschriebener Stellen. Ausgeschlossene Stellen fehlen im
            Bericht und werden deshalb nie gespeichert.
        """
        seen_on = date.fromisoformat(report.report_date)
        count = 0
        for entry in report.entries:
            self.record(
                LedgerEntry(
                    company=entry.company,
                    title=entry.title,
                    location=entry.location,
                    url=entry.url,
                    source=entry.source,
                    fit_class=entry.fit_class,
                    main_gap=entry.main_gap,
                    seen_on=seen_on,
                )
            )
            count += 1
        return count

    def list_records(self) -> list[SeenJobRecord]:
        """Listet alle Ledger-Eintraege in deterministischer Reihenfolge."""
        return self._store.list_all()


def export_ledger(
    records: Iterable[SeenJobRecord] | Sequence[SeenJobRecord],
    target: Path,
) -> Path:
    """Schreibt die Gesehen-Liste als neue xlsx- oder CSV-Datei.

    Args:
        records: Eintraege der Gesehen-Liste.
        target: Zielpfad mit Endung ``.xlsx`` oder ``.csv``.

    Returns:
        Der geschriebene Pfad.

    Raises:
        LedgerExportError: Wenn die Endung nicht erlaubt ist, die Datei schon
            existiert (die Original-Excel des Nutzers wird nie ueberschrieben)
            oder das Schreiben fehlschlaegt.
    """
    path = Path(target)
    suffix = path.suffix.lower()
    if suffix not in _EXPORT_SUFFIXES:
        raise LedgerExportError(
            f"Export nur als {', '.join(_EXPORT_SUFFIXES)}, nicht als '{suffix or 'ohne Endung'}'"
        )
    if path.exists():
        raise LedgerExportError(
            f"Zieldatei existiert bereits: {path}. Die Original-Datei des "
            "Nutzers wird nie ueberschrieben; bitte einen neuen Pfad waehlen."
        )
    rows = [_export_row(record) for record in records]
    if suffix == ".csv":
        _write_csv(path, rows)
        return path
    _write_xlsx(path, rows)
    return path


def _export_row(record: SeenJobRecord) -> dict[str, str]:
    """Formuliert eine Ledger-Zeile als Exportzeile.

    Args:
        record: Eintrag der Tabelle ``seen_jobs``.

    Returns:
        dict mit allen Exportschluesseln als Text.
    """
    return {
        "first_seen": record.first_seen or "",
        "company": record.company_name,
        "title": record.title,
        "location": record.location or "",
        "url": record.url or "",
        "source": record.source or "",
        "fit_class": record.fit_class or "",
        "main_gap": record.note or "",
        "disposition": record.disposition or "",
        "last_seen": record.last_seen or "",
    }


def _write_csv(path: Path, rows: Sequence[dict[str, str]]) -> None:
    """Schreibt die Exportzeilen als CSV mit UTF-8-BOM.

    Args:
        path: Zielpfad.
        rows: Exportzeilen.

    Raises:
        LedgerExportError: Bei Schreibfehlern.
    """
    try:
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(_EXPORT_COLUMNS))
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
    except OSError as exc:
        raise LedgerExportError(f"CSV-Export fehlgeschlagen: {exc}") from exc


def _write_xlsx(path: Path, rows: Sequence[dict[str, str]]) -> None:
    """Schreibt die Exportzeilen als neue xlsx-Datei.

    Args:
        path: Zielpfad.
        rows: Exportzeilen.

    Raises:
        LedgerExportError: Bei Schreibfehlern oder fehlendem openpyxl.
    """
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover - Abhaengigkeit ist gesetzt
        raise LedgerExportError(
            "xlsx-Export benoetigt das Paket openpyxl"
        ) from exc
    try:
        book = Workbook()
        sheet = book.active
        if sheet is None:  # pragma: no cover - openpyxl liefert immer ein Blatt
            raise LedgerExportError("xlsx-Export: kein Arbeitsblatt vorhanden")
        sheet.title = "Gesehen"
        sheet.append(list(_EXPORT_COLUMNS))
        for row in rows:
            sheet.append([row[column] for column in _EXPORT_COLUMNS])
        book.save(path)
    except OSError as exc:
        raise LedgerExportError(f"xlsx-Export fehlgeschlagen: {exc}") from exc
