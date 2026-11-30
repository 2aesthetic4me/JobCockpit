"""Canvas-Darstellung der Statistik-Diagramme (T15).

Gezeichnet wird auf einem beliebigen Objekt, das die tkinter-Canvas-
Methoden bereitstellt (``DrawCanvas``-Protocol); ein echter
tkinter.Canvas erfuellt dieses Protocol ohne Anpassung. Die Funktionen
sind dadurch ohne GUI testbar: Tests verwenden einen aufzeichnenden
Fake-Canvas.
"""
from __future__ import annotations

from typing import Protocol, Sequence

from jobcockpit.statistics.charts import (
    BarShape,
    bar_chart_geometry,
    line_chart_geometry,
)
from jobcockpit.statistics.sankey import SankeyLayout, sample_bezier

__all__ = ["DrawCanvas", "draw_bar_chart", "draw_line_chart", "draw_sankey"]

#: Standardfarben (bewusst konstant, damit Tests deterministisch pruefen).
_BAR_FILL = "#4f81ad"
_LINE_COLOR = "#4f81ad"
_TEXT_COLOR = "#202020"
_PALETTE: tuple[str, ...] = (
    "#4f81ad",
    "#9bbb59",
    "#c0504d",
    "#8064a2",
    "#4bacc6",
    "#f79646",
    "#d99694",
    "#ccb31f",
)

#: Stuetzpunkte pro Bandrand; tkinter glaettet mit smooth=True.
_CURVE_SAMPLES = 12


class DrawCanvas(Protocol):
    """Minimaler Ausschnitt des tkinter-Canvas, den die Renderer brauchen."""

    def create_rectangle(
        self, x0: float, y0: float, x1: float, y1: float, **kwargs: object
    ) -> object:
        """Zeichnet ein Rechteck."""
        ...

    def create_line(self, *coords: float, **kwargs: object) -> object:
        """Zeichnet eine Polyline aus Koordinatenpaaren."""
        ...

    def create_polygon(self, *coords: float, **kwargs: object) -> object:
        """Zeichnet ein (optional geglaettetes) Polygon."""
        ...

    def create_text(self, x: float, y: float, **kwargs: object) -> object:
        """Zeichnet Text an einer Position."""
        ...


def draw_bar_chart(
    canvas: DrawCanvas,
    values: Sequence[tuple[str, int]],
    *,
    width: float,
    height: float,
    text_color: str = _TEXT_COLOR,
) -> list[BarShape]:
    """Zeichnet ein Balkendiagramm und liefert die verwendete Geometrie.

    Args:
        canvas: Ziel-Canvas (tkinter oder Fake in Tests).
        values: Paare aus Etikett und Wert (Wert >= 0).
        width: Diagrammbreite in Pixeln.
        height: Diagrammhohe in Pixeln.
        text_color: Farbe fuer Etiketten und Grundlinie; im Dunkelmodus eine
            helle Farbe, damit der Text auf dunklem Canvas sichtbar bleibt.

    Returns:
        Die gezeichneten Balken (leere Liste bei leerer Serie).

    Raises:
        ValueError: ungueltige Masse oder negative Werte (uebereicht
            ``bar_chart_geometry``).
    """
    shapes = bar_chart_geometry(values, width=width, height=height)
    for shape in shapes:
        canvas.create_rectangle(
            shape.x0, shape.y0, shape.x1, shape.y1,
            fill=_BAR_FILL, outline="",
        )
        canvas.create_text(
            (shape.x0 + shape.x1) / 2,
            height - 8,
            text=shape.label,
            fill=text_color,
        )
    if shapes:
        baseline = shapes[0].y0
        canvas.create_line(
            shapes[0].x0 - 4, baseline, shapes[-1].x1 + 4, baseline,
            fill=text_color,
        )
    return shapes


