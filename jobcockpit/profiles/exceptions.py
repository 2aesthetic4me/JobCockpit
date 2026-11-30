"""Definierte Fehler der Profil- und Passwortverwaltung (T09).

Alle Meldungen sind handlungsfaehiger deutscher Klartext ohne das
Passwort zu enthalten, damit die UI sie direkt zeigen darf.
"""
from __future__ import annotations


class ProfileError(Exception):
    """Basisfehler der Profilverwaltung mit direkt zeigbarer Meldung."""

    def __init__(self, message: str, details: str | None = None) -> None:
        """Initialisiert den Fehler.

        Args:
            message: Verstaendliche Meldung fuer den Nutzer.
            details: Optionaler technischer Zusatz (niemals ein Passwort).
        """
        super().__init__(message)
        self.message = message
        self.details = details

    @property
    def full_message(self) -> str:
        """Meldung und Detailtext als ein Text fuer Dialogmeldungen (T43).

        Der Detailtext nennt zum Beispiel die fehlenden Datenbankspalten.
        Ohne ihn muss der Nutzer raten, warum eine Anmeldung fehlschlaegt.

        Returns:
            Nur die Meldung, wenn kein Detailtext gesetzt ist; sonst Meldung
            und Detailtext, getrennt durch eine Leerzeile.
        """
        if not self.details:
            return self.message
        return f"{self.message}\n\n{self.details}"


class ProfileValidationError(ProfileError):
    """Profilname, Passwort oder Hash-Parameter sind ungueltig."""


class ProfileExistsError(ProfileError):
    """Ein Profil mit diesem Namen existiert bereits."""


class ProfileNotFoundError(ProfileError):
    """Das angeforderte Profil existiert nicht."""


class IncorrectPasswordError(ProfileError):
    """Ein Passwort hat nicht zum gespeicherten Hash gepasst."""
