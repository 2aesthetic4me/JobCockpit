"""Fehler der Aufnahme-Schicht (I03).

Alle Aufnahme-Fehler werden explizit als Typ dieser Hierarchie gemeldet und
tragen handlungsfaehigen Kontext (Datei, Feld, Ursache). Fehler werden nie
verschluckt.
"""
from __future__ import annotations


class IngestionError(Exception):
    """Basisklasse aller Aufnahme-Fehler.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Kontext (Dateipfad, Feldname, ...).
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class SourceValidationError(IngestionError):
    """Eingabe ist fachlich ungueltig (Pflichtfeld fehlt, naive Zeit, URL-Fehler)."""


class RawFileError(IngestionError):
    """Die lokale Datei existiert nicht, hat die falsche Art, ist leer oder defekt."""


class ExtractionError(IngestionError):
    """Der Dateiinhalt ist nicht strukturierbar (z. B. JSON-Wurzel kein Objekt)."""


class ExcelImportError(IngestionError):
    """Die Excel-Datei fehlt, ist defekt oder enthaelt keine lesbaren Blaetter."""
