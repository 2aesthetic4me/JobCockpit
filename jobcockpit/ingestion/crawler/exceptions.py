"""Fehler der Crawler-Schicht (T04, tasks/PHASE2.md).

Alle Crawler-Fehler werden explizit als Typ dieser Hierarchie gemeldet und
tragen handlungsfaehigen Kontext (URL, Statuscode, Ursache). Fehler werden
nie verschluckt; der Engine-Report fuehrt sie als lesbaren Grund weiter.
"""
from __future__ import annotations


class CrawlerError(Exception):
    """Basisklasse aller Crawler-Fehler.

    Args:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Optionaler technischer Kontext (URL, Statuscode, ...).
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        super().__init__(message if not details else f"{message} ({details})")
        self.message = message
        self.details = details


class FetchError(CrawlerError):
    """Der Abruf scheiterte technischer (Timeout, DNS, Verbindung, TLS).

    Wird vom Engine-Report als Ueberspringen-Grund der Quelle verwendet,
    ohne die Ursache zu verschlucken.
    """


class HttpFetchError(FetchError):
    """Die Antwort trägt einen unerwarteten HTTP-Status (z. B. 403, 429).

    Attribute:
        status_code: Der zurueckgegebene HTTP-Statuscode.
    """

    def __init__(
        self, message: str, status_code: int, details: str | None = None
    ) -> None:
        """Initialisiert den Fehler mit Statuscode und Kontext.

        Args:
            message: Menschlich lesbare Fehlerbeschreibung.
            status_code: HTTP-Statuscode der Antwort.
            details: Optionaler technischer Kontext (URL, Grundtext).
        """
        super().__init__(message, details)
        self.status_code = status_code
