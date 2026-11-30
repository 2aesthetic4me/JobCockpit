"""Canvas-Geometrie fuer Balken- und Liniendiagramme (T15).

Die Funktionen berechnen reine Koordinaten fuer die Diagramme der
Statistikseite; gezeichnet wird spaeter auf einem tkinter-Canvas
(siehe ``jobcockpit.statistics.canvas``). Negative Werte sind verboten,
eine leere Serie liefert eine leere Formenliste.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

__all__ = [
    "TOP_MARGIN",
    "BOTTOM_MARGIN",
    "SIDE_MARGIN",
    "BarShape",
    "LinePoint",
    "bar_chart_geometry",
    "line_chart_geometry",
]

#: Randzonen der Diagramme in Pixeln.
TOP_MARGIN = 6.0
BOTTOM_MARGIN = 18.0
SIDE_MARGIN = 6.0

#: Anteil der Fachbreite, die eine Balkensaeule fuellt (Rest Abstand).
_BAR_FILL_RATIO = 0.75


@dataclass(frozen=True)
class BarShape:
    """Ein Balken inklusive Etikett.

    Attribute:
        label: Etikett unter dem Balken.
        value: Wert (>= 0).
        x0, y0, x1, y1: Eckpunkte des Rechtecks (y1 <= y0, y0 = Grundlinie).
    """

    label: str
    value: int
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class LinePoint:
    """Ein Punkt der Linie inklusive Etikett.

    Attribute:
        label: Etikett am Punkt.
        value: Wert (>= 0).
        x, y: Punktposition in Pixeln.
    """

    label: str
    value: int
    x: float
    y: float


def bar_chart_geometry(
    values: Sequence[tuple[str, int]],
    *,
    width: float,
    height: float,
) -> list[BarShape]:
    """Berechnet Balkenkoordinaten fuer eine Werteserie.

    Der groesste Wert erreicht den oberen Rand der Zeichenflaeche; sind
    alle Werte 0, liegen alle Balkene auf der Grundlinie (Hoehe 0).

    Args:
        values: Paare aus Etikett und Wert (Wert >= 0).
        width: Diagrammbreite in Pixeln (> 0).
        height: Diagrammhohe in Pixeln (> 0).

    Returns:
        Ein Balken pro Wert, leer bei leerer Serie.

    Raises:
        ValueError: Breite/Hoehe nicht positiv oder ein Wert negativ.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Diagrammasse muss positiv sein: {width}x{height}")
    for label, value in values:
        if value < 0:
            raise ValueError(f"Balken {label!r} hat negativen Wert {value}")
    if not values:
        return []
    baseline = height - BOTTOM_MARGIN
    plot_height = baseline - TOP_MARGIN
    plot_width = width - 2 * SIDE_MARGIN
    slot = plot_width / len(values)
    bar_width = slot * _BAR_FILL_RATIO
    max_value = max(value for _, value in values)
    shapes: list[BarShape] = []
    for index, (label, value) in enumerate(values):
        bar_height = 0.0 if max_value == 0 else plot_height * value / max_value
        x0 = SIDE_MARGIN + index * slot + (slot - bar_width) / 2
        shapes.append(
            BarShape(
                label=label,
                value=value,
                x0=x0,
                y0=baseline,
                x1=x0 + bar_width,
                y1=baseline - bar_height,
            )
        )
    return shapes


def line_chart_geometry(
    values: Sequence[tuple[str, int]],
    *,
    width: float,
    height: float,
) -> list[LinePoint]:
    """Berechnet Punktkoordinaten einer Linie (x gleichmaessig verteilt).

    Bei einem einzelnen Punkt liegt dieser mittig; bei allen Werten 0
    verlaeuft die Linie auf der Grundlinie.

    Args:
        values: Paare aus Etikett und Wert (Wert >= 0).
        width: Diagrammbreite in Pixeln (> 0).
        height: Diagrammhohe in Pixeln (> 0).

    Returns:
        Ein Punkt pro Wert, leer bei leerer Serie.

    Raises:
        ValueError: Breite/Hoehe nicht positiv oder ein Wert negativ.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Diagrammasse muss positiv sein: {width}x{height}")
    for label, value in values:
        if value < 0:
            raise ValueError(f"Linienpunkt {label!r} hat negativen Wert {value}")
    if not values:
        return []
    baseline = height - BOTTOM_MARGIN
    plot_height = baseline - TOP_MARGIN
    left = SIDE_MARGIN
    right = width - SIDE_MARGIN
    max_value = max(value for _, value in values)
    points: list[LinePoint] = []
    for index, (label, value) in enumerate(values):
        if len(values) == 1:
            x = width / 2
        else:
            x = left + (right - left) * index / (len(values) - 1)
        rise = 0.0 if max_value == 0 else plot_height * value / max_value
        points.append(LinePoint(label=label, value=value, x=x, y=baseline - rise))
    return points
