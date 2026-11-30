"""Zeitpunkt-Vergleich ueber gemischte Quellen hinweg.

Crawl-Daten sind zeitbewusst: Abrufzeit und Bewerbungsfrist kommen als UTC
oder mit explizitem Offset (siehe ``parse_deadline`` in der Normalisierung).
Manuelle Eingaben, UI-Aufrufe und Tests uebergeben dagegen oft naive
Lokalzeiten. Python verweigert die Subtraktion und den Vergleich gemischter
Werte mit ``TypeError``.

Dieses Modul normalisiert beide Seiten auf aware UTC. Dabei gilt die in der
Normalisierung bereits dokumentierte Konvention: naive Werte werden als UTC
gelesen.
"""
from __future__ import annotations

from datetime import datetime, timezone


def to_utc(moment: datetime) -> datetime:
    """Liefert ``moment`` als zeitbewusste UTC-Zeit.

    Args:
        moment: naive oder aware ``datetime``. Ein naive Wert wird als UTC
            gelesen (Konvention wie ``parse_deadline``).

    Returns:
        Aware ``datetime`` mit ``timezone.utc``.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def hours_between(earlier: datetime, later: datetime) -> float:
    """Liefert die vergangenen Stunden von ``earlier`` bis ``later``.

    Naive und aware Werte duerfen gemischt werden; beide werden vor der
    Differenz auf UTC normalisiert.

    Args:
        earlier: Ausgangspunkt, z. B. die Abrufzeit einer Anzeige.
        later: Endpunkt, z. B. der aktuelle Zeitpunkt.

    Returns:
        Positiver Abstand in Stunden (negativ, wenn ``earlier`` spaeter
        liegt als ``later``).
    """
    return (to_utc(later) - to_utc(earlier)).total_seconds() / 3600.0
