"""Definierte Fehler der Rueckmeldungs-Pipeline (Phase 3, Abschnitt 5).

Alle Probleme beim Gmail-Abruf, bei der Klassifikation, beim Speichern oder
bei der Vorschlagsbearbeitung werden als Typ dieser Hierarchie gemeldet, damit
Presenter und UI mit handlungsfaehigem Text reagieren koennen. Fehler werden
nie verschluckt und nie als Erfolg gemeldet.
"""
from __future__ import annotations


class FeedbackError(Exception):
    """Basisklasse aller Fehler der Rueckmeldungs-Pipeline.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Kontext ohne Zugangsdaten.
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class MailAccessError(FeedbackError):
    """Der Postfachzugriff ist nicht eingerichtet, offline oder abgelehnt.

    Ausloeser: fehlende OAuth-Client-Datei, abgelaufener Token, fehlende
    Freigabe des Nutzers oder ein API-Fehler. Es wird nie eine Mail gesendet.
    """


class MailClassificationError(FeedbackError):
    """Die Klassifikation einer Mail ist nicht moeglich oder ungueltig."""


class SuggestionError(FeedbackError):
    """Ein Vorschlag konnte nicht gelesen, bestaetigt oder verworfen werden."""
