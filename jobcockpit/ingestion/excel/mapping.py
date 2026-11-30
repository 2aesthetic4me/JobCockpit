"""Spalten-Mapping und Zell-Normalisierung fuer den Excel-Import (T03).

Reine, openpyxl-freie Funktionen: Kopfzeilen werden ueber deutsche und
englische Synonyme (tasks/PHASE2.md) den kanonischen Feldern zugeordnet.
Unbekannte Spalten werden nie stillschweigend falsch zugeordnet, sondern
als unbekannt gemeldet. Der Nutzer kann die Zuordnung ueber Overrides
korrigieren.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Mapping, Sequence

#: Normalisierungstabelle nach casefold(); casefold wandelt ß bereits zu ss.
_UMLAUT_FOLD = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
    }
)

#: Excel-Fehlerwerte, die robust als leer behandelt werden (PHASE2.md).
_ERROR_VALUE_PATTERN = re.compile(
    r"^#(ERROR|N/A|REF!|VALUE!|DIV/0!|NULL!|NUM!)[!?]?$"
)

#: Reine Zahlendarstellung wie '1', '1.0' oder '007' (gemischte ID-Typen).
_NUMERIC_ID_PATTERN = re.compile(r"^\d+(\.0+)?$")


class SheetKind(Enum):
    """Die drei zu importierenden Datenblaetter der echten Tabelle."""

    BEWERBUNGEN = "bewerbungen"
    VERLAUF = "verlauf"
    STELLENHISTORIE = "stellenhistorie"


#: Zuordnung alternativer Blattbezeichnungen (normalisiert) zu den Arten.
_SHEET_NAME_ALIASES: dict[str, SheetKind] = {
    "bewerbungen": SheetKind.BEWERBUNGEN,
    "bewerbung": SheetKind.BEWERBUNGEN,
    "verlauf": SheetKind.VERLAUF,
    "historie": SheetKind.VERLAUF,
    "stellenhistorie": SheetKind.STELLENHISTORIE,
    "stellen history": SheetKind.STELLENHISTORIE,
}

#: Kanonische Felder je Blattart mit ihren normalisierten Synonymen.
#: Die Feldreihenfolge bestimmt den Vorrang bei synonymen Kopfzeilen.
SHEET_SYNONYMS: dict[SheetKind, dict[str, tuple[str, ...]]] = {
    SheetKind.BEWERBUNGEN: {
        "id": ("id", "bewerbungs-id", "bewerbungs id", "bewerbung id", "nummer"),
        "applied_at": (
            "abgeschickt am",
            "beworben am",
            "abgesandt am",
            "datum",
            "date",
            "applied at",
        ),
        "company": ("unternehmen", "firma", "company", "arbeitgeber"),
        "title": (
            "stelle",
            "position",
            "titel",
            "stellenbezeichnung",
            "role",
            "job",
            "jobtitel",
        ),
        "location": ("ort", "standort", "location", "stadt", "city"),
        "area": ("bereich", "field", "department", "abteilung"),
        "status": ("status",),
        "salary": ("gehaltsvorstellung", "gehalt", "salary"),
        "start_date": (
            "fruehester eintritt",
            "fruehester eintrittstermin",
            "eintritt",
            "startdatum",
            "start",
        ),
        "route": ("bewerbungsweg", "bewerbungsweg (kanal)", "weg", "channel", "kanal"),
        "url": ("stellenanzeige", "url", "link", "anzeige", "job url", "jobanzeige"),
        "cv": ("cv / lebenslauf", "cv/lebenslauf", "cv lebenslauf", "lebenslauf", "cv"),
        "cover_letter": (
            "anschreiben",
            "cover letter",
            "motivation letter",
            "motivationsschreiben",
        ),
        "attachments": ("zusatzunterlagen", "anlagen", "attachments", "unterlagen"),
        "last_update": (
            "letztes update",
            "update",
            "zuletzt aktualisiert",
            "last update",
        ),
        "next_action": (
            "naechste aktion",
            "next action",
            "naechster schritt",
            "aktion",
        ),
        "notes": ("notizen", "notes", "bemerkungen", "bemerkung", "anmerkung"),
    },
    SheetKind.VERLAUF: {
        "event_id": ("event-id", "event id", "id"),
        "date": ("datum", "date", "zeitpunkt", "wann"),
        "application_ref": (
            "bewerbung-id",
            "bewerbungs-id",
            "bewerbung id",
            "bewerbungs id",
            "application id",
            "application-id",
        ),
        "company": ("unternehmen", "firma", "company"),
        "title": ("stelle", "position", "titel"),
        "event": ("ereignis", "event", "aktion"),
        "status_after": ("status danach", "status", "neuer status", "new status"),
        "source": ("quelle", "source"),
        "note": ("notiz", "notizen", "notes", "bemerkung"),
    },
    SheetKind.STELLENHISTORIE: {
        "first_seen": ("erstmals genannt", "erstmals", "first seen", "erstmals gesehen"),
        "company": ("unternehmen", "firma", "company"),
        "title": ("stelle", "position", "titel"),
        "location": ("ort", "standort", "location"),
        "url": ("stellenanzeige", "url", "link", "anzeige"),
        "source": ("quelle", "source"),
        "fit_class": ("fit-klasse", "fitklasse", "fit"),
        "disposition": ("disposition", "status", "verbleib"),
        "note": (
            "hinweis / haupt-gap",
            "hinweis/haupt-gap",
            "hinweis",
            "haupt-gap",
            "haupt gap",
            "notiz",
        ),
        "last_seen": ("zuletzt gesehen", "zuletzt", "last seen"),
        "application_ref": (
            "bewerbungs-id",
            "bewerbung id",
            "bewerbungs id",
            "application id",
        ),
    },
}

#: Felder ohne die eine Zeile nicht importierbar ist.
REQUIRED_FIELDS: dict[SheetKind, tuple[str, ...]] = {
    SheetKind.BEWERBUNGEN: ("company", "title"),
    SheetKind.VERLAUF: ("application_ref",),
    SheetKind.STELLENHISTORIE: ("company", "title"),
}


def fold_text(text: str) -> str:
    """Normalisiert Text fuer vergleichbares Mapping (Umlaute, Gross/Klein).

    Args:
        text: Beliebiger Rohtext (Kopfzeile, Firmenname, Statuswert).

    Returns:
        Kleingeschriebener Text mit aufgelosten Umlauten (ae/oe/ue/ss)
        und auf einfache Leerzeichen komprimierten Whitespace-Folgen.
    """
    return " ".join(text.casefold().translate(_UMLAUT_FOLD).split())


def normalize_header(header: object) -> str:
    """Normalisiert eine Kopfzeile fuer den Synonymvergleich.

    Args:
        header: Roher Kopfzellenwert (meist str, kann None sein).

    Returns:
        Normalisierter Text; fuehrende/abschliessende Zeichensetzung wie
        ':' wird entfernt. Leere oder None-Kopfzeilen liefern ''.
    """
    if header is None:
        return ""
    text = fold_text(str(header))
    return text.rstrip(":").strip()


def resolve_sheet_kind(sheet_name: str) -> SheetKind | None:
    """Erkennt den Blattnamen als eine der drei Datenblattarten.

    Args:
        sheet_name: Blattnamen aus dem Workbook.

    Returns:
        Die Blattart oder None (z. B. Dashboard, Listen -> nicht importieren).
    """
    return _SHEET_NAME_ALIASES.get(fold_text(sheet_name))


@dataclass(frozen=True)
class ColumnMapping:
    """Erkanntes Kopfzeilen-Mapping eines Datenblatts.

    Attribute:
        sheet: Blattart des Mappings.
        field_to_index: Kanonisches Feld -> 0-basierte Spaltennummer.
        field_to_header: Kanonisches Feld -> originaler Kopfzeilentext.
        unknown_headers: (Spaltennummer, Kopfzeile) aller nicht zugeordneten
            Spalten; diese werden spaeter als Notiz uebernommen.
        missing_required: Fehlende Pflichtfelder des Blatts.
    """

    sheet: SheetKind
    field_to_index: Mapping[str, int]
    field_to_header: Mapping[str, str]
    unknown_headers: tuple[tuple[int, str], ...]
    missing_required: tuple[str, ...]


def map_headers(
    sheet: SheetKind,
    headers: Sequence[object],
    overrides: Mapping[str, str] | None = None,
) -> ColumnMapping:
    """Ordnet Kopfzeilen kanonischen Feldern zu (Synonyme + Overrides).

    Overrides gewinnen vor der automatischen Erkennung. Eine Spalte wird
    hoechstens einem Feld zugeordnet; bei mehreren Kandidaten gewinnt die
    erste Spalte, die uebrigen bleiben unbekannt. Unbekannte Spalten werden
    nie geraten.

    Args:
        sheet: Blattart mit zugehoeriger Synonymtabelle.
        headers: Rohkopfzeile in Spaltenreihenfolge.
        overrides: Optional 'kanonisches Feld -> Kopfzeilentext' fuer die
            Korrektur durch den Nutzer (Vergleich normalisiert).

    Returns:
        Das ColumnMapping einschliesslich unbekannter Spalten und fehlender
        Pflichtfelder.

    Raises:
        ValueError: Wenn ein Override auf eine nicht existierende Kopfzeile
            zeigt oder ein unbekanntes Feld nennt.
    """
    synonyms = SHEET_SYNONYMS[sheet]
    normalized = [normalize_header(header) for header in headers]
    field_to_index: dict[str, int] = {}
    used_columns: set[int] = set()

    if overrides:
        for field, header_text in overrides.items():
            if field not in synonyms:
                raise ValueError(
                    f"Unbekanntes Feld '{field}' im Mapping-Override fuer "
                    f"'{sheet.value}'"
                )
            wanted = normalize_header(header_text)
            try:
                index = normalized.index(wanted)
            except ValueError as exc:
                raise ValueError(
                    f"Override-Kopfzeile '{header_text}' existiert nicht im "
                    f"Blatt '{sheet.value}'"
                ) from exc
            field_to_index[field] = index
            used_columns.add(index)

    for index, header in enumerate(normalized):
        if not header or index in used_columns:
            continue
        for field, synonyms_for_field in synonyms.items():
            if field in field_to_index:
                continue
            if header in synonyms_for_field:
                field_to_index[field] = index
                used_columns.add(index)
                break

    unknown = tuple(
        (index, str(headers[index]))
        for index in range(len(headers))
        if index not in used_columns and normalized[index]
    )
    missing = tuple(f for f in REQUIRED_FIELDS[sheet] if f not in field_to_index)
    field_to_header = {
        field: str(headers[index]) for field, index in field_to_index.items()
    }
    return ColumnMapping(
        sheet=sheet,
        field_to_index=field_to_index,
        field_to_header=field_to_header,
        unknown_headers=unknown,
        missing_required=missing,
    )


def clean_cell(value: object) -> str | None:
    """Bereinigt einen Zellenwert zu Text oder None.

    Zahlen ohne Nachkommanteil werden ohne '.0' geschrieben (gemischte
    ID-Typen), Datums-/Zeitwerte als ISO-Text, Excel-Fehlerwerte wie
    '#ERROR!' als None (robust ignorieren gemäss PHASE2.md).

    Args:
        value: Rohwert aus openpyxl (str, int, float, datetime, None, ...).

    Returns:
        Sauberer Text oder None fuer leere/irrelevante/fehlerhafte Zellen.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "WAHR" if value else "FALSCH"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, datetime):
        if value.time() == datetime.min.time():
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text or _ERROR_VALUE_PATTERN.match(text):
        return None
    return text


def normalize_external_id(value: object) -> str | None:
    """Normalisiert eine Bewerbungs-ID aus gemischten Zelltypen.

    Die echte Tabelle fuehrt IDs teils als Zahl (1.0) und teils als Text
    ('1', '1.0'). Alle Darstellungen derselben Zahl liefern denselben
    Schluessel; Text-IDs (z. B. 'B-12') bleiben unveraendert.

    Args:
        value: Rohwert der ID-Zelle.

    Returns:
        Normalisierte ID als Text oder None bei leerer/fehlerhafter Zelle.
    """
    cleaned = clean_cell(value)
    if cleaned is None:
        return None
    if _NUMERIC_ID_PATTERN.match(cleaned):
        return cleaned.split(".")[0]
    return cleaned


def parse_datetime_text(text: str | None) -> datetime | None:
    """Wandelt ISO-Datums-/Zeittexte in datetime um (naiv erlaubt).

    Args:
        text: Text wie '2024-03-01' oder '2024-03-01 10:00:00' oder None.

    Returns:
        datetime oder None, wenn der Text fehlt oder nicht parsebar ist.
    """
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
