"""Openpyxl-Lesegrenze fuer den Excel-Import (T03).

Das Modul oeffnet Workbooks ausschliesslich lesend (read_only, data_only)
und liefert die drei Datenblaetter als rohe Kopfzeilen-/Wertzeilen.
Blaetter wie Dashboard oder Listen werden nicht importiert; ihre
Fehlerwerte (z. B. '#ERROR!') tauchen hier schon nicht auf. Die echte
Datei unter data/ wird von diesem Modul nie veraendert.
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from jobcockpit.ingestion.excel.mapping import SheetKind, resolve_sheet_kind
from jobcockpit.ingestion.exceptions import ExcelImportError


@dataclass(frozen=True)
class SheetTable:
    """Ein gelesenes Datenblatt mit Kopfzeile und Wertzeilen.

    Attribute:
        kind: Erkannte Blattart.
        title: Originaler Blattnamen im Workbook.
        headers: Rohkopfzeile (erste nicht-leere Zeile).
        rows: (Excel-Zeilenummer, Rohwerte) aller nicht-leeren Zeilen nach
            der Kopfzeile; die Zeilenummer ist 1-basiert wie in Excel.
    """

    kind: SheetKind
    title: str
    headers: tuple[object, ...]
    rows: tuple[tuple[int, tuple[Any, ...]], ...]


def read_workbook(path: Path) -> dict[SheetKind, SheetTable]:
    """Liest die drei Datenblaetter einer xlsx-Datei (nur lesend).

    Args:
        path: Pfad zur .xlsx-Datei.

    Returns:
        Mapping der gefundenen Blattarten zu ihren SheetTables. Fehlende
        Blaetter fehlen schlicht im Ergebnis; der Service meldet sie.

    Raises:
        ExcelImportError: Wenn die Datei nicht existiert, kein gueltiges
            xlsx-Archiv ist oder kein einziges bekanntes Datenblatt
            enthaelt.
    """
    if not path.exists():
        raise ExcelImportError(
            "Excel-Datei nicht gefunden", details=str(path)
        )
    try:
        workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, OSError) as exc:
        raise ExcelImportError(
            "Excel-Datei kann nicht gelesen werden", details=f"{path}: {exc}"
        ) from exc

    try:
        tables: dict[SheetKind, SheetTable] = {}
        for worksheet in workbook.worksheets:
            kind = resolve_sheet_kind(str(worksheet.title))
            if kind is None or kind in tables:
                continue
            headers, rows = _read_sheet(worksheet.iter_rows(values_only=True))
            tables[kind] = SheetTable(
                kind=kind,
                title=str(worksheet.title),
                headers=headers,
                rows=rows,
            )
    finally:
        workbook.close()

    if not tables:
        raise ExcelImportError(
            "Kein bekanntes Datenblatt gefunden",
            details=(
                "Erwartet werden die Blaetter Bewerbungen, Verlauf und/oder "
                f"Stellenhistorie; gefunden: {path.name}"
            ),
        )
    return tables


def _read_sheet(
    row_iter: Any,
) -> tuple[tuple[object, ...], tuple[tuple[int, tuple[Any, ...]], ...]]:
    """Trennt Kopfzeile und Wertzeilen eines Blatts.

    Args:
        row_iter: Iterator der Zeilentupel aus iter_rows(values_only=True).

    Returns:
        (headers, rows): Die erste nicht-leere Zeile ist die Kopfzeile;
        alle weiteren nicht-leeren Zeilen werden mit ihrer 1-basierten
        Excel-Zeilenummer zurueckgegeben. Vollstaendig leere Zeilen
        (nur None) werden uebersprungen.
    """
    headers: tuple[object, ...] = ()
    rows: list[tuple[int, tuple[Any, ...]]] = []
    for row_number, values in enumerate(row_iter, start=1):
        if all(value is None for value in values):
            continue
        if not headers:
            headers = tuple(values)
            continue
        rows.append((row_number, tuple(values)))
    return headers, tuple(rows)
