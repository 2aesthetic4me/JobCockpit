"""Statusabbildung der Excel-Werte auf die Programmstatus (T03).

Die echte Tabelle nutzt eigene Statuswerte (Abgeschickt, Absage,
Geschlossen, On Hold, Zurückgezogen, Einladung, Interview, Angebot).
Diese werden per dokumentierter Tabelle auf die neun Statuscodes des
Programms abgebildet. Unbekannte Werte liefern None und werden vom
Service gemeldet, nie erfunden (tasks/PHASE2.md).
"""
from __future__ import annotations

from jobcockpit.ingestion.excel.mapping import fold_text

#: Normalisierter Excel-Statuswert -> Statuscode des Programms.
#:
#: Dokumentierte Abbildungsentscheidungen:
#: - 'On Hold' -> READY_TO_APPLY: Der Prozess ruht vor/zwischen dem
#:   Versand; naechster programmatischer Halt ist 'Bewerbung vorbereiten'.
#: - 'Geschlossen'/'Zurueckgezogen' -> ARCHIVED: Prozess beendet ohne
#:   Anstellung; ARCHIVED ist der finale Ablagestatus.
#: - 'Einladung' -> INTERVIEW: Einladung ist der Einstieg in die
#:   Vorstellungsrunde.
_STATUS_MAP: dict[str, str] = {
    "abgeschickt": "APPLIED",
    "abgesandt": "APPLIED",
    "beworben": "APPLIED",
    "submitted": "APPLIED",
    "applied": "APPLIED",
    "absage": "REJECTED",
    "abgelehnt": "REJECTED",
    "rejected": "REJECTED",
    "geschlossen": "ARCHIVED",
    "closed": "ARCHIVED",
    "archiviert": "ARCHIVED",
    "archived": "ARCHIVED",
    "zurueckgezogen": "ARCHIVED",
    "withdrawn": "ARCHIVED",
    "on hold": "READY_TO_APPLY",
    "pausiert": "READY_TO_APPLY",
    "ruhend": "READY_TO_APPLY",
    "bewerbung vorbereiten": "READY_TO_APPLY",
    "ready to apply": "READY_TO_APPLY",
    "einladung": "INTERVIEW",
    "invitation": "INTERVIEW",
    "interview": "INTERVIEW",
    "vorstellungsgespraech": "INTERVIEW",
    "angebot": "OFFER",
    "zusage": "OFFER",
    "offer": "OFFER",
    "kein interesse": "NO_INTEREST",
    "no interest": "NO_INTEREST",
    "neu": "NEW",
    "new": "NEW",
    "interessant": "INTERESTING",
    "interesting": "INTERESTING",
}


def map_excel_status(raw: str | None) -> str | None:
    """Bildet einen Excel-Statuswert auf einen Programmstatuscode ab.

    Args:
        raw: Roher Statuswert aus der Tabelle oder None.

    Returns:
        Statuscode (z. B. 'APPLIED') bei bekanntem Wert, sonst None.
        None bedeutet: Wert ist leer oder unbekannt und muss gemeldet
        werden; der Aufrufer erfindet keinen Ersatz.
    """
    if not raw:
        return None
    return _STATUS_MAP.get(fold_text(raw))
