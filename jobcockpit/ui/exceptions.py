"""Definierte Fehler der UI-Praesentatorebene (I05).

Alle Meldungen sind bewusst handlungsfaehiger deutscher Klartext, damit
die Widgets sie ohne Traceback in einem Dialog zeigen koennen.
"""
from __future__ import annotations


class UiError(Exception):
    """Basisfehler der UI-Logik mit direkt zeigbarer Meldung."""

    def __init__(self, message: str, details: str | None = None) -> None:
        """Initialisiert den Fehler.

        Args:
            message: Verstaendliche Meldung fuer den Nutzer.
            details: Optionaler technischer Zusatz (niemals Traceback).
        """
        super().__init__(message)
        self.message = message
        self.details = details


class UiSetupError(UiError):
    """Die Umgebung ist nicht startbereit (Datenbank fehlt/fremd)."""


class UiValidationError(UiError):
    """Benutzereingabe oder Dateiauswahl ist fachlich ungueltig."""
