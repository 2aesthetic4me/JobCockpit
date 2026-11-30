"""Einheitliche lesbare Formatierung fuer Liste, Detail und Startseite.

Die Funktionen ersetzen rohe ISO-Zeitstempel (z. B.
``2026-10-05 11:16:53.421076+00:00``) und uneinheitliche Match-Angaben
("95 Punkte" neben "95%") durch eine einzige deutsche Anzeige (T23).

Seit T25 liefert das Modul ausserdem die Statusfarben der Bewerbungsliste
(``status_color``) und entscheidet, ob eine Frist dringend ist
(``deadline_is_urgent``). Seit T44 waehlt ``format_deadline`` die angezeigte
Frist aus Bewerbung und extrahiertem Stellendetail. Alle diese Funktionen
sind rein ohne GUI, damit sie ohne Fenster testbar bleiben.

Zeitangaben erscheinen in Berliner Lokalzeit. Dafuer nutzt das Modul die
tzdata-freien Regeln aus ``jobcockpit.calendar.berlin_time``, weil
``zoneinfo.ZoneInfo("Europe/Berlin")`` auf dieser Windows-Installation ohne
tzdata-Paket fehlschlaegt. Wie im Praesentator (``_as_utc``) gelten naive
Zeitstempel als UTC.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from jobcockpit.calendar.berlin_time import utc_to_local

#: Anzeige fuer fehlende Werte (Gestrich).
EMPTY = "—"

#: Anzeige, wenn zu einer Stelle nirgends eine Frist bekannt ist (T44).
DEADLINE_NOT_GIVEN = "nicht angegeben"

#: Rueckfallfarbe (hell, dunkel) fuer unbekannte Statuscodes (T25).
FALLBACK_STATUS_COLOR: tuple[str, str] = ("#e4e4e4", "#3a3a3a")

#: Hintergrundfarbe je Statuscode als Paar (hell, dunkel) (T25).
#: Die hellen Varianten sind gedeckte Toenen mit dunkler Schrift, die
#: dunklen Varianten abgedunkelte Flechen mit heller Schrift; beide passen
#: zum ttk-Hintergrund der jeweiligen Stufe.
_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "NEW": ("#cfe3f5", "#20364a"),
    # T35: 'Neu gefunden' (Quellenlauf) in gedecktem Tuerkis, deutlich
    # unterscheidbar vom Blau von 'Neu'.
    "FOUND": ("#cbe9e4", "#1f4441"),
    "INTERESTING": ("#f6ecb4", "#4a431f"),
    "READY_TO_APPLY": ("#f8dcb8", "#4d3a24"),
    "APPLIED": ("#cfe8d2", "#2c4433"),
    "INTERVIEW": ("#ddd2f0", "#3b3154"),
    "OFFER": ("#b9e2c3", "#20502f"),
    "REJECTED": ("#f3c6c6", "#4e2a2a"),
    "NO_INTEREST": ("#d9d9d9", "#383838"),
    "ARCHIVED": ("#d8d2c4", "#37342c"),
}


def _as_utc(moment: datetime) -> datetime:
    """Deutet einen Zeitstempel wie im Praesentator als UTC-Zeit.

    Args:
        moment: Naive oder aware Zeit; naive Werte gelten als UTC.

    Returns:
        Aware UTC-Zeit.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _to_berlin(moment: datetime) -> datetime:
    """Rechnet einen Zeitstempel in naive Berliner Wandzeit um.

    Args:
        moment: Naive oder aware Zeit; naive Werte gelten wie im
            Praesentator als UTC.

    Returns:
        Naive Berliner Lokalzeit (Sommer-/Winterzeit beruecksichtigt).
    """
    return utc_to_local(_as_utc(moment))


def format_date(value: datetime | None) -> str:
    """Formatisiert ein Datum als ``TT.MM.JJJJ`` oder ``—``.

    Args:
        value: Zeitstempel (naiv gilt als UTC) oder None.

    Returns:
        Berliner Datumsanzeige, z. B. ``07.11.2026``; None als ``—``.
    """
    if value is None:
        return EMPTY
    return _to_berlin(value).strftime("%d.%m.%Y")


