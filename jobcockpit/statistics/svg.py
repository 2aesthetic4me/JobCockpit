"""SVG-Export fuer das Sankey-Layout (T15).

Der Renderer erzeugt wohlgeformtes XML (Standardbibliothek, keine
Netzwerkreferenzen): Knoten als Rechtecke, Baender als geschlossene
Bezier-Pfade, Beschriftungen als Text mit XML-escapetem Inhalt.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from jobcockpit.statistics.sankey import (
    SankeyLayout,
    SankeyRibbon,
    sample_bezier,
)

__all__ = ["render_sankey_svg"]

#: Farbpalette; Knoten und Baender werden deterministisch nach Index gefaerbt.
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

#: Deckkraft der Baender, damit Ueberlagerungen lesbar bleiben.
_RIBBON_OPACITY = 0.35

#: Anzahl Stuetzpunkte pro Bezier-Randkurve (gerade Linien bei 2).
_CURVE_SAMPLES = 16


def render_sankey_svg(layout: SankeyLayout, *, title: str = "Bewerbungs-Sankey") -> str:
    """Rendert ein Sankey-Layout als eigenstaendiges SVG-Dokument.

    Args:
        layout: Fertiges Layout aus ``layout_sankey``.
        title: Dokumenttitel (wird XML-escapet).

    Returns:
        SVG-Text mit XML-Deklaration; wohlgeformtes XML ohne externe
        Ressourcen.
    """
    color_index = {
        placed.node.node_id: _PALETTE[i % len(_PALETTE)]
        for i, placed in enumerate(layout.nodes)
    }
    max_stage = max((placed.node.stage for placed in layout.nodes), default=0)
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{layout.width:.0f}" height="{layout.height:.0f}" '
            f'viewBox="0 0 {layout.width:.0f} {layout.height:.0f}">'
        ),
        f"<title>{escape(title)}</title>",
    ]
    for ribbon in layout.ribbons:
        fill = color_index.get(ribbon.source_id, _PALETTE[0])
        parts.append(
            f'<path d="{_ribbon_path(ribbon)}" fill="{fill}" '
            f'fill-opacity="{_RIBBON_OPACITY}" stroke="none"/>'
        )
    for placed in layout.nodes:
        fill = color_index.get(placed.node.node_id, _PALETTE[0])
        parts.append(
            f'<rect x="{placed.x0:.2f}" y="{placed.y0:.2f}" '
            f'width="{placed.x1 - placed.x0:.2f}" '
            f'height="{placed.y1 - placed.y0:.2f}" fill="{fill}"/>'
        )
    for placed in layout.nodes:
        label = escape(f"{placed.node.label} ({_format_value(placed.total)})")
        middle_y = (placed.y0 + placed.y1) / 2
        if placed.node.stage == max_stage:
            x, anchor = placed.x0 - 4, "end"
        else:
            x, anchor = placed.x1 + 4, "start"
        parts.append(
            f'<text x="{x:.2f}" y="{middle_y:.2f}" text-anchor="{anchor}" '
            f'font-size="11" fill="#202020">{label}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _ribbon_path(ribbon: SankeyRibbon) -> str:
    """Baut den Pfad eines Bandes aus zwei gesampelten Bezier-Kurven.

    Args:
        ribbon: Band mit Randhoehen an Quelle und Ziel.

    Returns:
        SVG-Pfad-Deskriptor (geschlossenes Polygon aus zwei Kurven).
    """
    mid_x = (ribbon.x_source + ribbon.x_target) / 2
    top = sample_bezier(
        ribbon.x_source,
        ribbon.y_source0,
        mid_x,
        ribbon.y_source0,
        mid_x,
        ribbon.y_target0,
        ribbon.x_target,
        ribbon.y_target0,
        _CURVE_SAMPLES,
    )
    bottom = sample_bezier(
        ribbon.x_target,
        ribbon.y_target1,
        mid_x,
        ribbon.y_target1,
        mid_x,
        ribbon.y_source1,
        ribbon.x_source,
        ribbon.y_source1,
        _CURVE_SAMPLES,
    )
    start_x, start_y = top[0]
    segments = [f"M {start_x:.2f} {start_y:.2f}"]
    segments.extend(
        f"L {px:.2f} {py:.2f}" for px, py in top[1:] + bottom
    )
    segments.append("Z")
    return " ".join(segments)


def _format_value(value: float) -> str:
    """Formt eine Flusszahl ohne ueberfluessige Nachkommastellen."""
    if value.is_integer():
        return str(int(value))
    return f"{value:.1f}"
