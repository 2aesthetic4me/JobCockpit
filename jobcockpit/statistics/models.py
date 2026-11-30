"""Wertobjekte der Statistik (T15).

Die Klassen sind reine, unveraenderliche Datenstrukturen ohne Datenbank-
und UI-Bezug. Der Presenter (T16) baut sie aus den Tabellen
``applications``, ``status_history`` und ``seen_jobs``; die Statistik-
funktionen nehmen ausschliesslich diese Objekte entgegen.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

__all__ = ["ApplicationRecord", "Ratio", "WeekPoint"]


@dataclass(frozen=True)
class ApplicationRecord:
    """Eine Bewerbung als flache Statistik-Grundlage.

    Attribute:
        application_id: Primerschluessel der Bewerbung.
        status: Aktueller Statuscode (z. B. 'APPLIED', 'REJECTED').
        fit_class: Fit-Klasse ('Kernmatch', 'sinnvolle Dehnung',
            'Fernkandidat') oder None bei unbekannter Klasse.
        area: Fachlicher Bereich (z. B. Suchprofil- oder Taetigkeitsname)
            oder None; der Wert wird vom Aufrufer gesetzt, nie erfunden.
        source: Name der Fundquelle (Spalte applications.source) oder None.
        applied_at: Zeitpunkt der Bewerbung oder None (Altdaten ohne Datum).
        first_response_at: Erste Rueckmeldung nach der Bewerbung
            (z. B. erste Statusaenderung nach APPLIED oder Mail-Eingang)
            oder None, wenn es noch keine Antwort gab.
        reached_interview: True, wenn die Bewerbung nachweislich ein
            Interview erreicht hat (Status INTERVIEW oder OFFER in der
            Historie); verhindert Anwortluecken bei spaeterer Absage.
    """

    application_id: int
    status: str
    fit_class: str | None = None
    area: str | None = None
    source: str | None = None
    applied_at: datetime | None = None
    first_response_at: datetime | None = None
    reached_interview: bool = False


@dataclass(frozen=True)
class Ratio:
    """Anteil mit zaehler und nenner; Wert None, wenn der Nenner 0 ist.

    Ein Quotient aus null Bewerbungen wird bewusst als None ausgewiesen
    (keine erfundene 0-%-Aussage), damit die UI 'keine Daten' zeigen kann.
    """

    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        """Anteil als Fliesszahl 0..1 oder None bei leerer Grundgesamtheit."""
        if self.denominator == 0:
            return None
        return self.numerator / self.denominator


@dataclass(frozen=True)
class WeekPoint:
    """Ein Punkt der Wochen-Zeitreihe.

    Attribute:
        week_start: Montag der Woche.
        label: Lesbares Etikett nach ISO-Woche, z. B. '2026-KW40'.
        count: Anzahl Bewerbungen in dieser Woche.
    """

    week_start: date
    label: str
    count: int
