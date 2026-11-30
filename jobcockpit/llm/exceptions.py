"""Definierte Fehler der LLM-Grenze (I04).

Alle Provider-Probleme werden als Typ dieser Hierarchie gemeldet, damit der
Kern definiert degradieren kann. Fehler werden nie verschluckt.
"""
from __future__ import annotations


class LLMError(Exception):
    """Basisklasse aller LLM-Grenzen-Fehler.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Kontext.
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class ProviderUnavailableError(LLMError):
    """Der Provider ist nicht konfiguriert, nicht erreichbar oder abgestuerzt."""


class LLMTimeoutError(LLMError):
    """Die Provider-Antwort ist ueber das vereinbarte Zeitlimit hinausgelaufen."""


class InvalidRequestError(LLMError):
    """Die Anfrage an den Provider verletzt das Request-Schema."""


class InvalidOutputError(LLMError):
    """Die Provider-Ausgabe verletzt das Response-Schema oder erfindet Belege."""


class PrivacyGateError(LLMError):
    """Das Datenschutz-Gate blockiert den Aufruf (Phase 3, Abschnitt 2).

    Ausloeser: deaktivierte Funktion, fehlende Allow-Liste oder ein Feld,
    das grundsaetzlich nie an ein LLM gehen darf (Name, Adresse, Telefon,
    E-Mail, Geburtsdatum, Foto/Unterschrift).
    """


class LlmSettingsError(LLMError):
    """Die LLM-Angaben in ``settings.json`` sind ungueltig (T50).

    Ausloeser: fehlende oder leer Basis-URL, fehlendes Modell, kein
    http/https-Schema, nicht-positiver Timeout, ungueltiges Monatsbudget,
    unbekannte Kostenklasse oder ein nicht-numerisches Budget. Die Meldung
    nennt das konkrete Feld, damit die Profilbearbeitung den Fehler beheben
    kann; ein Schluesselwert wird niemals Teil der Meldung.
    """
