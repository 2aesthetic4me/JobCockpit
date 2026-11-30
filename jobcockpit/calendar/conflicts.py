"""Terminkonflikte (T14): Ueberlappungen zweier Termine erkennen.

Zwei Termine ueberlappen, wenn jeder vor dem Ende des anderen beginnt
(``a.start < b.end and b.start < a.end``). Beruehrung ohne Ueberlappung
(Ende == Beginn) ist kein Konflikt. Die Funktion ist GUI-frei und
deterministisch sortiert.
"""
from __future__ import annotations

from jobcockpit.calendar.models import CalendarEvent


def find_conflicts(
    events: list[CalendarEvent],
) -> list[tuple[CalendarEvent, CalendarEvent]]:
    """Findet alle Paare sich ueberlappender Termine.

    Args:
        events: Beliebige Terminliste (z. B. aus dem EventStore).

    Returns:
        Paare ``(frueherer Termin, spaeterer Termin)`` sortiert nach dem
        Beginn des ersten Termins; jedes Paar erscheint genau einmal.
    """
    ordered = sorted(events, key=lambda event: (event.start_local, event.id))
    conflicts: list[tuple[CalendarEvent, CalendarEvent]] = []
    for index, first in enumerate(ordered):
        for second in ordered[index + 1:]:
            if second.start_local >= first.end_local:
                # Sortiert: spaetere Termine beginnen erst recht nach Ende.
                break
            # second.start_local < first.end_local und wegen Sortierung
            # first.start_local <= second.start_local < second.end_local:
            # die Ueberlappungsbedingung ist erfuellt.
            conflicts.append((first, second))
    return conflicts


def conflicts_for(
    event: CalendarEvent, events: list[CalendarEvent]
) -> list[CalendarEvent]:
    """Liefert alle Termine, die mit ``event`` ueberlappen.

    Args:
        event: Zu pruefender Termin (darf in ``events`` enthalten sein).
        events: Kandidatenliste.

    Returns:
        Die ueberlappenden anderen Termine, sortiert nach Beginn.
    """
    hits = [
        other
        for other in events
        if other.id != event.id
        and other.start_local < event.end_local
        and event.start_local < other.end_local
    ]
    return sorted(hits, key=lambda other: (other.start_local, other.id))
