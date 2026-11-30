"""Excel-Import-Service: Trockenlauf-Vorschau und wiederholbarer Import (T03).

Der Service liest die Blaetter Bewerbungen, Verlauf und Stellenhistorie
(tasks/PHASE2.md), bildet Spalten ueber Synonyme ab und klassifiziert jede
Zeile als neu, Dublette oder Fehler. Der Trockenlauf (preview) schreibt
nie; erst commit schreibt.

Importregeln:
- Bewerbungen erhalten Herkunft 'Excel-Import' mit Dateiname und
  Zeilennummer; Status aus der Statusspalte, sonst Standard 'APPLIED'
  ('beworben'). Unbekannte Statuswerte werden gemeldet, nicht erfunden.
- Dubletten (Bewerbungs-ID, normalisierte URL, Firma + Titel) werden nicht
  doppelt angelegt; kein Import veraendert vorhandene Bewerbungen.
- Verlauf-Ereignisse werden an die vorhandene Statushistorie haengt und
  ueber die Bewerbungs-ID verknuepft; ein bekannter Zielstatus aktualisiert
  die Bewerbung nachvollziehbar (Historie mit Excel-Datum).
- Stellenhistorie fuellt die Tabelle seen_jobs (Liste bereits gesehener
  Stellen) fuer das spaetere Crawling.

Der Service oeffnet Excel-Dateien ausschliesslich lesend und verwendet nie
die produktive Datenbank, sondern nur die uebergebene Verbindung.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from jobcockpit.domain.models import Application, Company
from jobcockpit.domain.url_safety import is_safe_http_url
from jobcockpit.ingestion.excel.mapping import (
    ColumnMapping,
    SheetKind,
    clean_cell,
    fold_text,
    map_headers,
    normalize_external_id,
    parse_datetime_text,
)
from jobcockpit.ingestion.excel.reader import SheetTable, read_workbook
from jobcockpit.ingestion.excel.status_map import map_excel_status
from jobcockpit.ingestion.exceptions import ExcelImportError
from jobcockpit.storage.exceptions import DuplicateEntityError, EntityNotFoundError
from jobcockpit.storage.seen_jobs import SeenJobStore, seen_job_match_key
from jobcockpit.storage.sqlite_repository import (
    ApplicationStore,
    CompanyStore,
    StatusStore,
)
from jobcockpit.storage.status_history import StatusHistoryStore

#: Herkunftskennung aller importierten Bewerbungen (PHASE2.md).
SOURCE_LABEL = "Excel-Import"

#: Standardstatus importierter Bewerbungen, wenn die Statusspalte fehlt.
DEFAULT_IMPORT_STATUS_CODE = "APPLIED"


class RowDecision(Enum):
    """Klassifikation einer Zeile im Trockenlauf."""

    NEW = "neu"
    DUPLICATE = "duplikat"
    ERROR = "fehler"


#: Blattnamen fuer Commit-Fehlermeldungen; passen zu den Praefixen der
#: Schreibfehler ("Bewerbungen Zeile ...", "Verlauf Zeile ...").
_SHEET_ERROR_LABELS: dict[SheetKind, str] = {
    SheetKind.BEWERBUNGEN: "Bewerbungen",
    SheetKind.VERLAUF: "Verlauf",
    SheetKind.STELLENHISTORIE: "Stellenhistorie",
}


@dataclass(frozen=True)
class ApplicationRow:
    """Ausgewertete Zeile des Blatts Bewerbungen.

    Attribute:
        row_number: 1-basierte Excel-Zeilenummer.
        external_id: Normalisierte Bewerbungs-ID oder None.
        company: Firmenname (Pflicht).
        title: Stellenbezeichnung (Pflicht).
        location: Einsatzort oder None.
        url: URL der Stellenanzeige oder None (Text landet in extra_notes).
        applied_at_text: Datumestext (ISO) oder None.
        status_raw: Roher Statuswert oder None.
        status_code: Gemappter Statuscode oder None (unbekannt/leer).
        extra_notes: Notizbrocken (unbekannte Spalten, unbekannter Status).
        raw_values: Saubere Zellwerte nach Originalkopfzeile (JSON-Rohdaten).
    """

    row_number: int
    external_id: str | None
    company: str
    title: str
    location: str | None
    url: str | None
    applied_at_text: str | None
    status_raw: str | None
    status_code: str | None
    extra_notes: tuple[str, ...]
    raw_values: Mapping[str, str]


@dataclass(frozen=True)
class VerlaufRow:
    """Ausgewertete Zeile des Blatts Verlauf.

    Attribute:
        row_number: 1-basierte Excel-Zeilenummer.
        application_ref: Normalisierte Bewerbungs-ID (Pflicht).
        date_text: Ereignisdatum (ISO-Text) oder None.
        event: Ereignistext oder None.
        status_raw: Roher Zielstatus oder None.
        status_code: Gemappter Zielstatus oder None.
        source: Quelle des Ereignisses (z. B. Gmail) oder None.
        note: Notiz oder None.
    """

    row_number: int
    application_ref: str
    date_text: str | None
    event: str | None
    status_raw: str | None
    status_code: str | None
    source: str | None
    note: str | None


@dataclass(frozen=True)
class SeenRow:
    """Ausgewertete Zeile des Blatts Stellenhistorie.

    Attribute:
        row_number: 1-basierte Excel-Zeilenummer.
        company: Firmenname (Pflicht).
        title: Stellenbezeichnung (Pflicht).
        location: Einsatzort oder None.
        url: URL oder None.
        source: Quelle oder None.
        fit_class: Fit-Klasse oder None.
        disposition: Disposition oder None.
        note: Hinweis / Haupt-Gap oder None.
        first_seen: Erstmals genannt oder None.
        last_seen: Zuletzt gesehen oder None.
        application_ref: Normalisierte Bewerbungs-ID oder None.
    """

    row_number: int
    company: str
    title: str
    location: str | None
    url: str | None
    source: str | None
    fit_class: str | None
    disposition: str | None
    note: str | None
    first_seen: str | None
    last_seen: str | None
    application_ref: str | None


@dataclass(frozen=True)
class PreviewRow:
    """Vorschau-Ergebnis einer einzelnen Zeile.

    Attribute:
        sheet: Blattart.
        row_number: 1-basierte Excel-Zeilenummer.
        decision: neu, duplikat oder fehler.
        reason: Begruendung fuer duplikat/fehler oder None.
        summary: Menschenlesbare Kurzbeschreibung der Zeile.
    """

    sheet: SheetKind
    row_number: int
    decision: RowDecision
    reason: str | None
    summary: str


@dataclass(frozen=True)
class SheetPreview:
    """Vorschau eines Blatts inklusive Mapping und Zaehlungen."""

    sheet: SheetKind
    mapping: ColumnMapping
    rows: tuple[PreviewRow, ...]
    new_count: int
    duplicate_count: int
    error_count: int


@dataclass(frozen=True)
class ExcelImportPreview:
    """Vollstaendige Trockenlauf-Vorschau einer Excel-Datei.

    Attribute:
        file_path: Pfad zur Datei.
        file_name: Reiner Dateiname (fuer Herkunftsnachweise).
        sheets: Vorschau je gefundenem Datenblatt.
        warnings: Meldungen (fehlende Blaetter, unbekannte Statuswerte).
        application_rows: Ausgewertete Bewerbungen-Zeilen (Commit-Grundlage).
        verlauf_rows: Ausgewertete Verlauf-Zeilen.
        seen_rows: Ausgewertete Stellenhistorie-Zeilen.
    """

    file_path: Path
    file_name: str
    sheets: tuple[SheetPreview, ...]
    warnings: tuple[str, ...]
    application_rows: tuple[ApplicationRow, ...]
    verlauf_rows: tuple[VerlaufRow, ...]
    seen_rows: tuple[SeenRow, ...]

    @property
    def new_count(self) -> int:
        """Summe der als neu klassifizierten Zeilen aller Blaetter."""
        return sum(sheet.new_count for sheet in self.sheets)

    @property
    def duplicate_count(self) -> int:
        """Summe der als Dublette klassifizierten Zeilen aller Blaetter."""
        return sum(sheet.duplicate_count for sheet in self.sheets)

    @property
    def error_count(self) -> int:
        """Summe der als Fehler klassifizierten Zeilen aller Blaetter."""
        return sum(sheet.error_count for sheet in self.sheets)


@dataclass(frozen=True)
class ImportResult:
    """Ergebnis eines geschriebenen Imports.

    Attribute:
        applications_created: Neu angelegte Bewerbungen.
        applications_duplicate: Uebersprungene Bewerbungs-Dubletten.
        events_created: Geschriebene Historieneitraege aus dem Verlauf.
        events_duplicate: Uebersprungene, bereits erfasste Ereignisse.
        seen_created: Neu angelegte gesehenen Stellen.
        seen_updated: Aktualisierte gesehenen Stellen.
        errors: Fehlermeldungen (z. B. unloesbare Bewerbungs-IDs und von der
            Vorschau als Fehler klassifizierte Zeilen, die der Commit
            uebersprang).
        warnings: Warnungen aus Vorschau und Commit.
    """

    applications_created: int
    applications_duplicate: int
    events_created: int
    events_duplicate: int
    seen_created: int
    seen_updated: int
    errors: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


class ExcelImportService:
    """Liest Excel-Bewerbungstabellen und importiert sie kontrolliert."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert den Service auf einer V4-Datenbankverbindung.

        Args:
            connection: Aktive SQLite-Verbindung mit V4-Schema. Der Service
                schreibt ueber die vorhandenen Stores und committet dort.
        """
        self._conn = connection
        self._applications = ApplicationStore(connection)
        self._companies = CompanyStore(connection)
        self._statuses = StatusStore(connection)
        self._history = StatusHistoryStore(connection)
        self._seen = SeenJobStore(connection)

    def preview(
        self,
        path: Path,
        mapping_overrides: Mapping[str, Mapping[str, str]] | None = None,
    ) -> ExcelImportPreview:
        """Trockenlauf: klassifiziert Zeilen, ohne etwas zu schreiben.

        Args:
            path: Pfad zur .xlsx-Datei (wird nur lesend geoeffnet).
            mapping_overrides: Optionale Korrektur der Spaltenzuordnung,
                geschluesselt nach Blattart ('bewerbungen', 'verlauf',
                'stellenhistorie') mit 'kanonisches Feld -> Kopfzeile'.

        Returns:
            Die Vorschau mit Zaehlungen pro Blatt, Zeilenklassifikation,
            erkanntem Mapping und Warnungen.

        Raises:
            ExcelImportError: Datei fehlt, ist defekt oder ohne bekanntes
                Datenblatt; oder ein Mapping-Override ist ungueltig.
            ValueError: Ein Override nennt ein unbekanntes Feld oder eine
                unbekannte Kopfzeile.
        """
        tables = read_workbook(path)
        warnings: list[str] = []
        for kind in SheetKind:
            if kind not in tables:
                warnings.append(
                    f"Blatt '{kind.value}' fehlt in {path.name}; "
                    "es wird nichts aus diesem Blatt importiert."
                )

        sheet_previews: list[SheetPreview] = []
        application_rows: list[ApplicationRow] = []
        verlauf_rows: list[VerlaufRow] = []
        seen_rows: list[SeenRow] = []
        new_external_ids = self._existing_external_ids()

        for kind, table in tables.items():
            overrides = (mapping_overrides or {}).get(kind.value)
            try:
                mapping = map_headers(kind, table.headers, overrides)
            except ValueError as exc:
                raise ExcelImportError(
                    "Ungueltiges Spalten-Mapping-Override", details=str(exc)
                ) from exc
            if mapping.missing_required:
                warnings.append(
                    f"Blatt '{table.title}': Pflichtfelder fehlen "
                    f"({', '.join(mapping.missing_required)}); betroffene "
                    "Zeilen zaehlen als Fehler."
                )
            if kind == SheetKind.BEWERBUNGEN:
                preview_rows, parsed_apps, new_ids = self._classify_bewerbungen(
                    table, mapping, warnings
                )
                application_rows.extend(parsed_apps)
                new_external_ids.update(new_ids)
            elif kind == SheetKind.VERLAUF:
                preview_rows, parsed_events = self._classify_verlauf(
                    table, mapping, warnings, new_external_ids, path.name
                )
                verlauf_rows.extend(parsed_events)
            else:
                preview_rows, parsed_seen = self._classify_stellenhistorie(
                    table, mapping
                )
                seen_rows.extend(parsed_seen)
            sheet_previews.append(
                SheetPreview(
                    sheet=kind,
                    mapping=mapping,
                    rows=tuple(preview_rows),
                    new_count=sum(1 for r in preview_rows if r.decision == RowDecision.NEW),
                    duplicate_count=sum(
                        1 for r in preview_rows if r.decision == RowDecision.DUPLICATE
                    ),
                    error_count=sum(
                        1 for r in preview_rows if r.decision == RowDecision.ERROR
                    ),
                )
            )

        return ExcelImportPreview(
            file_path=path,
            file_name=path.name,
            sheets=tuple(sheet_previews),
            warnings=tuple(warnings),
            application_rows=tuple(application_rows),
            verlauf_rows=tuple(verlauf_rows),
            seen_rows=tuple(seen_rows),
        )

    def commit(self, preview: ExcelImportPreview) -> ImportResult:
        """Schreibt den importierbaren Anteil einer Vorschau.

        Bewerbungen werden zuerst angelegt, damit Verlauf-Ereignisse und
        Stellenhistorie sie bereits verlinken koennen. Jede Zeile wird beim
        Schreiben erneut gegen die Datenbank geprueft, damit ein zweiter
        Import derselben Datei nichts doppelt anlegt. Zeilen, die schon die
        Vorschau als Fehler klassifizierte und die deshalb gar nicht in der
        Schreibgrundlage stehen (z. B. fehlende Bewerbungs-ID), meldet der
        Commit ebenfalls; die Fehlerzahl des Ergebnisses deckt sich damit mit
        der Fehlerzahl der Vorschau.

        Args:
            preview: Eine zuvor erstellte, nicht geschriebene Vorschau.

        Returns:
            Das ImportResult mit Zaehlungen, Fehlern und Warnungen.

        Raises:
            RepositoryError: Wenn ein Store-Schreibvorgang fehlschlaegt
                (z. B. Foreign-Key-Verletzung); bereits geschriebene
                Zeilen bleiben commitiert, da jeder Store einzeln committet.
        """
        errors: list[str] = []
        warnings: list[str] = list(preview.warnings)
        apps_created = apps_duplicate = 0
        events_created = events_duplicate = 0
        seen_created = seen_updated = 0

        for app_row in preview.application_rows:
            outcome = self._write_application(app_row, preview.file_name)
            if outcome == "created":
                apps_created += 1
            elif outcome == "duplicate":
                apps_duplicate += 1
            else:
                errors.append(
                    f"Bewerbungen Zeile {app_row.row_number}: {outcome}"
                )

        for event_row in preview.verlauf_rows:
            outcome = self._write_verlauf_event(event_row, preview.file_name)
            if outcome == "created":
                events_created += 1
            elif outcome == "duplicate":
                events_duplicate += 1
            else:
                errors.append(f"Verlauf Zeile {event_row.row_number}: {outcome}")

        for seen_row in preview.seen_rows:
            created = self._write_seen_job(seen_row)
            if created:
                seen_created += 1
            else:
                seen_updated += 1

        errors.extend(self._preview_only_errors(preview))

        return ImportResult(
            applications_created=apps_created,
            applications_duplicate=apps_duplicate,
            events_created=events_created,
            events_duplicate=events_duplicate,
            seen_created=seen_created,
            seen_updated=seen_updated,
            errors=tuple(errors),
            warnings=tuple(warnings),
        )

    # --- Klassifikation (Trockenlauf) ------------------------------------

    def _preview_only_errors(self, preview: ExcelImportPreview) -> list[str]:
        """Meldet Vorschau-Fehlerzeilen, die in keiner Schreibgrundlage stehen.

        Zeilen ohne Bewerbungs-ID (Verlauf) oder ohne Firma/Titel
        (Bewerbungen, Stellenhistorie) werden in der Vorschau als Fehler
        klassifiziert, aber nicht geparst; der Schreibdurchlauf sieht sie
        nie. Ohne diese Meldung waere die Fehlerzahl des Commits kleiner als
        die der Vorschau, und der Nutzer verliere die Gruende.

        Args:
            preview: Die dem Commit uebergebene Vorschau.

        Returns:
            Fehlermeldungen im Stil der Schreibfehler, je Blatt in
            Zeilenreihenfolge.
        """
        parsed_numbers: dict[SheetKind, set[int]] = {
            SheetKind.BEWERBUNGEN: {row.row_number for row in preview.application_rows},
            SheetKind.VERLAUF: {row.row_number for row in preview.verlauf_rows},
            SheetKind.STELLENHISTORIE: {row.row_number for row in preview.seen_rows},
        }
        messages: list[str] = []
        for sheet in preview.sheets:
            for preview_row in sheet.rows:
                if (
                    preview_row.decision is RowDecision.ERROR
                    and preview_row.row_number not in parsed_numbers[sheet.sheet]
                ):
                    reason = preview_row.reason or "Zeile ungueltig"
                    messages.append(
                        f"{_SHEET_ERROR_LABELS[sheet.sheet]} Zeile "
                        f"{preview_row.row_number}: {reason} "
                        "(Zeile wurde uebersprungen)"
                    )
        return messages

    def _classify_bewerbungen(
        self,
        table: SheetTable,
        mapping: ColumnMapping,
        warnings: list[str],
    ) -> tuple[list[PreviewRow], list[ApplicationRow], set[str]]:
        """Klassifiziert Bewerbungen-Zeilen als neu, Dublette oder Fehler.

        Dubletten innerhalb derselben Datei zaehlen wie im Commit, weil der
        Commit jede Zeile erneut gegen die Datenbank prueft und die vorher
        geschriebenen Zeilen der Datei dann bereits darin stehen; die
        Vorschau haelt dafuer die IDs, Firma+Titel-Schluessel und URLs der
        als neu klassifizierten Zeilen.

        Args:
            table: Gelesenes Blatt.
            mapping: Spaltenzuordnung des Blatts.
            warnings: Sammelliste fuer Warnungen (unbekannte Statuswerte).

        Returns:
            (PreviewRows, ausgewertete ApplicationRows, Bewerbungs-IDs der
            als neu klassifizierten Zeilen).
        """
        external_ids, match_keys, urls = self._existing_application_index()
        file_keys: dict[str, int] = {}
        file_ids: dict[str, int] = {}
        file_urls: dict[str, int] = {}
        previews: list[PreviewRow] = []
        parsed: list[ApplicationRow] = []
        new_ids: set[str] = set()

        for row_number, values in table.rows:
            fields = self._field_values(values, mapping)
            company = fields.get("company")
            title = fields.get("title")
            summary = f"{company or '?'} – {title or '?'}"
            if not company or not title:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.ERROR,
                        reason="Firma oder Titel fehlt",
                        summary=summary,
                    )
                )
                continue

            external_id = normalize_external_id(self._raw(values, mapping, "id"))
            status_raw = fields.get("status")
            status_code = map_excel_status(status_raw)
            extra_notes: list[str] = []
            if status_raw and status_code is None:
                warnings.append(
                    f"Unbekannter Statuswert '{status_raw}' in "
                    f"'{table.title}' Zeile {row_number}; Bewerbung wird mit "
                    f"Standardstatus {DEFAULT_IMPORT_STATUS_CODE} angelegt."
                )
                extra_notes.append(f"Unbekannter Status: {status_raw}")

            url_text = fields.get("url")
            url: str | None = None
            if url_text:
                if is_safe_http_url(url_text):
                    url = url_text.strip()
                else:
                    # T28: nur echte http/https-URLs werden uebernommen;
                    # file:, javascript:, eingebettete Newlines oder blosser
                    # Text landen in den Notizen und werden gewarnt, damit
                    # spaeter kein webbrowser.open damit aufgerufen wird.
                    extra_notes.append(f"Stellenanzeige: {url_text}")
                    warnings.append(
                        f"Unsichere oder ungueltige Stellenanzeigen-URL in "
                        f"'{table.title}' Zeile {row_number}; der Text steht "
                        f"in den Notizen, die URL wurde nicht uebernommen."
                    )
            extra_notes.extend(self._unknown_column_notes(values, mapping))

            key = f"{fold_text(company)}|{fold_text(title)}"
            reason: str | None = None
            if external_id and external_id in file_ids:
                reason = (
                    f"Bewerbungs-ID {external_id} dupliziert Zeile "
                    f"{file_ids[external_id]} in der Datei"
                )
            elif external_id and external_id in external_ids:
                reason = f"Bewerbungs-ID {external_id} bereits in der Datenbank"
            elif key in file_keys:
                reason = f"Firma + Titel duplizieren Zeile {file_keys[key]} in der Datei"
            elif key in match_keys:
                reason = "Firma + Titel entsprechen einer vorhandenen Bewerbung"
            elif url and url.casefold() in file_urls:
                reason = f"URL dupliziert Zeile {file_urls[url.casefold()]} in der Datei"
            elif url and url.casefold() in urls:
                reason = "URL entspricht einer vorhandenen Bewerbung"

            parsed.append(
                ApplicationRow(
                    row_number=row_number,
                    external_id=external_id,
                    company=company,
                    title=title,
                    location=fields.get("location"),
                    url=url,
                    applied_at_text=fields.get("applied_at"),
                    status_raw=status_raw,
                    status_code=status_code,
                    extra_notes=tuple(extra_notes),
                    raw_values=self._raw_values(values, table.headers),
                )
            )
            if reason is not None:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.DUPLICATE,
                        reason=reason,
                        summary=summary,
                    )
                )
            else:
                file_keys[key] = row_number
                if url:
                    file_urls[url.casefold()] = row_number
                if external_id:
                    file_ids[external_id] = row_number
                    new_ids.add(external_id)
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.NEW,
                        reason=None,
                        summary=summary,
                    )
                )
        return previews, parsed, new_ids

    def _classify_verlauf(
        self,
        table: SheetTable,
        mapping: ColumnMapping,
        warnings: list[str],
        known_external_ids: set[str],
        file_name: str,
    ) -> tuple[list[PreviewRow], list[VerlaufRow]]:
        """Klassifiziert Verlauf-Zeilen (Verknuepfung ueber Bewerbungs-ID).

        Args:
            table: Gelesenes Blatt.
            mapping: Spaltenzuordnung des Blatts.
            warnings: Sammelliste fuer Warnungen.
            known_external_ids: Alle Bewerbungs-IDs aus Datenbank und den
                Bewerbungen-Zeilen derselben Datei.
            file_name: Dateiname fuer identische Notiztexte wie im Commit.

        Returns:
            (PreviewRows, ausgewertete VerlaufRows).
        """
        previews: list[PreviewRow] = []
        parsed: list[VerlaufRow] = []
        file_events: set[tuple[str, str | None, str | None, str | None]] = set()

        for row_number, values in table.rows:
            fields = self._field_values(values, mapping)
            ref = normalize_external_id(self._raw(values, mapping, "application_ref"))
            summary = f"Bewerbung {ref or '?'}: {fields.get('event') or '?'}"
            if ref is None:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.ERROR,
                        reason="Bewerbung-ID fehlt",
                        summary=summary,
                    )
                )
                continue

            status_raw = fields.get("status_after")
            status_code = map_excel_status(status_raw)
            date_text = fields.get("date")
            event = fields.get("event")
            row = VerlaufRow(
                row_number=row_number,
                application_ref=ref,
                date_text=date_text,
                event=event,
                status_raw=status_raw,
                status_code=status_code,
                source=fields.get("source"),
                note=fields.get("note"),
            )
            parsed.append(row)

            if ref not in known_external_ids:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.ERROR,
                        reason=f"Bewerbung-ID {ref} ist unbekannt",
                        summary=summary,
                    )
                )
                continue

            if status_raw and status_code is None:
                warnings.append(
                    f"Unbekannter Statuswert '{status_raw}' in "
                    f"'{table.title}' Zeile {row_number}; das Ereignis wird "
                    "ohne Statusaenderung erfasst."
                )

            event_key = (ref, date_text, event, status_raw)
            target = self._resolve_verlauf_target(ref)
            if target is not None:
                application_id, current_status_id = target
                new_status_id = (
                    self._status_id(status_code)
                    if status_code
                    else current_status_id
                )
                note = self._verlauf_note(row, file_name)
                already_known = False
                if date_text is not None:
                    already_known = self._history.exists_similar(
                        application_id, new_status_id, date_text, note
                    )
                else:
                    already_known = self._history.exists_with_note(
                        application_id, note
                    )
                if already_known:
                    previews.append(
                        PreviewRow(
                            sheet=table.kind,
                            row_number=row_number,
                            decision=RowDecision.DUPLICATE,
                            reason="Ereignis bereits in der Statushistorie",
                            summary=summary,
                        )
                    )
                    continue
            if event_key in file_events:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.DUPLICATE,
                        reason="Ereignis dupliziert eine fruehere Zeile der Datei",
                        summary=summary,
                    )
                )
                continue
            file_events.add(event_key)
            previews.append(
                PreviewRow(
                    sheet=table.kind,
                    row_number=row_number,
                    decision=RowDecision.NEW,
                    reason=None,
                    summary=summary,
                )
            )
        return previews, parsed

    def _classify_stellenhistorie(
        self, table: SheetTable, mapping: ColumnMapping
    ) -> tuple[list[PreviewRow], list[SeenRow]]:
        """Klassifiziert Stellenhistorie-Zeilen gegen seen_jobs.

        Args:
            table: Gelesenes Blatt.
            mapping: Spaltenzuordnung des Blatts.

        Returns:
            (PreviewRows, ausgewertete SeenRows).
        """
        previews: list[PreviewRow] = []
        parsed: list[SeenRow] = []
        file_keys: set[str] = set()

        for row_number, values in table.rows:
            fields = self._field_values(values, mapping)
            company = fields.get("company")
            title = fields.get("title")
            summary = f"{company or '?'} – {title or '?'}"
            if not company or not title:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.ERROR,
                        reason="Firma oder Titel fehlt",
                        summary=summary,
                    )
                )
                continue
            key = seen_job_match_key(company, title)
            existing = self._seen.find(company, title, fields.get("url"))
            if existing is not None:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.DUPLICATE,
                        reason=(
                            "Bereits als gesehen erfasst"
                            + (
                                f" (Disposition: {existing.disposition})"
                                if existing.disposition
                                else ""
                            )
                        ),
                        summary=summary,
                    )
                )
            elif key in file_keys:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.DUPLICATE,
                        reason="Dupliziert eine fruehere Zeile der Datei",
                        summary=summary,
                    )
                )
            else:
                previews.append(
                    PreviewRow(
                        sheet=table.kind,
                        row_number=row_number,
                        decision=RowDecision.NEW,
                        reason=None,
                        summary=summary,
                    )
                )
            file_keys.add(key)
            parsed.append(
                SeenRow(
                    row_number=row_number,
                    company=company,
                    title=title,
                    location=fields.get("location"),
                    url=fields.get("url"),
                    source=fields.get("source"),
                    fit_class=fields.get("fit_class"),
                    disposition=fields.get("disposition"),
                    note=fields.get("note"),
                    first_seen=fields.get("first_seen"),
                    last_seen=fields.get("last_seen"),
                    application_ref=normalize_external_id(
                        self._raw(values, mapping, "application_ref")
                    ),
                )
            )
        return previews, parsed

    # --- Schreiben (Commit) -----------------------------------------------

    def _write_application(
        self, row: ApplicationRow, file_name: str
    ) -> str:
        """Legt eine Bewerbung an, falls sie keine Dublette ist.

        Args:
            row: Ausgewertete Bewerbungen-Zeile.
            file_name: Dateiname fuer den Herkunftsnachweis.

        Returns:
            'created', 'duplicate' oder eine Fehlermeldung als Text.
        """
        external_ids, match_keys, urls = self._existing_application_index()
        key = f"{fold_text(row.company)}|{fold_text(row.title)}"
        if (row.external_id and row.external_id in external_ids) or (
            key in match_keys
        ) or (row.url and row.url.casefold() in urls):
            return "duplicate"

        company = self._get_or_create_company(row.company)
        if company.id is None:
            return "Firma konnte nicht angelegt werden"
        status_code = row.status_code or DEFAULT_IMPORT_STATUS_CODE
        status_id = self._status_id(status_code)

        notes = [f"{SOURCE_LABEL} '{file_name}' Zeile {row.row_number}"]
        notes.extend(row.extra_notes)
        application = Application(
            company_id=company.id,
            title=row.title,
            location=row.location,
            url=row.url,
            source=SOURCE_LABEL,
            external_job_id=row.external_id,
            status_id=status_id,
            applied_at=parse_datetime_text(row.applied_at_text),
            job_data_json=json.dumps(
                dict(row.raw_values), ensure_ascii=False, sort_keys=True
            ),
            notes="; ".join(notes),
        )
        self._applications.create(application)
        if application.id is not None:
            self._history.record(
                application_id=application.id,
                old_status_id=None,
                new_status_id=status_id,
                note=f"{SOURCE_LABEL} '{file_name}' Zeile {row.row_number} angelegt",
                changed_at=row.applied_at_text,
                source="excel",
            )
        return "created"

    def _write_verlauf_event(self, row: VerlaufRow, file_name: str) -> str:
        """Schreibt ein Verlauf-Ereignis als Statushistorie.

        Ein bekannter Zielstatus aktualisiert den Status der Bewerbung
        nachvollziehbar (Historieneintrag mit Excel-Datum); ein unbekannter
        Zielstatus wird als Ereignis ohne Statusaenderung erfasst.

        Args:
            row: Ausgewertete Verlauf-Zeile.
            file_name: Dateiname fuer den Herkunftsnachweis.

        Returns:
            'created', 'duplicate' oder eine Fehlermeldung als Text.
        """
        target = self._resolve_verlauf_target(row.application_ref)
        if target is None:
            return (
                f"Bewerbung-ID {row.application_ref} ist unbekannt "
                "(Zeile wurde uebersprungen)"
            )
        application_id, current_status_id = target
        new_status_id = (
            self._status_id(row.status_code) if row.status_code else current_status_id
        )
        note = self._verlauf_note(row, file_name)
        if row.date_text is not None:
            already_known = self._history.exists_similar(
                application_id, new_status_id, row.date_text, note
            )
        else:
            already_known = self._history.exists_with_note(application_id, note)
        if already_known:
            return "duplicate"

        if new_status_id != current_status_id:
            application = self._applications.get(application_id)
            application.status_id = new_status_id
            self._applications.update(application)

        self._history.record(
            application_id=application_id,
            old_status_id=current_status_id,
            new_status_id=new_status_id,
            note=note,
            changed_at=row.date_text,
            source="excel",
        )
        return "created"

    def _write_seen_job(self, row: SeenRow) -> bool:
        """Legt eine gesehene Stelle an oder aktualisiert sie.

        Args:
            row: Ausgewertete Stellenhistorie-Zeile.

        Returns:
            True bei neu angelegtem Eintrag, False bei Aktualisierung.
        """
        application_id: int | None = None
        if row.application_ref:
            found = self._resolve_verlauf_target(row.application_ref)
            if found is not None:
                application_id = found[0]
        _, created = self._seen.upsert(
            company_name=row.company,
            title=row.title,
            location=row.location,
            url=row.url,
            source=row.source,
            fit_class=row.fit_class,
            disposition=row.disposition,
            note=row.note,
            first_seen=row.first_seen,
            last_seen=row.last_seen,
            application_id=application_id,
        )
        return created

    # --- Gemeinsame Helfer -------------------------------------------------

    @staticmethod
    def _raw(
        values: tuple[Any, ...], mapping: ColumnMapping, field_name: str
    ) -> Any:
        """Liefert den Rohwert eines kanonischen Felds oder None.

        Args:
            values: Rohwerteile der Zeile.
            mapping: Spaltenzuordnung.
            field_name: Kanonisches Feld.

        Returns:
            Der unbenutzte Zellenwert oder None.
        """
        index = mapping.field_to_index.get(field_name)
        if index is None or index >= len(values):
            return None
        return values[index]

    @classmethod
    def _field_values(
        cls, values: tuple[Any, ...], mapping: ColumnMapping
    ) -> dict[str, str | None]:
        """Bereinigt alle kanonischen Felder einer Zeile.

        Args:
            values: Rohwerteile der Zeile.
            mapping: Spaltenzuordnung.

        Returns:
            Mapping 'kanonisches Feld -> bereinigter Text oder None'.
        """
        return {
            field_name: clean_cell(cls._raw(values, mapping, field_name))
            for field_name in mapping.field_to_index
        }

    @staticmethod
    def _raw_values(
        values: tuple[Any, ...], headers: tuple[object, ...]
    ) -> dict[str, str]:
        """Sammelt alle sauberen Zellwerte einer Zeile nach Kopfzeilentext.

        Args:
            values: Rohwerteile der Zeile.
            headers: Rohkopfzeile.

        Returns:
            Mapping Originalkopfzeile -> bereinigter Text (leere Zellen
            fehlen); Grundlage fuer applications.job_data_json.
        """
        result: dict[str, str] = {}
        for index, header in enumerate(headers):
            if header is None:
                continue
            cleaned = clean_cell(values[index]) if index < len(values) else None
            if cleaned:
                result[str(header)] = cleaned
        return result

    @staticmethod
    def _unknown_column_notes(
        values: tuple[Any, ...], mapping: ColumnMapping
    ) -> tuple[str, ...]:
        """Uebernimmt unbekannte Spalten als Notizbrocken (PHASE2.md).

        Args:
            values: Rohwerteile der Zeile.
            mapping: Spaltenzuordnung mit unbekannten Spalten.

        Returns:
            Notizbrocken 'Kopfzeile: Wert' fuer unbekannte, gefuellte
            Spalten; nie eine fachliche Fehlzuordnung.
        """
        notes: list[str] = []
        for index, header in mapping.unknown_headers:
            cleaned = clean_cell(values[index]) if index < len(values) else None
            if cleaned:
                notes.append(f"{header}: {cleaned}")
        return tuple(notes)

    def _existing_external_ids(self) -> set[str]:
        """Liefert alle bekannten Bewerbungs-IDs (external_job_id).

        Returns:
            Menge der external_job_id-Werte der Tabelle applications.
        """
        rows = self._conn.execute(
            "SELECT external_job_id FROM applications "
            "WHERE external_job_id IS NOT NULL"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def _existing_application_index(
        self,
    ) -> tuple[set[str], set[str], set[str]]:
        """Index vorhandener Bewerbungen fuer die Dublettenpruefung.

        Returns:
            (external_ids, match_keys, urls): match_keys sind
            'firma|titel' normalisiert, urls casefolded.
        """
        rows = self._conn.execute(
            "SELECT a.external_job_id, a.url, a.title, c.name "
            "FROM applications a JOIN companies c ON c.id = a.company_id"
        ).fetchall()
        external_ids: set[str] = set()
        match_keys: set[str] = set()
        urls: set[str] = set()
        for external, url, title, name in rows:
            if external is not None:
                external_ids.add(str(external))
            match_keys.add(f"{fold_text(str(name))}|{fold_text(str(title))}")
            if url is not None:
                urls.add(str(url).strip().casefold())
        return external_ids, match_keys, urls

    def _resolve_verlauf_target(self, external_id: str) -> tuple[int, int] | None:
        """Findet Bewerbung (id, aktuelle status_id) zu einer Bewerbungs-ID.

        Args:
            external_id: Normalisierte Bewerbungs-ID aus der Tabelle.

        Returns:
            (application_id, status_id) oder None bei unbekannter ID.
        """
        row = self._conn.execute(
            "SELECT id, status_id FROM applications WHERE external_job_id = ?",
            (external_id,),
        ).fetchone()
        if row is None:
            return None
        return int(row[0]), int(row[1])

    def _status_id(self, code: str) -> int:
        """Liefert die Status-ID zu einem Statuscode.

        Args:
            code: Statuscode wie 'APPLIED'.

        Returns:
            Die id aus der Tabelle statuses.

        Raises:
            EntityNotFoundError: Wenn der Code nicht referenziert ist.
            ValueError: Wenn der Statusdatensatz keine id traegt.
        """
        status = self._statuses.get_by_code(code)
        if status.id is None:
            raise ValueError(f"Status '{code}' hat keine Datenbank-ID")
        return status.id

    def _get_or_create_company(self, name: str) -> Company:
        """Findet eine Firma beim Namen oder legt sie an.

        Args:
            name: Firmenname.

        Returns:
            Das Company-Objekt mit gesetzter id.
        """
        try:
            return self._companies.get_by_name(name)
        except EntityNotFoundError:
            company = Company(name=name)
            try:
                self._companies.create(company)
            except DuplicateEntityError:
                return self._companies.get_by_name(name)
            return company

    @staticmethod
    def _verlauf_note(row: VerlaufRow, file_name: str) -> str:
        """Baut den deterministischen Notiztext eines Verlauf-Ereignisses.

        Args:
            row: Ausgewertete Verlauf-Zeile.
            file_name: Dateiname fuer den Herkunftsnachweis.

        Returns:
            Notiz 'Ereignis | Status danach: X | Quelle: Y | Notiz |
            Excel-Import 'Datei' Zeile N'; identische Ereignisse erzeugen
            identische Texte (Dublettenerkennung).
        """
        parts: list[str] = []
        if row.event:
            parts.append(row.event)
        if row.status_raw:
            parts.append(f"Status danach: {row.status_raw}")
        if row.source:
            parts.append(f"Quelle: {row.source}")
        if row.note:
            parts.append(row.note)
        parts.append(f"{SOURCE_LABEL} '{file_name}' Zeile {row.row_number}")
        return " | ".join(parts)
