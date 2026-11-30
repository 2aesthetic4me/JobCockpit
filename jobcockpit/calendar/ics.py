"""ICS-Export nach RFC 5545 (T14).

Exportiert nur bestaetigte Termine; vorgeschlagene Termine verlassen das
System nie, weil sie noch nicht vom Benutzer angenommen wurden. Die
Zeitzone Europe/Berlin wird als VTIMEZONE mit RRULE-Block exportiert,
DTSTART/DTEND tragen `TZID=Europe/Berlin` und bleiben damit korrekt,
unabhaengig von Sommerzeit- und Winterzeitwochen.

Zeilen werden gemäss RFC 5545 mit CRLF beendet, Textfelder escapet und
laengere Zeilen bei 75 Octets gefaltet (Fortsetzung mit Leerzeichen).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from jobcockpit.calendar.models import CalendarEvent, EventStatus

#: Produzenten-Kennung der exportierten Kalenderdatei.
PRODID = "-//JobCockpit//Kalender-Export//DE"

#: RFC-5545-maximale Zeilenlaenge in Octets (ohne CRLF).
_MAX_LINE_OCTETS = 75


def _escape_text(value: str) -> str:
    """Escaped Textwerte nach RFC 5545, Abschnitt 3.3.11.

    Args:
        value: Rohtext (z. B. Titel, Ort, Notiz).

    Returns:
        Text mit escapetem Rueckstrich, Semikolon, Komma und Zeilenum-
        bruechen.
    """
    escaped = value.replace("\\", "\\\\")
    escaped = escaped.replace(";", "\\;").replace(",", "\\,")
    escaped = escaped.replace("\r\n", "\\n").replace("\n", "\\n")
    return escaped


def _stamp_utc(moment: datetime) -> str:
    """Formatisiert einen UTC-Zeitpunkt als RFC-5545-UTC-Stempel.

    Args:
        moment: Aware oder naive Zeit; naive wird als UTC behandelt.

    Returns:
        Text wie '20260101T120000Z'.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _stamp_local(local_naive: datetime) -> str:
    """Formatisiert naive Berliner Wandzeit als RFC-5545-Lokalzeit.

    Args:
        local_naive: Naive Berliner Wandzeit.

    Returns:
        Text wie '20260329T100000' (ohne Z, mit TZID-Parameter).
    """
    return local_naive.strftime("%Y%m%dT%H%M%S")


def _fold_line(line: str) -> str:
    """Faltet eine Kalenderzeile auf maximal 75 Octets pro physischer Zeile.

    Fortsetzungszeilen beginnen mit einem Leerzeichen. Die Faltung
    achtet auf UTF-8-Octets und trennt nie mitten in einem Zeichen.

    Args:
        line: logische Zeile ohne CRLF.

    Returns:
        Ein oder mehrere durch CRLF getrennte physische Zeilen.
    """
    if len(line.encode("utf-8")) <= _MAX_LINE_OCTETS:
        return line
    parts: list[str] = []
    current = ""
    current_octets = 0
    limit = _MAX_LINE_OCTETS
    for char in line:
        char_octets = len(char.encode("utf-8"))
        if current_octets + char_octets > limit:
            parts.append(current)
            current = " " + char
            current_octets = 1 + char_octets
            limit = _MAX_LINE_OCTETS
        else:
            current += char
            current_octets += char_octets
    parts.append(current)
    return "\r\n".join(parts)


def _timezone_block() -> list[str]:
    """Liefert den VTIMEZONE-Block fuer Europe/Berlin.

    Returns:
        Logische Zeilen des VTIMEZONE-Blocks mit den EU-Umstellregeln
        (letzter Sonntag Maerz/Oktober, Wechsel 01:00 UTC).
    """
    return [
        "BEGIN:VTIMEZONE",
        "TZID:Europe/Berlin",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:+0100",
        "TZOFFSETTO:+0200",
        "TZNAME:CEST",
        "DTSTART:19700329T010000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
        "END:DAYLIGHT",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:+0200",
        "TZOFFSETTO:+0100",
        "TZNAME:CET",
        "DTSTART:19701025T010000",
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]


def _event_block(event: CalendarEvent, dtstamp: str) -> list[str]:
    """Liefert die logischen Zeilen eines VEVENT.

    Args:
        event: bestaetigter Termin.
        dtstamp: UTC-Stempel fuer DTSTAMP.

    Returns:
        Logische Zeilen von BEGIN:VEVENT bis END:VEVENT.
    """
    lines = [
        "BEGIN:VEVENT",
        f"UID:jobcockpit-event-{event.id}@jobcockpit.local",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;TZID=Europe/Berlin:{_stamp_local(event.start_local)}",
        f"DTEND;TZID=Europe/Berlin:{_stamp_local(event.end_local)}",
        f"SUMMARY:{_escape_text(event.title)}",
        "STATUS:CONFIRMED",
    ]
    if event.location:
        lines.append(f"LOCATION:{_escape_text(event.location)}")
    if event.link:
        lines.append(f"URL:{event.link}")
    if event.note:
        lines.append(f"DESCRIPTION:{_escape_text(event.note)}")
    if event.reminder_minutes is not None:
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"TRIGGER:-PT{event.reminder_minutes}M",
                f"DESCRIPTION:{_escape_text(event.title)}",
                "END:VALARM",
            ]
        )
    lines.append("END:VEVENT")
    return lines


def render_ics(
    events: list[CalendarEvent],
    *,
    generated_at: datetime | None = None,
) -> str:
    """Erzeugt den ICS-Text fuer alle bestaetigten Termine.

    Args:
        events: Terminliste; nicht bestaetigte Termine werden ignoriert.
        generated_at: UTC-Zeit fuer DTSTAMP; Standard: jetzt. Tests
            setzen eine feste Zeit, um deterministisch zu vergleichen.

    Returns:
        Vollstaendiger ICS-Text mit CRLF-Zeilenenden.
    """
    confirmed = [
        event for event in events if event.status is EventStatus.BESTAETIGT
    ]
    stamp = _stamp_utc(generated_at or datetime.now(timezone.utc))
    logical: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
    ]
    logical.extend(_timezone_block())
    for event in confirmed:
        logical.extend(_event_block(event, stamp))
    logical.append("END:VCALENDAR")
    folded = [_fold_line(line) for line in logical]
    return "\r\n".join(folded) + "\r\n"


def export_ics(
    events: list[CalendarEvent],
    path: Path,
    *,
    generated_at: datetime | None = None,
) -> Path:
    """Schreibt den ICS-Export als Datei (UTF-8, CRLF).

    Args:
        events: Terminliste; nur bestaetigte Termine werden exportiert.
        path: Zieldatei; Elternverzeichnisse werden angelegt.
        generated_at: UTC-Zeit fuer DTSTAMP (Determinismus in Tests).

    Returns:
        Der Pfad der geschriebenen Datei.

    Raises:
        OSError: Die Datei konnte nicht geschrieben werden.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render_ics(events, generated_at=generated_at)
    path.write_text(text, encoding="utf-8", newline="")
    return path
