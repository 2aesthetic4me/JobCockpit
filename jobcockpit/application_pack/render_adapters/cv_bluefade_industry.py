"""Adapter des Lebenslauf-Renderers ``CV_BlueFade_Industry_Master_v3.py`` (T75, T76).

Startet die unveraenderte Vorlage aus ``templates/`` fuer den
Renderer-Unterprozess aus ``jobcockpit.application_pack.renderer``. Drei
Anpassungen sind noetig, weil die Vorlage aus einer anderen Umgebung stammt:

1. Die Vorlage legt den Ordner ihrer Ausgabe an. Der Renderer-Unterprozess
   startet in einem temporaeren Verzeichnis mit dem relativen Namen
   ``out.pdf``, und ``os.makedirs('')`` scheitert daran; der Adapter uebergibt
   deshalb einen absoluten Ausgabepfad.
2. Die Vorlage heisst wie ein Fremdmodul und wuerde beim normalen Import den
   Namen ``string`` belegen; der Adapter laedt sie deshalb ueber den
   Dateipfad unter eigenem Modulenamen.
3. Die Vorlage zeichnet nur eine Seite, und ihre Seitenleistengruppe setzt den
   Text pauschal unter eine einzeilige Ueberschrift. Der Adapter ersetzt die
   Gruppenfunktion (zweizeilige Ueberschriften schieben den Text erst nach
   sich, einheitliches Symbol) und setzt eine Canvas-Unterklasse ein, die vor
   dem Speichern malt, was ``bluefade_data`` vorbereitet hat: Foto und notfalls
   das Werkzeugpanel in der Seitenleiste der ersten Seite sowie eine zweite
   Seite mit Kopf, Fortsetzungszeilen, Foto und Werkzeugpanel in der eigenen
   Seitenleistenspalte. Die Vorlage bleibt unangetastet; jeder zugesetzte Text
   kommt fertig umgebrochen aus den Druckdaten.

Die Vorlage selbst wird nur gelesen, nie veraendert. Das Skript importiert
kein JobCockpit-Modul, weil es als eigenstaendiger Unterprozess laeuft.

Aufruf: ``python cv_bluefade_industry.py data.json out.pdf``
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

#: Vorlagenskript im Vorlagenordner der Repository-Wurzel.
TEMPLATE_NAME = "CV_BlueFade_Industry_Master_v3.py"


def templates_dir() -> Path:
    """Liefert den Vorlagenordner der Repository-Wurzel.

    Returns:
        Ordner ``templates`` zwei Ebenen ueber dem Paketordner dieses Skripts.
    """
    return Path(__file__).resolve().parents[3] / "templates"


def load_template(directory: Path) -> ModuleType:
    """Laedt die Vorlage als Modul, ohne sie zu veraendern.

    Args:
        directory: Vorlagenordner mit der Vorlagendatei.

    Returns:
        Ausgefuehrtes Vorlagenmodul mit ``render_cv(data, out)``.

    Raises:
        RuntimeError: Vorlagendatei fehlt oder ist nicht ladbar.
    """
    path = directory / TEMPLATE_NAME
    if not path.is_file():
        raise RuntimeError(f"Vorlagenskript nicht gefunden: {path}")
    spec = importlib.util.spec_from_file_location("jobcockpit_cv_template", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Vorlagenskript nicht ladbar: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _draw_photo(c: Any, photo: Any) -> None:
    """Setzt ein vorbereitetes Bild an die angegebene linke untere Ecke.

    Args:
        c: Canvas der Vorlage.
        photo: Bildblock aus den Druckdaten mit Pfad, Position und Mass; leer
            oder unvollstaendig wird uebergangen.
    """
    if not isinstance(photo, dict) or not photo.get("path"):
        return
    c.drawImage(
        str(photo["path"]),
        float(photo["x"]),
        float(photo["y"]),
        width=float(photo["w"]),
        height=float(photo["h"]),
        preserveAspectRatio=True,
        anchor="sw",
    )


def _draw_panel_row(c: Any, module: ModuleType, row: Any) -> None:
    """Zeichnet eine Zeile des Werkzeugpanels an vorgegebener Position.

    Args:
        c: Canvas der Vorlage.
        module: geladene Vorlage fuer Schriften und Farben.
        row: Zeile aus ``tools_panel`` oder ``continuation.panel``.
    """
    if not isinstance(row, dict):
        return
    size = float(row.get("size", 7.0))
    if row.get("kind") == "plabel":
        module._font(c, True, size, module.ACCENT)
    elif row.get("kind") == "pname":
        module._font(c, True, size, module.TEXT)
    else:
        module._font(c, False, size, module.MUTED)
    c.drawString(float(row["x"]), float(row["y"]), str(row.get("text", "")))


def _draw_side_extra(c: Any, module: ModuleType, payload: Any) -> None:
    """Ergaenzt die Seitenleiste der ersten Seite vor dem ersten Speichern.

    Args:
        c: Canvas der Vorlage, Seite eins ist noch offen.
        module: geladene Vorlage fuer Schriften und Farben.
        payload: Druckdaten aus ``build_bluefade_payload``.
    """
    if not isinstance(payload, dict):
        return
    _draw_photo(c, payload.get("photo"))
    for row in payload.get("tools_panel", []):
        _draw_panel_row(c, module, row)


def _make_sidebar_group(module: ModuleType) -> Callable[..., float]:
    """Seitenleistengruppe mit umgebrochener Ueberschrift, Punkt als Symbol.

    Die Vorlage setzt den Gruppentext pauschal 15.5 pt unter eine einzeilige
    Ueberschrift; zweizeilige Ueberschriften wurden deshalb vom Text
    ueberlagert. Ausserdem malt sie je Kompetenz ein anderes Symbol, das es
    fuer mehrere Felder des Masterprofils nicht gibt (leerer Kreis). Diese
    Ersetzung der Vorlagenfunktion rechnet den Vorschub von 15.5 pt je
    Ueberschriftzeile und setzt alle Gruppen mit demselben gefuellten Punkt.
    Breiten, Schriften und Schritte entsprechen exakt den Rechnungen in
    ``bluefade_data._side_depth`` (Ueberschrift 119 pt bei 7.8 pt fett,
    Faehigkeiten 124 pt bei 7.25 pt, Werkzeuge 126 pt bei 6.95 pt).

    Args:
        module: geladene Vorlage fuer Umbruch, Schriften und Farben.

    Returns:
        Funktion mit der Signatur der Vorlagenfunktion ``_sidebar_group``.
    """

    def _sidebar_group(
        c: Any, y: float, kind: str, heading: str, capability_lines: Any,
        tools_line: Any = None,
    ) -> float:
        """Zeichnet eine Seitenleistengruppe; Rueckgabe ist die neue y-Position."""
        del kind  # einheitliches Symbol fuer alle Gruppen
        heading_lines = module._wrap(str(heading).upper(), 119.0, 7.8, True, max_lines=2)
        module._font(c, True, 7.8, module.ACCENT)
        c.setFillColor(module.ACCENT)
        c.setStrokeColor(module.ACCENT)
        c.setLineWidth(1.15)
        c.circle(31.0, float(y) + 1.8, 1.6, stroke=0, fill=1)
        for index, line in enumerate(heading_lines):
            c.drawString(44.0, float(y) - 9.4 * index, line)
        y = float(y) - 15.5 * len(heading_lines)
        module._font(c, False, 7.25, module.TEXT)
        for line in capability_lines:
            for wrapped in module._wrap(line, 124.0, 7.25, False, max_lines=2):
                c.drawString(28.0, y, wrapped)
                y -= 9.0
        if tools_line:
            y -= 1.5
            module._font(c, False, 6.95, module.MUTED)
            for wrapped in module._wrap(tools_line, 126.0, 6.95, False, max_lines=3):
                c.drawString(28.0, y, wrapped)
                y -= 8.4
        return y - 14.5

    return _sidebar_group


def prepare_template(module: ModuleType, payload: Any) -> None:
    """Setzt Canvas und Seitenleistengruppe der geladenen Vorlage ein.

    Args:
        module: geladene Vorlage; wird nur in memorium angepasst.
        payload: Druckdaten fuer den Canvas.
    """
    setattr(module, "canvas", SimpleNamespace(Canvas=make_canvas_class(module, payload)))
    setattr(module, "_sidebar_group", _make_sidebar_group(module))


def _draw_continuation_row(c: Any, module: ModuleType, row: Any) -> None:
    """Zeichnet eine Fortsetzungszeile der zweiten Seite an fester Position.

    Args:
        c: Canvas der Vorlage, Seite zwei ist geoeffnet.
        module: geladene Vorlage fuer Schriften, Farben und Linien.
        row: Zeile aus ``continuation.rows`` mit ``kind``, Position, Zeilen,
            Schrift, Schritt und moeglichem rechtsbuendigen Datum.
    """
    if not isinstance(row, dict):
        return
    kind = row.get("kind")
    y = float(row["y"])
    if kind == "rule":
        module._draw_rule(c, y)
        return
    if kind == "heading":
        module._font(c, True, 8.0, module.ACCENT)
        c.drawString(module.MAIN_X, y, str(row.get("text", "")))
        return
    lines = list(row.get("lines", []))
    step = float(row.get("step", 9.5))
    size = float(row.get("size", 8.0))
    if kind == "bullet":
        module._font(c, False, size, module.TEXT)
        c.drawString(module.MAIN_X, y, module.BULLET)
        text_x = module.MAIN_X + 12.0
    else:
        bold = str(row.get("font", "")).endswith("Bold")
        color = module.MUTED if kind in ("meta", "text") else module.TEXT
        module._font(c, bold, size, color)
        text_x = module.MAIN_X
    for index, line in enumerate(lines):
        c.drawString(text_x, y - step * index, str(line))
    if row.get("date"):
        module._font(c, False, 8.0, module.MUTED)
        c.drawRightString(module.RIGHT_X, y, str(row["date"]))


def _draw_page_two(c: Any, module: ModuleType, payload: Any, cont: Any) -> None:
    """Zeichnet die zweite Seite: blauen Kopf, Fortsetzung, Foto und Panel.

    Args:
        c: Canvas der Vorlage; die Seite ist frisch geoeffnet.
        module: geladene Vorlage.
        payload: Druckdaten fuer Kopfzeilenuebernahme.
        cont: ``continuation``-Plan mit Kopf, Reihen, Foto und Panel.
    """
    module._sidebar_gradient(c)
    module._font(c, True, 12.2, module.ACCENT)
    c.drawString(module.MAIN_X, 786.0, str(cont.get("title", "")))
    role = str(payload.get("role_title", ""))
    if role:
        module._font(c, False, 8.7, module.MUTED)
        c.drawString(module.MAIN_X, 771.0, role)
    module._draw_rule(c, 758.0)
    _draw_photo(c, cont.get("photo"))
    for row in cont.get("rows", []):
        _draw_continuation_row(c, module, row)
    for row in cont.get("panel", []):
        _draw_panel_row(c, module, row)


def make_canvas_class(module: ModuleType, payload: Any) -> type:
    """Canvas-Unterklasse, die Ergaenzungen und die zweite Seite anhaengt.

    Args:
        module: geladene Vorlage; liefert deren Canvas-Basisklasse.
        payload: Druckdaten mit ``photo``, ``tools_panel`` und ``continuation``.

    Returns:
        Unterklasse des Vorlagen-Canvas, deren ``save()`` zuerst malt.
    """

    canvas_box: Any = getattr(module, "canvas")
    base_canvas: Any = canvas_box.Canvas

    class ContinuationCanvas(base_canvas):  # type: ignore[misc]  # Basis kommt aus der geladenen Vorlage
        """Canvas, der vor dem Speichern Zusatz und zweite Seite zeichnet."""

        def save(self) -> None:
            """Zeichnet die Zusatzinhalte und schliesst das PDF ab."""
            _draw_side_extra(self, module, payload)
            cont = payload.get("continuation") if isinstance(payload, dict) else None
            if isinstance(cont, dict) and (
                cont.get("rows") or cont.get("photo") or cont.get("panel")
            ):
                self.showPage()
                _draw_page_two(self, module, payload, cont)
            super().save()

    return ContinuationCanvas


def main(argv: list[str]) -> int:
    """Rendert den Lebenslauf; Rueckgabe ist der Exitcode des Prozesses.

    Args:
        argv: Programmname, Pfad der Druckdaten, Pfad der Ausgabe.

    Returns:
        0 bei Erfolg, 2 bei falscher Aufrufform, 1 bei einem Fehler, den die
        Vorlage oder eine fehlende Vorlagendatei meldet.
    """
    if len(argv) != 3:
        print(f"usage: {Path(argv[0]).name} data.json out.pdf", file=sys.stderr)
        return 2
    try:
        module = load_template(templates_dir())
        data: Any = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Lebenslauf-Vorlage nicht startbereit: {exc}", file=sys.stderr)
        return 1
    if not hasattr(module, "render_cv"):
        print("Lebenslauf-Vorlage hat keine Funktion render_cv", file=sys.stderr)
        return 1
    prepare_template(module, data)
    try:
        module.render_cv(data, str(Path(argv[2]).resolve()))
    except Exception as exc:  # Grenzadapter: Vorlagenfehler als Exitcode melden
        print(f"Lebenslauf-Renderer meldete Fehler: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
