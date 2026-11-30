"""Definierte Fehler des Bewerbungsordners (I04)."""
from __future__ import annotations


class ApplicationPackError(Exception):
    """Basisklasse aller Bewerbungsordner-Fehler.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Kontext (Pfad, ID, ...).
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class EvidenceError(ApplicationPackError):
    """Der Evidence Ledger lehnt einen Eintrag ab (Duplikat, Quellenart, leer)."""


class PackWriteError(ApplicationPackError):
    """Der Ordner konnte nicht geschrieben werden; der Temp-Stand wurde verworfen."""


class RendererError(ApplicationPackError):
    """Der Unterprozess-Renderer fehlte, lief zu lange oder scheiterte."""


class CoverLetterSchemaError(ApplicationPackError):
    """Der Anschreiben-Inhalt verletzt Schema, Anzahl- oder Zeilenlimits."""


class ClaimVerificationError(ApplicationPackError):
    """Belegpflicht verletzt: Absatz ohne Beleg oder ohne Master-JSON-Deckung."""


class CvSelectionError(ApplicationPackError):
    """Die CV-Auswahl (Sprache, Indizes) ist ungueltig oder erfindet Inhalte."""


class FormFieldsError(ApplicationPackError):
    """Die lokale Personalkonfiguration fuer felder.json ist ungueltig."""
