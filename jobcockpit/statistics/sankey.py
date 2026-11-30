"""Sankey-Layout als reine Funktion (T15).

Der Bewerbungs-Funnel (Beworben -> keine Antwort | Eingangsbestaetigung |
Absage | Einladung -> Interview -> Angebot | Absage) wird ohne fremde
Bibliotheken layoutet: Knoten stehen in Stufen-Spalten, ihre Hoehe ist
proportional zum Fluss, Baender werden als Bezier-Pfade modelliert.

``layout_sankey`` ist vollstaendig deterministisch und ohne UI testbar;
``build_funnel`` leitet die Fluesse aus dem Statusverlauf ab.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from jobcockpit.domain.models import JobStatus

__all__ = [
    "SankeyLayoutError",
    "SankeyNode",
    "SankeyFlow",
    "PlacedNode",
    "SankeyRibbon",
    "SankeyLayout",
    "ApplicationJourney",
    "layout_sankey",
    "build_funnel",
    "sample_bezier",
]


class SankeyLayoutError(ValueError):
    """Ungueltige Eingabe fuer das Sankey-Layout (Wertfehler)."""


@dataclass(frozen=True)
class SankeyNode:
    """Ein Sankey-Knoten.

    Attribute:
        node_id: Stabile, eindeutige Kennung.
        label: Menschenlesbarer Text fuer Beschriftung.
        stage: Spaltenindex (0 = links); Fluesse zeigen nur nach rechts.
    """

    node_id: str
    label: str
    stage: int


@dataclass(frozen=True)
class SankeyFlow:
    """Ein Fluss von einem Knoten zu einem spaeteren Knoten.

    Attribute:
        source_id: Kennung des Quellknotens.
        target_id: Kennung des Zielknotens (hoehere Stufe).
        value: Flussstaerke (ganzzahlig, mindestens 1).
    """

    source_id: str
    target_id: str
    value: int


@dataclass(frozen=True)
class PlacedNode:
    """Ein geplanter Knoten mit Position und Groesse in Pixeln.

    Attribute:
        node: Der zugehoerige Sankey-Knoten.
        total: Flussgesamtmenge des Knotens (max von ein-/ausgehend).
        x0, x1: linker/rechter Rand des Knotenrechtecks.
        y0, y1: oberer/unterer Rand (y1 >= y0).
    """

    node: SankeyNode
    total: float
    x0: float
    x1: float
    y0: float
    y1: float


@dataclass(frozen=True)
class SankeyRibbon:
    """Ein Band zwischen zwei Knoten als Bezier-Pfad-Geometrie.

    Die beiden Randkurven verlaufen von (x_source, y_source*) nach
    (x_target, y_target*) mit horizontalen Kontrollpunkten in der
    Mitte; der Renderer (SVG/Canvas) baut daraus den Pfad.

    Attribute:
        source_id, target_id: beteiligte Knoten.
        value: Flussstaerke.
        x_source: rechte Kante des Quellknotens.
        x_target: linke Kante des Zielknotens.
        y_source0, y_source1: Bandrandhoehen an der Quelle (y1 >= y0).
        y_target0, y_target1: Bandrandhoehen am Ziel (y1 >= y0).
    """

    source_id: str
    target_id: str
    value: int
    x_source: float
    x_target: float
    y_source0: float
    y_source1: float
    y_target0: float
    y_target1: float


@dataclass(frozen=True)
class SankeyLayout:
    """Fertiges Layout aller Knoten und Baender.

    Attribute:
        width, height: Bildmasse in Pixeln.
        nodes: platzierte Knoten, sortiert nach Stufe und Eingabereihenfolge.
        ribbons: Baender in der Reihenfolge der Eingangsfluesse.
    """

    width: float
    height: float
    nodes: list[PlacedNode]
    ribbons: list[SankeyRibbon]


def layout_sankey(
    nodes: Sequence[SankeyNode],
    flows: Sequence[SankeyFlow],
    *,
    width: float = 900.0,
    height: float = 520.0,
    node_width: float = 16.0,
    node_padding: float = 14.0,
) -> SankeyLayout:
    """Berechnet das Sankey-Layout deterministisch aus Knoten und Fluessen.

    Algorithmus:
    1. Validierung (eindeutige IDs, bekannte Flussknoten, Stufenanstieg,
       positive Werte, jeder Knoten mit Fluss).
    2. Knotenwert = max(summe eingehender, summe ausgehender Fluesse).
    3. Einheitlicher Massstab ueber alle Stufen (kleinster Platzbedarf),
       damit Flussdicken spaltenuebergreifend vergleichbar bleiben.
    4. X-Position: gleichmaessig verteilte Stufenspalten; Y-Position:
       Stapelung der Knoten innerhalb der Stufe, Spalte zentriert.
    5. Baender: Ausgehend sortiert nach Zielposition, eingehend sortiert
       nach Quellposition; Bander fuellen den Knoten randdeckend.

    Args:
        nodes: Knoten mit Stufenzuordnung.
        flows: Fluesse zwischen Knoten.
        width: Gesamtbreite in Pixeln (> 0).
        height: Gesamthoehe in Pixeln (> 0).
        node_width: Breite eines Knotenrechtecks (> 0).
        node_padding: Mindestabstand zwischen Knoten und Rand (>= 0).

    Returns:
        Das fertige ``SankeyLayout``.

    Raises:
        SankeyLayoutError: Leere Knotenliste, doppelte IDs, unbekannte
            Flussknoten, Flusswert < 1, Rueckwaerts-/Seitwaertsfluss,
            Knoten ohne Fluss oder zu geringe Flaehe fur die Stapelung.
    """
    if width <= 0 or height <= 0:
        raise SankeyLayoutError(f"Bildmasse muss positiv sein: {width}x{height}")
    if node_width <= 0:
        raise SankeyLayoutError(f"node_width muss positiv sein: {node_width}")
    if node_padding < 0:
        raise SankeyLayoutError(f"node_padding darf nicht negativ sein: {node_padding}")
    if not nodes:
        raise SankeyLayoutError("Sankey-Layout benoetigt mindestens einen Knoten")

    by_id: dict[str, SankeyNode] = {}
    for node in nodes:
        if node.node_id in by_id:
            raise SankeyLayoutError(f"Doppelte Knoten-Kennung {node.node_id!r}")
        if node.stage < 0:
            raise SankeyLayoutError(
                f"Knoten {node.node_id!r} hat negative Stufe {node.stage}"
            )
        by_id[node.node_id] = node

    incoming: dict[str, int] = {node_id: 0 for node_id in by_id}
    outgoing: dict[str, int] = {node_id: 0 for node_id in by_id}
    for flow in flows:
        source = by_id.get(flow.source_id)
        target = by_id.get(flow.target_id)
        if source is None or target is None:
            unknown = (
                flow.source_id if source is None else flow.target_id
            )
            raise SankeyLayoutError(f"Fluss verweist auf unbekannten Knoten {unknown!r}")
        if flow.value < 1:
            raise SankeyLayoutError(
                f"Fluss {flow.source_id}->{flow.target_id} muss mindestens 1 sein"
            )
        if target.stage <= source.stage:
            raise SankeyLayoutError(
                f"Fluss {flow.source_id}->{flow.target_id} verletzt die Stufenordnung"
            )
        outgoing[flow.source_id] += flow.value
        incoming[flow.target_id] += flow.value

    totals: dict[str, float] = {}
    for node_id in by_id:
        total = max(incoming[node_id], outgoing[node_id])
        if total == 0:
            raise SankeyLayoutError(f"Knoten {node_id!r} haengt ohne Fluss")
        totals[node_id] = float(total)

    stages = sorted({node.stage for node in nodes})
    per_stage: dict[int, list[SankeyNode]] = {stage: [] for stage in stages}
    for node in nodes:
        per_stage[node.stage].append(node)

    usable_height = height - 2 * node_padding
    scale: float | None = None
    for stage in stages:
        stage_total = sum(totals[node.node_id] for node in per_stage[stage])
        free = usable_height - node_padding * (len(per_stage[stage]) - 1)
        if free <= 0:
            raise SankeyLayoutError(
                f"Hoehe {height} reicht nicht fuer {len(per_stage[stage])} "
                f"Knoten der Stufe {stage}"
            )
        candidate = free / stage_total
        scale = candidate if scale is None else min(scale, candidate)
    assert scale is not None

    if len(stages) == 1:
        x_positions = {stages[0]: node_padding}
    else:
        span = width - 2 * node_padding - node_width
        if span <= 0:
            raise SankeyLayoutError(
                f"Breite {width} reicht nicht fuer {len(stages)} Stufen"
            )
        step = span / (len(stages) - 1)
        x_positions = {stage: node_padding + i * step for i, stage in enumerate(stages)}

    placed: dict[str, PlacedNode] = {}
    ordered_nodes: list[PlacedNode] = []
    for stage in stages:
        column_nodes = per_stage[stage]
        column_height = (
            sum(totals[node.node_id] for node in column_nodes) * scale
            + node_padding * (len(column_nodes) - 1)
        )
        y = (height - column_height) / 2
        x0 = x_positions[stage]
        for node in column_nodes:
            node_height = totals[node.node_id] * scale
            placed_node = PlacedNode(
                node=node,
                total=totals[node.node_id],
                x0=x0,
                x1=x0 + node_width,
                y0=y,
                y1=y + node_height,
            )
            placed[node.node_id] = placed_node
            ordered_nodes.append(placed_node)
            y += node_height + node_padding

    source_bands: dict[int, tuple[float, float]] = {}
    target_bands: dict[int, tuple[float, float]] = {}
    for node_id, placed_node in placed.items():
        out_indices = [i for i, flow in enumerate(flows) if flow.source_id == node_id]
        out_indices.sort(
            key=lambda i: (
                by_id[flows[i].target_id].stage,
                placed[flows[i].target_id].y0,
                flows[i].target_id,
            )
        )
        offset = placed_node.y0
        for i in out_indices:
            band_height = flows[i].value * scale
            source_bands[i] = (offset, offset + band_height)
            offset += band_height
        in_indices = [i for i, flow in enumerate(flows) if flow.target_id == node_id]
        in_indices.sort(
            key=lambda i: (
                by_id[flows[i].source_id].stage,
                placed[flows[i].source_id].y0,
                flows[i].source_id,
            )
        )
        offset = placed_node.y0
        for i in in_indices:
            band_height = flows[i].value * scale
            target_bands[i] = (offset, offset + band_height)
            offset += band_height

    ribbons: list[SankeyRibbon] = []
    for i, flow in enumerate(flows):
        source_node = placed[flow.source_id]
        target_node = placed[flow.target_id]
        sy0, sy1 = source_bands[i]
        ty0, ty1 = target_bands[i]
        ribbons.append(
            SankeyRibbon(
                source_id=flow.source_id,
                target_id=flow.target_id,
                value=flow.value,
                x_source=source_node.x1,
                x_target=target_node.x0,
                y_source0=sy0,
                y_source1=sy1,
                y_target0=ty0,
                y_target1=ty1,
            )
        )
    return SankeyLayout(
        width=width, height=height, nodes=ordered_nodes, ribbons=ribbons
    )


@dataclass(frozen=True)
class ApplicationJourney:
    """Statusverlauf einer Bewerbung fuer den Funnel.

    Attribute:
        application_id: Bewerbung, auf die sich der Verlauf bezieht.
        transitions: Statuscodes nach APPLIED in zeitlicher Reihenfolge
            (z. B. ('INTERVIEW', 'REJECTED')); leer = keine Reaktion.
        acknowledged: True, wenn eine bestaetigte Eingangsbestaetigung
            (Mail-Rueckmeldung) vorliegt, aber kein Statuswechsel folgte.
    """

    application_id: int
    transitions: tuple[str, ...] = ()
    acknowledged: bool = False


#: Fixe Knoten des Bewerbungs-Funnels (id, label, stufe).
_FUNNEL_NODES: tuple[tuple[str, str, int], ...] = (
    ("beworben", "Beworben", 0),
    ("keine_antwort", "keine Antwort", 1),
    ("eingangsbestaetigung", "Eingangsbestaetigung", 1),
    ("absage", "Absage", 1),
    ("einladung", "Einladung", 1),
    ("interview", "Interview", 2),
    ("angebot", "Angebot", 3),
    ("absage_interview", "Absage", 3),
)

_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {JobStatus.REJECTED.value, JobStatus.NO_INTEREST.value}
)
_INTERVIEW_STATUSES: frozenset[str] = frozenset(
    {JobStatus.INTERVIEW.value, JobStatus.OFFER.value}
)


def build_funnel(
    journeys: Iterable[ApplicationJourney],
) -> tuple[list[SankeyNode], list[SankeyFlow]]:
    """Leitet Knoten und Fluesse des Bewerbungs-Funnels aus Verlaeufen ab.

    Einordnung je Bewerbung (deterministisch, es wird nichts geraten):
    - Erreichtes Interview: INTERVIEW oder OFFER im Verlauf
      (OFFER impliziert ein Interview).
    - Sonst Absage: REJECTED oder NO_INTEREST im Verlauf.
    - Sonst Eingangsbestaetigung: bestaetigte Mail ohne Statuswechsel.
    - Sonst keine Antwort.
    Nach dem Interview fuehrt OFFER zu 'Angebot', eine spaetere Absage zu
    'Absage' (Stufe 3); ohne weitere Reaktion endet der Fluss bei
    'Interview'.

    Args:
        journeys: Statusverlaeufe beliebig vieler Bewerbungen.

    Returns:
        (Knoten, Fluesse): nur Knoten mit Fluss, in fester
        Stufen-/Eingabereihenfolge; leere Listen ohne Bewerbungen.
    """
    counts: dict[tuple[str, str], int] = {}

    def add_flow(source_id: str, target_id: str) -> None:
        """Erhoeht den Fluss zwischen zwei Knoten um eins.

        Args:
            source_id: Knoten-id der Quellstufe.
            target_id: Knoten-id der Zielstufe.
        """
        counts[(source_id, target_id)] = counts.get((source_id, target_id), 0) + 1

    for journey in journeys:
        transitions = journey.transitions
        interview_index = next(
            (
                index
                for index, code in enumerate(transitions)
                if code in _INTERVIEW_STATUSES
            ),
            None,
        )
        add_flow("beworben", _stage_one_node(transitions, journey.acknowledged))
        if interview_index is None:
            continue
        add_flow("einladung", "interview")
        after = transitions[interview_index + 1:]
        if "OFFER" in transitions:
            add_flow("interview", "angebot")
        elif any(code in _TERMINAL_STATUSES for code in after):
            add_flow("interview", "absage_interview")

    used: set[str] = set()
    for source_id, target_id in counts:
        used.add(source_id)
        used.add(target_id)
    nodes = [
        SankeyNode(node_id=node_id, label=label, stage=stage)
        for node_id, label, stage in _FUNNEL_NODES
        if node_id in used
    ]
    flows = [
        SankeyFlow(source_id=source_id, target_id=target_id, value=value)
        for (source_id, target_id), value in sorted(counts.items())
    ]
    return nodes, flows


def sample_bezier(
    x0: float,
    y0: float,
    cx1: float,
    cy1: float,
    cx2: float,
    cy2: float,
    x1: float,
    y1: float,
    samples: int = 16,
) -> list[tuple[float, float]]:
    """Samplet eine kubische Bezier-Kurve in gleichmaessigen Schritten.

    Wird von SVG-Export und Canvas-Renderer gemeinsam genutzt, damit
    beide dieselbe Bandform zeigen.

    Args:
        x0, y0: Startpunkt. cx1, cy1: erster Kontrollpunkt.
        cx2, cy2: zweiter Kontrollpunkt. x1, y1: Endpunkt.
        samples: Anzahl Intervalle (Stuetzpunkte = samples + 1, mindestens 1).

    Returns:
        Liste von (x, y)-Stuetzpunkten inklusive Start- und Endpunkt.
    """
    steps = max(1, samples)
    points: list[tuple[float, float]] = []
    for step in range(steps + 1):
        t = step / steps
        mt = 1 - t
        x = mt**3 * x0 + 3 * mt**2 * t * cx1 + 3 * mt * t**2 * cx2 + t**3 * x1
        y = mt**3 * y0 + 3 * mt**2 * t * cy1 + 3 * mt * t**2 * cy2 + t**3 * y1
        points.append((x, y))
    return points


def _stage_one_node(transitions: Sequence[str], acknowledged: bool) -> str:
    """Bestimmt den Stufe-1-Knoten einer Bewerbung.

    Args:
        transitions: Statuscodes nach APPLIED (zeitlich sortiert).
        acknowledged: True bei bestaetigter Eingangsbestaetigung.

    Returns:
        Knoten-Kennung aus 'einladung', 'absage',
        'eingangsbestaetigung' oder 'keine_antwort'.
    """
    if any(code in _INTERVIEW_STATUSES for code in transitions):
        return "einladung"
    if any(code in _TERMINAL_STATUSES for code in transitions):
        return "absage"
    if acknowledged:
        return "eingangsbestaetigung"
    return "keine_antwort"
