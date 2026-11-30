"""Terminvorschlaege aus Mail-Rueckmeldungen (T14).

Kategorien `terminvorschlag` und `einladung` koennen einen Termin-
vorschlag erzeugen. Absolute Daten liefert die Klassifikation bereits
als ISO-Text in `extracted_date`/`extracted_time`. Relative deutsche
Angaben ('morgen', 'naechsten Dienstag', 'uebermorgen') werden aus dem
Auszug gelesen - ausschliesslich mit dem Sendezeitpunkt der Mail als
Bezugsdatum.

Nichts wird geraten: Fehlt ein Datum oder eine Uhrzeit, bleibt
`start_local` leer und der Vorschlag fuehrt eine offene Frage. Jeder
Vorschlag bleibt so lange Vorschlag, bis der Benutzer ihn bestaetigt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final

from jobcockpit.calendar import berlin_time
from jobcockpit.feedback.models import MailCategory, MailFeedbackRecord

#: Kategorien, aus denen Terminvorschlaege abgeleitet werden.
TERMIN_KATEGORIEN: frozenset[MailCategory] = frozenset(
    {MailCategory.TERMINVORSCHLAG, MailCategory.EINLADUNG}
)

#: Standarddauer eines vorgeschlagenen Termins in Minuten, wenn die Mail
#: keine Dauer nennt (als offene Frage gekennzeichnet, nicht als Fakt).
DEFAULT_DURATION_MINUTES: Final[int] = 60

#: Deutsche Wochentagsnamen -> Montag=0 ... Sonntag=6.
_WEEKDAYS: dict[str, int] = {
    "montag": 0,
    "dienstag": 1,
    "mittwoch": 2,
    "donnerstag": 3,
    "freitag": 4,
    "samstag": 5,
    "sonntag": 6,
}

_RELATIVE_DATE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?P<key>uebermorgen|\u00fcbermorgen|morgen|heute|"
    # 'naechste' ist die ASCII-Umschreibung von 'n\u00e4chste'; die Umschreibung
    # besteht aus zwei Buchstaben, darf also nicht in einer Einzelzeichen-Klasse
    # stehen, sonst bleibt 'naechsten Dienstag' unerkannt.
    r"(?:n(?:ae|\u00e4)chste|kommende|diese)[nr]?\s+"
    r"(?P<weekday>montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag))\b",
    re.IGNORECASE,
)

_TIME_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\bum\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*uhr\b|"
    r"\b(?P<hour2>\d{1,2}):(?P<minute2>\d{2})\s*uhr\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EventSuggestion:
    """Ein aus einer Mail abgeleiteter, unbestaetigter Terminvorschlag.

    Args:
        feedback_id: ID der zugrunde liegenden Mail-Rueckmeldung.
        title: Vorschlag fuer den Termintitel.
        start_local: Vorschlag fuer Beginn (Berliner Wandzeit) oder None,
            wenn das Datum oder die Uhrzeit nicht sicher lesbar ist.
        end_local: Vorschlag fuer Ende oder None (ohne Beginn immer None).
        location: Vorschlag fuer den Ort (leer wenn unbekannt).
        application_id: zugeordnete Bewerbung der Mail oder None.
        questions: Offene Punkte, die der Benutzer pruefen oder
            beantworten muss; leer bedeutet vollstaendig lesbar.
        excerpt: Auszug der Mail als Beleg fuer die Herleitung.
    """

    feedback_id: int
    title: str
    start_local: datetime | None
    end_local: datetime | None
    location: str
    application_id: int | None
    questions: tuple[str, ...]
    excerpt: str

    @property
    def is_complete(self) -> bool:
        """True, wenn Beginn und Ende lesbar sind und keine Frage offen ist."""
        return self.start_local is not None and not self.questions


def derive_event_suggestion(record: MailFeedbackRecord) -> EventSuggestion | None:
    """Leitet einen Terminvorschlag aus einer Mail-Rueckmeldung ab.

    Args:
        record: klassifizierte Rueckmeldung (Kategorien terminvorschlag
            oder einladung liefern einen Vorschlag, sonst None).

    Returns:
        Der Vorschlag oder None, wenn die Kategorie keinen Termin
        betrifft.
    """
    if record.category_enum not in TERMIN_KATEGORIEN:
        return None

    questions: list[str] = []
    reference = _reference_date(record.received_at)

    day = _parse_iso_date(record.extracted_date)
    if day is None:
        day = _relative_day(record.excerpt, reference, questions)

    clock = _parse_clock(record.extracted_time)
    if clock is None and day is not None:
        clock = _clock_from_excerpt(record.excerpt, questions)

    start_local: datetime | None = None
    end_local: datetime | None = None
    if day is not None and clock is not None:
        start_local = datetime.combine(day, time(clock[0], clock[1]))
        end_local = start_local + timedelta(minutes=DEFAULT_DURATION_MINUTES)
        questions.append(
            f"Dauer nicht in der Mail genannt; Vorschlag {DEFAULT_DURATION_MINUTES} "
            "Minuten - bitte pruefen."
        )
    elif day is not None and clock is None:
        questions.append("Keine Uhrzeit erkannt; bitte ergaenzen.")
    else:
        questions.append("Kein Termin-Datum erkannt; bitte ergaenzen.")

    if reference is None and day is None:
        questions.append(
            "Sendezeit der Mail nicht lesbar; relative Angaben nicht nutzbar."
        )

    return EventSuggestion(
        feedback_id=record.id,
        title=_title(record),
        start_local=start_local,
        end_local=end_local,
        location=record.extracted_location.strip(),
        application_id=record.application_id,
        questions=tuple(questions),
        excerpt=record.excerpt,
    )


def derive_event_suggestions(
    records: list[MailFeedbackRecord],
) -> list[EventSuggestion]:
    """Leitet Vorschlaege fuer alle terminrelevanten Rueckmeldungen ab.

    Args:
        records: klassifizierte Mail-Rueckmeldungen.

    Returns:
        Vorschlaege in Reihenfolge der Eingabe; nicht terminrelevante
        Rueckmeldungen fehlen.
    """
    suggestions: list[EventSuggestion] = []
    for record in records:
        suggestion = derive_event_suggestion(record)
        if suggestion is not None:
            suggestions.append(suggestion)
    return suggestions


# ----------------------------------------------------------------------
# Interne Helfer
# ----------------------------------------------------------------------


def _title(record: MailFeedbackRecord) -> str:
    """Bestimmt einen sprechenden Vorschlagstitel aus der Rueckmeldung.

    Args:
        record: Mail-Rueckmeldung.

    Returns:
        Titel: extrahierter Job, sonst Betreff, sonst generischer Titel.
    """
    if record.extracted_job.strip():
        return record.extracted_job.strip()
    if record.subject.strip():
        return record.subject.strip()
    if record.extracted_company.strip():
        return f"Termin mit {record.extracted_company.strip()}"
    return "Terminvorschlag aus Mail"


def _reference_date(received_at: str) -> date | None:
    """Liest das Bezugsdatum einer Mail als Berliner Wandtag.

    Args:
        received_at: Sendezeitpunkt als ISO-Text (UTC) oder leer.

    Returns:
        Datum oder None, wenn der Text nicht lesbar ist.
    """
    text = received_at.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return berlin_time.utc_to_local(parsed).date()
    return parsed.date()


def _parse_iso_date(text: str) -> date | None:
    """Parst ein ISO-Datum (YYYY-MM-DD) aus der Klassifikation.

    Args:
        text: Datumstext oder leer.

    Returns:
        Datum oder None.
    """
    text = text.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_clock(text: str) -> tuple[int, int] | None:
    """Parst 'HH:MM' als Stunden/Minuten.

    Args:
        text: Zeittext oder leer.

    Returns:
        (Stunde, Minute) oder None bei ungueltigen Werten.
    """
    text = text.strip()
    if not text:
        return None
    match = re.fullmatch(r"(?P<hour>\d{1,2}):(?P<minute>\d{2})", text)
    if match is None:
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _relative_day(
    excerpt: str, reference: date | None, questions: list[str]
) -> date | None:
    """Liest ein relatives deutsche Datumswort aus dem Mail-Auszug.

    Politik: 'naechste(n) <Wochentag>' und 'kommende(n) <Wochentag>'
    meinen den naechsten dieses Wochentags streng nach dem Bezugsdatum
    (faellt der Bezugsdatum selbst auf den Wochentag, +7 Tage);
    'diesen <Wochentag>' meint den naechsten ab einschliesslich des
    Bezugsdatums. Ohne lesbares Bezugsdatum wird nichts geraten.

    Args:
        excerpt: bereinigter Mail-Auszug.
        reference: Bezugsdatum (Mail-Eingang) oder None.
        questions: Sammelliste fuer offene Punkte (wird ergaenzt).

    Returns:
        Das abgeleitete Datum oder None.
    """
    match = _RELATIVE_DATE_PATTERN.search(excerpt)
    if match is None:
        return None
    if reference is None:
        questions.append(
            "Relative Datumsangabe gefunden, aber Sendezeit der Mail ist "
            "nicht lesbar - Datum bitte manuell ergaenzen."
        )
        return None
    key = _fold_umlaut(match.group("key").lower())
    if key == "heute":
        day = reference
    elif key == "morgen":
        day = reference + timedelta(days=1)
    elif key == "uebermorgen":
        day = reference + timedelta(days=2)
    else:
        weekday = _WEEKDAYS[match.group("weekday").lower()]
        ahead = (weekday - reference.weekday()) % 7
        if key.startswith(("naechste", "kommende")):
            if ahead == 0:
                ahead = 7
        day = reference + timedelta(days=ahead)
    questions.append(
        f"Datum aus relativer Angabe '{match.group('key')}' am Bezugsdatum "
        f"{reference.isoformat()} abgelesen ({day.isoformat()}) - bitte pruefen."
    )
    return day


def _fold_umlaut(text: str) -> str:
    """Normalisiert deutsche Umlaute fuer die Wortvergleichslogik.

    Args:
        text: bereits kleingeschriebener Text.

    Returns:
        Text mit ae/oe/ue/ssh statt Auml/Ouml/Uuml/Eszett.
    """
    table = str.maketrans(
        {"\u00e4": "ae", "\u00f6": "oe", "\u00fc": "ue", "\u00df": "ss"}
    )
    return text.translate(table)


def _clock_from_excerpt(excerpt: str, questions: list[str]) -> tuple[int, int] | None:
    """Liest 'um 10:30 Uhr' / 'um 10 Uhr' aus dem Mail-Auszug.

    Args:
        excerpt: bereinigter Mail-Auszug.
        questions: Sammelliste fuer offene Punkte (wird ergaenzt).

    Returns:
        (Stunde, Minute) oder None.
    """
    match = _TIME_PATTERN.search(excerpt)
    if match is None:
        return None
    if match.group("hour") is not None:
        hour = int(match.group("hour"))
        minute = int(match.group("minute") or 0)
    else:
        hour = int(match.group("hour2"))
        minute = int(match.group("minute2"))
    if hour > 23 or minute > 59:
        return None
    questions.append(
        f"Uhrzeit '{match.group(0).strip()}' aus dem Mailtext uebernommen "
        "- bitte pruefen."
    )
    return hour, minute