def draw_line_chart(
    canvas: DrawCanvas,
    values: Sequence[tuple[str, int]],
    *,
    width: float,
    height: float,
    text_color: str = _TEXT_COLOR,
) -> None:
    """Zeichnet eine Linie mit Punktmarkierungen und Etiketten.

    Args:
        canvas: Ziel-Canvas (tkinter oder Fake in Tests).
        values: Paare aus Etikett und Wert (Wert >= 0).
        width: Diagrammbreite in Pixeln.
        height: Diagrammhohe in Pixeln.
        text_color: Farbe fuer Etiketten; im Dunkelmodus eine helle Farbe,
            damit der Text auf dunklem Canvas sichtbar bleibt.

    Raises:
        ValueError: ungueltige Masse oder negative Werte (uebereicht
            ``line_chart_geometry``).
    """
    points = line_chart_geometry(values, width=width, height=height)
    if not points:
        return
    coords: list[float] = []
    for point in points:
        coords.extend((point.x, point.y))
    # Ein einzelner Punkt hat keine verbindungsfähige Linie: ein Tk-Canvas
    # lehnt create_line mit nur zwei Koordinaten ab, also nur Marker malen.
    if len(points) >= 2:
        canvas.create_line(*coords, fill=_LINE_COLOR, width=2)
    for point in points:
        canvas.create_line(
            point.x - 3, point.y, point.x + 3, point.y, fill=_LINE_COLOR
        )
        canvas.create_text(
            point.x, height - 8, text=point.label, fill=text_color
        )


def draw_sankey(
    canvas: DrawCanvas,
    layout: SankeyLayout,
    *,
    text_color: str = _TEXT_COLOR,
) -> None:
    """Zeichnet ein Sankey-Layout: Baender, Knotenrechtecke, Beschriftungen.

    Die Bandraender werden als Bezier-Kurven gesampelt und als
    geglaettetes Polygon (tkinter ``smooth=True``) gezeichnet.

    Args:
        canvas: Ziel-Canvas (tkinter oder Fake in Tests).
        layout: Fertiges Layout aus ``layout_sankey``.
        text_color: Farbe fuer Knotenetiketten; im Dunkelmodus eine helle
            Farbe, damit der Text auf dunklem Canvas sichtbar bleibt.
    """
    colors = {
        placed.node.node_id: _PALETTE[i % len(_PALETTE)]
        for i, placed in enumerate(layout.nodes)
    }
    for ribbon in layout.ribbons:
        mid_x = (ribbon.x_source + ribbon.x_target) / 2
        top = sample_bezier(
            ribbon.x_source, ribbon.y_source0,
            mid_x, ribbon.y_source0,
            mid_x, ribbon.y_target0,
            ribbon.x_target, ribbon.y_target0,
            _CURVE_SAMPLES,
        )
        # bottom laeuft wie im SVG-Renderer (``_ribbon_path``) bereits vom
        # Ziel zurueck zur Quelle; das Polygon darf nicht zusatzlich
        # umgedreht werden, sonst ueberqueren sich die Raender als "X".
        bottom = sample_bezier(
            ribbon.x_target, ribbon.y_target1,
            mid_x, ribbon.y_target1,
            mid_x, ribbon.y_source1,
            ribbon.x_source, ribbon.y_source1,
            _CURVE_SAMPLES,
        )
        coords: list[float] = []
        for x, y in top + bottom:
            coords.extend((x, y))
        canvas.create_polygon(
            *coords,
            fill=colors.get(ribbon.source_id, _PALETTE[0]),
            outline="",
            smooth=True,
        )
    for placed in layout.nodes:
        canvas.create_rectangle(
            placed.x0, placed.y0, placed.x1, placed.y1,
            fill=colors.get(placed.node.node_id, _PALETTE[0]),
            outline="",
        )
        canvas.create_text(
            placed.x1 + 4,
            (placed.y0 + placed.y1) / 2,
            text=placed.node.label,
            fill=text_color,
            anchor="w",
        )
