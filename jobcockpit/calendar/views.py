"""GUI-freie Kalender-Ansichten: Monat, Woche, Agenda (T14).

Die Funktionen sind reine Funktionen ueber ``CalendarEvent``-Listen und
koennen ohne Oberflaeche getestet werden. Wochen beginnen am Montag.
Ein Termin zaehlt zu einem Tag, wenn er an diesem Tag beginnt; das
Agenda-Fenster enthaelt alle Termine, die in den Zeitraum hineinreichen.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from jobcockpit.calendar.models import CalendarEvent, EventStatus

#: Standard-Anzahl Tage der Agenda-Ansicht.
AGENDA_DEFAULT_DAYS = 14


@dataclass(frozen=True)
class DayView:
    """Ein Tag mit den an diesem Tag beginnenden Terminen.

    Args:
        day: Kalenderdatum (Berliner Wandtag).
        events: Beginntermine des Tags, aufsteigend nach Beginn.
        in_month: True, wenn der Tag zum angezeigten Monat gehoert
            (Monatsraster zeigt auch Randtage der Nachbarmonate).
    """

    day: date
    events: tuple[CalendarEvent, ...]
    in_month: bool = True


def month_grid(year: int, month: int) -> list[date]:
    """Liefert das Monatsraster eines Monats vollstaendiger Wochen.

    Das Raster beginnt am Montag der Woche, die den 1. des Monats
    enthaelt, und endet am Sonntag der Woche, die den letzten Tag des
    Monats enthaelt.

    Args:
        year: Kalenderjahr.
        month: Kalendermonat (1-12).

    Returns:
        Liste von Datumswerten (laedtig, 35 oder 42 Eintraege).

    Raises:
        ValueError: Wenn der Monat ungueltig ist.
    """
    first = date(year, month, 1)
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    grid_start = first - timedelta(days=first.weekday())
    grid_end = last + timedelta(days=6 - last.weekday())
    return [grid_start + timedelta(days=offset)
            for offset in range((grid_end - grid_start).days + 1)]


def events_beginning_on(events: list[CalendarEvent], day: date) -> list[CalendarEvent]:
    """Filtert Termine, die an einem Tag beginnen (nach Beginn sortiert).

    Args:
        events: Beliebig sortierte Terminliste.
        day: Zieltag.

    Returns:
        Die Beginntermine des Tags, aufsteigend nach Beginn.
    """
    hits = [event for event in events if event.start_local.date() == day]
    return sorted(hits, key=lambda event: (event.start_local, event.id))


def month_view(
    year: int,
    month: int,
    events: list[CalendarEvent],
    *,
    include_suggestions: bool = True,
) -> list[DayView]:
    """Baut die Monatsansicht als Liste von Tagen mit Terminen.

    Args:
        year: Kalenderjahr.
        month: Kalendermonat (1-12).
        events: Kandidatentermine (z. B. aus ``EventStore.list_in_range``).
        include_suggestions: Auch vorgeschlagene Termine anzeigen.

    Returns:
        Ein ``DayView`` pro Rastertag in Reihenfolge des Monatsrasters.
    """
    usable = _filter_status(events, include_suggestions)
    views: list[DayView] = []
    for day in month_grid(year, month):
        views.append(
            DayView(
                day=day,
                events=tuple(events_beginning_on(usable, day)),
                in_month=day.month == month and day.year == year,
            )
        )
    return views


def week_view(
    week_start: date,
    events: list[CalendarEvent],
    *,
    include_suggestions: bool = True,
) -> list[DayView]:
    """Baut die Wochenansicht fuer die Woche ab ``week_start``.

    Args:
        week_start: Beginn der Woche (ueblicherweise ein Montag).
        events: Kandidatentermine.
        include_suggestions: Auch vorgeschlagene Termine anzeigen.

    Returns:
        Sieben ``DayView``-Eintraege in Wochentagsreihenfolge.
    """
    usable = _filter_status(events, include_suggestions)
    views: list[DayView] = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        views.append(DayView(day=day, events=tuple(events_beginning_on(usable, day))))
    return views


def agenda_view(
    events: list[CalendarEvent],
    today: date,
    *,
    days: int = AGENDA_DEFAULT_DAYS,
    include_suggestions: bool = True,
) -> list[CalendarEvent]:
    """Liefert die Agenda: alle Termine der naechsten ``days`` Tage.

    Ein Termin ist enthalten, wenn er im Zeitfenster [today 00:00,
    today+days 00:00) beginnt oder in es hineinlaeuft.

    Args:
        events: Kandidatentermine.
        today: Heutiger Tag (Bezugsdatum).
        days: Anzahl Tage ab heute (mindestens 1).
        include_suggestions: Auch vorgeschlagene Termine anzeigen.

    Returns:
        Termine aufsteigend nach Beginn.

    Raises:
        ValueError: Wenn ``days`` kleiner als 1 ist.
    """
    if days < 1:
        raise ValueError(f"Agenda-Tage müssen mindestens 1 sein, erhalten: {days}")
    window_start = datetime.combine(today, time(0, 0))
    window_end = window_start + timedelta(days=days)
    usable = _filter_status(events, include_suggestions)
    hits = [
        event
        for event in usable
        if event.start_local < window_end and event.end_local > window_start
    ]
    return sorted(hits, key=lambda event: (event.start_local, event.id))


def _filter_status(
    events: list[CalendarEvent], include_suggestions: bool
) -> list[CalendarEvent]:
    """Filtert vorgeschlagene Termine aus, wenn nicht gewuenscht.

    Args:
        events: Terminliste.
        include_suggestions: True laesst alles durch.

    Returns:
        Gefilterte Liste.
    """
    if include_suggestions:
        return list(events)
    return [
        event for event in events if event.status is EventStatus.BESTAETIGT
    ]
