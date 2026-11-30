"""Berliner Lokalzeit ohne System-tzdata (T14).

Die Windows-Umgebung dieser Installation hat keine ``tzdata``-Datenbank,
``zoneinfo.ZoneInfo("Europe/Berlin")`` schlaegt dort fehl. Dieses Modul
bildet die EU-Sommerzeitregeln fuer Europe/Berlin deterministisch mit
der Standardbibliothek ab:

- Sommerzeit (CEST, UTC+2): von letzter Sonntag Maerz 02:00 Lokalzeit
  (Umstellung 01:00 UTC) bis letzter Sonntag Oktober 03:00 CEST
  (Umstellung 01:00 UTC auf 02:00 MESZ).
- Winterzeit (CET, UTC+1): uebrige Zeit.

Dokumentierte Randfall-Politik fuer naive Lokalzeiten:
- Luecke am Maerz-Sonntag (02:00-02:59 Lokalzeit existiert nicht):
  solche Zeiten werden als Sommerzeit (UTC+2) interpretiert.
- Uberlappung am Oktober-Sonntag (02:00-02:59 Lokalzeit tritt zweimal
  auf): solche Zeiten werden als Winterzeit (UTC+1) interpretiert.

Alle Funktionen arbeiten auf naive ``datetime``-Werten, die Berliner
Wanduhrzeit bedeuten, und auf aware UTC-Werten.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

#: IANA-Name der einzigen unterstuetzten Kalenderzeitzone.
BERLIN_TZID = "Europe/Berlin"

#: Winterzeit-Abstand zu UTC (CET).
CET_OFFSET = timedelta(hours=1)

#: Sommerzeit-Abstand zu UTC (CEST).
CEST_OFFSET = timedelta(hours=2)


def _last_sunday(year: int, month: int) -> date:
    """Liefert den letzten Sonntag eines Monats.

    Args:
        year: Kalenderjahr.
        month: Kalendermonat (1-12).

    Returns:
        Datum des letzten Sonntags des Monats.
    """
    if month == 12:
        day = 31
    else:
        # Naechster Monat, Tag 0 == letzter Tag des aktuellen Monats.
        day = (date(year, month + 1, 1) - timedelta(days=1)).day
    candidate = date(year, month, day)
    # date.weekday(): Montag=0 ... Sonntag=6
    offset = (candidate.weekday() - 6) % 7
    return candidate - timedelta(days=offset)


def dst_start_local(year: int) -> datetime:
    """Erster Moment der Sommerzeit eines Jahres als Berliner Lokalzeit.

    Args:
        year: Kalenderjahr.

    Returns:
        Naive Lokalzeit des letzten Sonntags im Maerz, 02:00 Uhr.
    """
    return datetime.combine(_last_sunday(year, 3), time(2, 0))


def dst_start_utc(year: int) -> datetime:
    """Uebergang zur Sommerzeit als aware UTC-Zeitpunkt.

    Args:
        year: Kalenderjahr.

    Returns:
        Aware UTC-Zeit des letzten Sonntags im Maerz, 01:00 UTC.
    """
    return datetime.combine(_last_sunday(year, 3), time(1, 0), tzinfo=timezone.utc)


def dst_end_utc(year: int) -> datetime:
    """Uebergang zur Winterzeit als aware UTC-Zeitpunkt.

    Args:
        year: Kalenderjahr.

    Returns:
        Aware UTC-Zeit des letzten Sonntags im Oktober, 01:00 UTC.
    """
    return datetime.combine(_last_sunday(year, 10), time(1, 0), tzinfo=timezone.utc)


def dst_end_local(year: int) -> datetime:
    """Erste lokale Ueberlappung des Winterzeit-Uebergangs eines Jahres.

    Am letzten Oktober-Sonntag laeuft die Uhr von 03:00 CEST auf 02:00
    CET zurueck; die Lokalzeit 02:00 wird dabei zweimal durchlaufen.
    Diese Funktion liefert den ersten dieser beiden Momente (CEST).

    Args:
        year: Kalenderjahr.

    Returns:
        Naive Lokalzeit des letzten Sonntags im Oktober, 02:00 Uhr.
    """
    return datetime.combine(_last_sunday(year, 10), time(2, 0))


def is_dst(local_naive: datetime) -> bool:
    """Prueft, ob eine naive Berliner Lokalzeit in der Sommerzeit liegt.

    Randfaelle gemaess Modul-Dokumentation: Die Maerz-Luecke (02:00 bis
    02:59 des Umstellungssonntags) gilt als Sommerzeit, die Oktober-
    Ueberlappung (02:00 bis 02:59) gilt als Winterzeit.

    Args:
        local_naive: Naive Berliner Wandzeit.

    Returns:
        True bei Sommerzeit (CEST), sonst False (CET).
    """
    if local_naive.tzinfo is not None:
        raise ValueError("is_dst erwartet eine naive Berliner Lokalzeit")
    year = local_naive.year
    start = dst_start_local(year)
    end = dst_end_local(year)
    return start <= local_naive < end


def berlin_offset(local_naive: datetime) -> timedelta:
    """Liefert den UTC-Abstand einer naive Berliner Lokalzeit.

    Args:
        local_naive: Naive Berliner Wandzeit.

    Returns:
        ``CEST_OFFSET`` (UTC+2) in der Sommerzeit sonst ``CET_OFFSET``
        (UTC+1).
    """
    return CEST_OFFSET if is_dst(local_naive) else CET_OFFSET


def local_to_utc(local_naive: datetime) -> datetime:
    """Rechnet naive Berliner Wandzeit in einen aware UTC-Zeitpunkt um.

    Args:
        local_naive: Naive Berliner Wandzeit.

    Returns:
        Aware ``datetime`` mit ``timezone.utc``.
    """
    offset = berlin_offset(local_naive)
    return (local_naive - offset).replace(tzinfo=timezone.utc)


def utc_to_local(utc_dt: datetime) -> datetime:
    """Rechnet einen UTC-Zeitpunkt in naive Berliner Wandzeit um.

    Die Umstellungsmomente werden auf der UTC-Zeitskala bestimmt
    (letzter Sonntag Maerz bzw. Oktober, 01:00 UTC); damit ist die
    Rueckrechnung auch in der Herbst-Ueberlappung eindeutig.

    Args:
        utc_dt: Aware UTC-Zeit (jede Zeitzone mit Offset erlaubt).

    Returns:
        Naive Berliner Wandzeit.

    Raises:
        ValueError: Wenn ``utc_dt`` keine aware Zeit ist.
    """
    if utc_dt.tzinfo is None:
        raise ValueError("utc_to_local erwartet eine aware UTC-Zeit")
    utc_dt = utc_dt.astimezone(timezone.utc)
    # Prueft UTC-Momente um den Jahreswechsel gegen beide Jahre.
    summer = any(
        dst_start_utc(year) <= utc_dt < dst_end_utc(year)
        for year in (utc_dt.year - 1, utc_dt.year, utc_dt.year + 1)
    )
    offset = CEST_OFFSET if summer else CET_OFFSET
    return utc_dt.replace(tzinfo=None) + offset


def format_local(local_naive: datetime) -> str:
    """Formatisiert naive Berliner Wandzeit als Speicher-ISO-Text.

    Args:
        local_naive: Naive Berliner Wandzeit.

    Returns:
        ISO-8601-Text ohne Sekunden, z. B. '2026-03-29T10:00'.
    """
    return local_naive.isoformat(timespec="minutes")


def parse_local(text: str) -> datetime:
    """Parst einen Speicher-ISO-Text als naive Berliner Wandzeit.

    Args:
        text: ISO-8601-Text ohne Zonenangabe (Sekunden optional).

    Returns:
        Naive ``datetime``.

    Raises:
        ValueError: Wenn der Text keine naive ISO-Zeit ist.
    """
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        raise ValueError(f"Erwartet naive Lokalzeit, erhalten: {text}")
    return parsed
