"""Reine Kennzahlen-Funktionen ueber Bewerbungen (T15).

Alle Funktionen nehmen Listen von ``ApplicationRecord`` entgegen und sind
ohne Datenbank, UI oder Netzwerk testbar. Grundgesamtheit ist immer die
uebergebene_records-Liste; der Aufrufer waehlt also bevoelkert
(z. B. nur Bewerbungen mit Status APPLIED oder spaeter).

Randfall-Politik: Fehlende Daten werden nie erfunden. Verhaeltnisse mit
Nenner 0 liefern ``Ratio.value is None``, Mittelwerte ohne gueltige
Stichprobe liefern ein Stats-Objekt mit ``mean_days=None``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Sequence

from jobcockpit.domain.models import JobStatus
from jobcockpit.statistics.models import ApplicationRecord, Ratio, WeekPoint

__all__ = [
    "MISSING_GROUP",
    "ResponseTimeStats",
    "applications_in_period",
    "count_by",
    "response_ratio",
    "rejection_ratio",
    "interview_ratio",
    "response_time_stats",
    "weekly_application_series",
]

#: Gruppen-Etikett fuer Datensatze ohne Angabe in dieser Spalte.
MISSING_GROUP = "(ohne Angabe)"

#: Statuscodes, die eine Absage bedeuten (NO_INTEREST ist keine Absage,
#: sondern eine eigene Ablehnung durch den Nutzer).
_REJECTION_STATUSES: frozenset[str] = frozenset({JobStatus.REJECTED.value})

#: Statuscodes, die ein erreichtes Interview belegen.
_INTERVIEW_STATUSES: frozenset[str] = frozenset(
    {JobStatus.INTERVIEW.value, JobStatus.OFFER.value}
)

#: Erlaubte Gruppierungsschluessel fuer ``count_by``.
GroupKey = Literal["status", "fit_class", "area", "source"]


@dataclass(frozen=True)
class ResponseTimeStats:
    """Statistik der Tage bis zur ersten Rueckmeldung.

    Attribute:
        mean_days: Mittlere Kalender-Tage bis zur Antwort oder None, wenn
            keine gueltige Stichprobe existiert.
        sample_size: Anzahl beruecksichtigter Bewerbungen mit Bewerbung
            und Antwort in korrekter Reihenfolge.
        invalid_count: Anzahl Datensaetze mit Antwort vor der Bewerbung
            (Datenfehler); sie fliessen nicht in den Mittelwert ein.
    """

    mean_days: float | None
    sample_size: int
    invalid_count: int


def applications_in_period(
    records: Sequence[ApplicationRecord],
    start: date | None,
    end: date | None,
) -> list[ApplicationRecord]:
    """Filtert Bewerbungen nach dem Bewerbungsdatum (inkl. Randtage).

    Ohne ``applied_at``-Datum ist keine Zeitraumordnung moeglich: Sind
    Start oder Ende gesetzt, fallen solche Datensaetze heraus; sind beide
    None, wird die Liste unveraendert (als neue Liste) zurueckgegeben.

    Args:
        records: Zu filternde Bewerbungen.
        start: Erster Tag (inklusive) oder None fuer 'von jeher'.
        end: Letzter Tag (inklusive) oder None fuer 'bis unbegrenzt'.

    Returns:
        Liste der Bewerbungen mit ``applied_at`` im Zeitraum.

    Raises:
        ValueError: start liegt nach end.
    """
    if start is not None and end is not None and start > end:
        raise ValueError(f"start {start} liegt nach end {end}")
    if start is None and end is None:
        return list(records)
    result: list[ApplicationRecord] = []
    for record in records:
        if record.applied_at is None:
            continue
        applied_day = record.applied_at.date()
        if start is not None and applied_day < start:
            continue
        if end is not None and applied_day > end:
            continue
        result.append(record)
    return result


def count_by(
    records: Sequence[ApplicationRecord],
    key: GroupKey,
) -> dict[str, int]:
    """Zaehlt Bewerbungen je Auspraegung eines Merkmals.

    Leere Werte (None oder leerer String) landen unter ``MISSING_GROUP``.

    Args:
        records: Zu zaehlende Bewerbungen.
        key: Merkmal: 'status', 'fit_class', 'area' oder 'source'.

    Returns:
        Dict in deterministischer Reihenfolge: Anzahl absteigend,
        bei Gleichstand das Etikett aufsteigend.

    Raises:
        ValueError: key ist kein erlaubtes Merkmal.
    """
    if key not in ("status", "fit_class", "area", "source"):
        raise ValueError(
            f"Unbekanntes Gruppierungsmerkmal {key!r}; erlaubt: "
            "status, fit_class, area, source"
        )
    counts: dict[str, int] = {}
    for record in records:
        raw = getattr(record, key)
        label = MISSING_GROUP if not raw else str(raw)
        counts[label] = counts.get(label, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return dict(ordered)


def response_ratio(records: Sequence[ApplicationRecord]) -> Ratio:
    """Anteil der Bewerbungen mit mindestens einer Rueckmeldung."""
    numerator = sum(1 for record in records if record.first_response_at is not None)
    return Ratio(numerator=numerator, denominator=len(records))


def rejection_ratio(records: Sequence[ApplicationRecord]) -> Ratio:
    """Anteil der Bewerbungen mit aktuellem Status REJECTED.

    NO_INTEREST (Nutzer ohne Interesse) ist fachlich keine Absage und
    zaehlt nicht in den Zaehler.
    """
    numerator = sum(
        1 for record in records if record.status in _REJECTION_STATUSES
    )
    return Ratio(numerator=numerator, denominator=len(records))


def interview_ratio(records: Sequence[ApplicationRecord]) -> Ratio:
    """Anteil der Bewerbungen, die ein Interview erreicht haben.

    Zaehlen tut der aktuelle Status INTERVIEW/OFFER oder das von der
    Historie gesetzte Merkmal ``reached_interview`` (damit eine spaetere
    Absage das erreichte Interview nicht versteckt).
    """
    numerator = sum(
        1
        for record in records
        if record.reached_interview or record.status in _INTERVIEW_STATUSES
    )
    return Ratio(numerator=numerator, denominator=len(records))


def response_time_stats(records: Sequence[ApplicationRecord]) -> ResponseTimeStats:
    """Mittlere Kalender-Tage von der Bewerbung bis zur ersten Antwort.

    Datensaetze ohne Bewerbung oder ohne Antwort fehlen in der Stichprobe;
    Datensaetze mit Antwort vor der Bewerbung (Datenfehler) werden gezaehlt,
    aber nicht gemittelt.

    Args:
        records: Bewerbungen mit moeglichen Zeitstempeln.

    Returns:
        ``ResponseTimeStats``; ``mean_days`` ist None ohne gueltige Probe.
    """
    gaps: list[int] = []
    invalid = 0
    for record in records:
        if record.applied_at is None or record.first_response_at is None:
            continue
        gap = (
            record.first_response_at.date() - record.applied_at.date()
        ).days
        if gap < 0:
            invalid += 1
            continue
        gaps.append(gap)
    if not gaps:
        return ResponseTimeStats(mean_days=None, sample_size=0, invalid_count=invalid)
    return ResponseTimeStats(
        mean_days=sum(gaps) / len(gaps),
        sample_size=len(gaps),
        invalid_count=invalid,
    )


def weekly_application_series(
    records: Sequence[ApplicationRecord],
    start: date,
    end: date,
) -> list[WeekPoint]:
    """Bewerbungen pro Kalenderwoche (Wochen beginnen am Montag).

    Der Zeitraum wird auf volle Wochen ausgeweitet: gezaehlt wird ab dem
    Montag der Startwoche bis zum Sonntag der Endwoche. Bewerbungen ohne
    ``applied_at``-Datum koennen keiner Woche zugeordnet werden und
    fehlen in der Reihe.

    Args:
        records: Bewerbungen mit moeglichem Bewerbungsdatum.
        start: Fruehester betrachteter Tag.
        end: Spaetester betrachteter Tag.

    Returns:
        Eine Woche pro Eintrag (auch wochen ohne Bewerbungen mit count 0),
        aufsteigend nach Montag.

    Raises:
        ValueError: start liegt nach end.
    """
    if start > end:
        raise ValueError(f"start {start} liegt nach end {end}")
    monday = start - timedelta(days=start.weekday())
    last_monday = end - timedelta(days=end.weekday())
    points: list[WeekPoint] = []
    week_start: date = monday
    while week_start <= last_monday:
        iso_year, iso_week, _ = week_start.isocalendar()
        points.append(
            WeekPoint(
                week_start=week_start,
                label=f"{iso_year}-KW{iso_week:02d}",
                count=0,
            )
        )
        week_start += timedelta(days=7)
    index = {point.week_start: point for point in points}
    buckets: dict[date, int] = {}
    for record in records:
        if record.applied_at is None:
            continue
        applied_day: date = record.applied_at.date()
        week_of_day = applied_day - timedelta(days=applied_day.weekday())
        if week_of_day not in index:
            continue
        buckets[week_of_day] = buckets.get(week_of_day, 0) + 1
    return [
        WeekPoint(
            week_start=point.week_start,
            label=point.label,
            count=buckets.get(point.week_start, 0),
        )
        for point in points
    ]

