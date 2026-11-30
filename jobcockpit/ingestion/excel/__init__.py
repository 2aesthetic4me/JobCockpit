"""Excel-Import der Bewerbungstabelle (T03, tasks/PHASE2.md).

Oeffnet die strukturierte Excel-Datei (Blaetter Bewerbungen, Verlauf,
Stellenhistorie) ausschliesslich lesend, bildet Spalten ueber Synonyme ab
und importiert Trockenlauf-geprueft ohne Dubletten. Die echte Datei unter
data/ wird nie veraendert; Tests arbeiten mit synthetischen Dateien.
"""
from jobcockpit.ingestion.excel.mapping import (
    ColumnMapping,
    SheetKind,
    map_headers,
)
from jobcockpit.ingestion.excel.reader import SheetTable, read_workbook
from jobcockpit.ingestion.excel.service import (
    ExcelImportPreview,
    ExcelImportService,
    ImportResult,
    RowDecision,
)
from jobcockpit.ingestion.excel.status_map import map_excel_status

__all__ = [
    "ColumnMapping",
    "ExcelImportPreview",
    "ExcelImportService",
    "ImportResult",
    "RowDecision",
    "SheetKind",
    "SheetTable",
    "map_excel_status",
    "map_headers",
    "read_workbook",
]
