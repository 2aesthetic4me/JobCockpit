"""Fachliche Modelle des Kalenders (T14).

Termine werden ausschliesslich in Berliner Lokalzeit (Europe/Berlin)
gespeichert; die Umrechnung nach UTC uebernimmt
``jobcockpit.calendar.berlin_time``. Ein Termin ist entweder ein
manuell angelegter Termin oder ein aus einer Mail-Rueckmeldung
abgeleiteter Vorschlag. Unsichere Vorschlaege bleiben immer im Status
``vorgeschlagen`` und werden erst nach ausdruecklicher Bestaetigung des
Benutzers ``bestaetigt``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from jobcockpit.calendar.exceptions import EventValidationError

#: Einzig unterstuetzte Kalenderzeitzone (IANA-Name).
EVENT_TIMEZONE = "Europe/Berlin"


class EventOrigin(str, Enum):
    """Herkunft eines Termins."""

    MANUELL = "manuell"
    MAIL = "mail"


class EventStatus(str, Enum):
    """Bearbeitungsstand eines Termins."""

    VORGESCHLAGEN = "vorgeschlagen"
    BESTAETIGT = "bestaetigt"


@dataclass(frozen=True)
class CalendarEvent:
    """Ein Kalendertermin in Berliner Lokalzeit.

    Args:
        id: Primerschluessel der Tabelle events (0 vor dem Speichern).
        title: Terminname; nicht leer.
        start_local: Beginn als naive Berliner Wandzeit.
        end_local: Ende als naive Berliner Wandzeit; streng nach Beginn.
        timezone_name: IANA-Zonenname, immer 'Europe/Berlin'.
        location: Ort des Termins (leer wenn unbekannt).
        link: URL zum Termin (Meet-Link, Kalenderseite; leer wenn keine).
        note: Notiz (leer wenn keine).
        application_id: zugeordnete Bewerbung oder None.
        origin: Herkunft manuell oder mail.
        status: vorgeschlagen oder bestaetigt.
        reminder_minutes: Erinnerung X Minuten vor Beginn oder None.
        source_feedback_id: Mail-Rueckmeldung, aus der der Termin stammt
            (Idempotenz der Uebernahme), sonst None.
        created_at: Anlagezeitpunkt (ISO-Text aus der Datenbank).
        updated_at: Aenderungszeitpunkt (ISO-Text aus der Datenbank).
    """

    id: int
    title: str
    start_local: datetime
    end_local: datetime
    timezone_name: str = EVENT_TIMEZONE
    location: str = ""
    link: str = ""
    note: str = ""
    application_id: int | None = None
    origin: EventOrigin = EventOrigin.MANUELL
    status: EventStatus = EventStatus.VORGESCHLAGEN
    reminder_minutes: int | None = None
    source_feedback_id: int | None = None
    created_at: str = ""
    updated_at: str = ""

    def validate(self) -> None:
        """Prueft die fachlichen Invarianten des Termins.

        Raises:
            EventValidationError: Wenn Titel, Zeitfenster, Zeitzone oder
                Erinnerung ungueltig sind.
        """
        if not self.title.strip():
            raise EventValidationError("Termintitel darf nicht leer sein")
        # Die Naivitaetspruefung muss vor dem Vergleich stehen, sonst wirft
        # ein Vergleich von naive gegen aware datetime nur einen TypeError.
        for label, moment in (
            ("Beginn", self.start_local),
            ("Ende", self.end_local),
        ):
            if moment.tzinfo is not None:
                raise EventValidationError(
                    f"Termin{label} ist als naive Berliner Lokalzeit zu "
                    "speichern",
                    details=moment.isoformat(),
                )
        if self.end_local <= self.start_local:
            raise EventValidationError(
                "Terminende muss nach dem Terminbeginn liegen",
                details=f"start={self.start_local.isoformat()} "
                f"end={self.end_local.isoformat()}",
            )
        if self.timezone_name != EVENT_TIMEZONE:
            raise EventValidationError(
                f"Nur die Zeitzone {EVENT_TIMEZONE} wird unterstuetzt",
                details=self.timezone_name,
            )
        if self.reminder_minutes is not None and self.reminder_minutes < 0:
            raise EventValidationError(
                "Erinnerung darf nicht negativ sein",
                details=str(self.reminder_minutes),
            )
