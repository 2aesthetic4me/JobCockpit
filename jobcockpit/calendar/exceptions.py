"""Fachliche Ausnahmen des Kalender-Moduls (T14).

Alle Kalender-Fehler werden als ``CalendarError``-Subtyp gemeldet, damit
UI und Presenter ohne ``except Exception`` gezielt handeln koennen. Die
Meldungen enthalten immer handlungsfaehigen Kontext (Termin-ID, Feld).
"""
from __future__ import annotations


class CalendarError(Exception):
    """Basisklasse aller Kalender-Fehler.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Zusatzkontext.
    """

    def __init__(self, message: str, details: str = "") -> None:
        """Initialisiert den Fehler mit Meldung und optionalem Detailtext."""
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class EventNotFoundError(CalendarError):
    """Ein Termin mit dieser ID existiert nicht.

    Args:
        event_id: Die unbekannte Termin-ID.
    """

    def __init__(self, event_id: int) -> None:
        """Erzeugt die Meldung mit der fehlgeschlagenen Termin-ID."""
        super().__init__(f"Termin nicht gefunden: ID {event_id}")
        self.event_id = event_id


class EventValidationError(CalendarError):
    """Termindaten sind unvollstaendig oder widerspruechlich.

    Args:
        message: Beschreibung des invaliden Felds oder Sachverhalts.
        details: Optionaler Zusatzkontext (z. B. betroffene Werte).
    """


class CalendarSyncError(CalendarError):
    """Die Google-Kalender-Synchronisation ist fehlgeschlagen.

    Args:
        message: Beschreibung des Sync-Problems.
        details: Optionaler technischer Zusatzkontext.
    """