def _parse_iso_date(text: str) -> date | None:
    """Versucht, einen ISO-Datums- oder ISO-Zeitstempeltext zu deuten.

    Args:
        text: gespeicherter Rohwert, typisch ``YYYY-MM-DD`` aus der
            Detail-Aufbereitung, moeglichweise auch ein vollstaendiger
            ISO-Zeitstempel.

    Returns:
        Das Datum oder None, wenn der Text kein ISO-Datum enthaelt.
    """
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def format_deadline(
    application_deadline: datetime | None,
    detail_deadline: str,
    empty: str = DEADLINE_NOT_GIVEN,
) -> str:
    """Waehlt die Frist-Anzeige aus Bewerbung und Stellendetail (T44).

    Die fruehere Anzeige stand als verschachtelter Ausdruck direkt im f-String
    des Detailtexts; wegen der Operator-Praezedenz wurde die aus dem
    Anzeigentext extrahierte Frist regelmaessig von "nicht angegeben"
    verdeckt. Diese reine Funktion legt die Reihenfolge fest: zuerst die in
    der Bewerbung hinterlegte Frist, dann die extrahierte Detailfrist,
    zuletzt der Platzhalter.

    Args:
        application_deadline: Frist der Bewerbung (naiv gilt als UTC) oder None.
        detail_deadline: aus dem Anzeigentext extrahierte Frist als ISO-Datum,
            sonst leer.
        empty: Text, wenn beide Quellen leer sind.

    Returns:
        Datumsanzeige ``TT.MM.JJJJ``. Ein Detailwert, der kein ISO-Datum ist,
        wird unveraendert zurueckgegeben, damit nichts erfunden oder
        versteckt wird.
    """
    if application_deadline is not None:
        return format_date(application_deadline)
    candidate = (detail_deadline or "").strip()
    if not candidate:
        return empty
    parsed = _parse_iso_date(candidate)
    if parsed is None:
        return candidate
    return parsed.strftime("%d.%m.%Y")


def format_datetime(value: datetime | None) -> str:
    """Formatisiert einen Zeitstempel als ``TT.MM.JJJJ HH:MM`` (Berlin).

    Args:
        value: Zeitstempel (naiv gilt als UTC) oder None.

    Returns:
        Berliner Lokalzeit ohne Sekunden, z. B. ``05.10.2026 13:16``;
        None als ``—``.
    """
    if value is None:
        return EMPTY
    return _to_berlin(value).strftime("%d.%m.%Y %H:%M")


def format_match(score: int | None) -> str:
    """Formatisiert Match-Punkte einheitlich als ``NN %`` oder ``—``.

    Args:
        score: Punkte von 0 bis 100 oder None.

    Returns:
        Anzeige wie ``18 %``; None als ``—``.

    Raises:
        ValueError: Wenn ``score`` ausserhalb von 0 bis 100 liegt; solche
            Werte stammen aus beschadigten Daten und werden nicht versteckt.
    """
    if score is None:
        return EMPTY
    if not 0 <= score <= 100:
        raise ValueError(f"Match-Punkte ausserhalb 0-100: {score}")
    return f"{score} %"


def status_color(code: str) -> tuple[str, str]:
    """Gibt die Hintergrundfarbe eines Status als Paar (hell, dunkel) (T25).

    Args:
        code: Statuscode wie ``NEW`` oder ``APPLIED``; die Gross-/
            Kleinschreibung muss exakt zum Seed in ``storage.schema`` passen.

    Returns:
        Hex-Paar ``(helle Variante, dunkle Variante)``. Unbekannte, leere
        oder falsch geschriebene Codes erhalten ``FALLBACK_STATUS_COLOR``;
        es wird nie eine Farbe erfunden.
    """
    return _STATUS_COLORS.get(code, FALLBACK_STATUS_COLOR)


def deadline_is_urgent(deadline: datetime | None, now: datetime) -> bool:
    """Entscheidet, ob eine Frist rot als dringend markiert wird (T25).

    Args:
        deadline: Frist oder None; naive Werte gelten wie im Praesentator
            als UTC.
        now: Bezugszeitpunkt, typisch ``datetime.now(timezone.utc)``;
            naive Werte gelten als UTC.

    Returns:
        True, wenn die Frist weniger als 7 Tage entfernt oder bereits
        verstrichen ist. ``None`` und ein Abstand von genau 7 Tagen sind
        nicht dringend.
    """
    if deadline is None:
        return False
    return _as_utc(deadline) - _as_utc(now) < timedelta(days=7)
