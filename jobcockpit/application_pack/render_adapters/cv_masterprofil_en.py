"""Adapter: englischer CV-Renderer aus ``templates\\`` (T58).

Spiegelt ``cv_masterprofil_de`` fuer ``CV_Masterprofil_EN_v1.py``: die
Vorlage liegt unveraendert in ``templates\\`` und wird per importlib
geladen. Der Adapter ersetzt nur die hartcodierte Foto-Pfade der Vorlage
durch das Profilfoto aus ``templates\\`` und ruft ``render(data, out)``
mit einem absoluten Zielpfad.

Der Aufruf erfolgt in einem eigenen Prozess (siehe
``jobcockpit.application_pack.renderer.render_pdf``); der Adapter importiert
deshalb bewusst kein ``jobcockpit``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

TEMPLATE_NAME = "CV_Masterprofil_EN_v1.py"
PHOTO_NAME = "Bewerbungsfoto_Anzug.png"


def templates_dir() -> Path:
    """Templates-Wurzel des Repos relativ zu diesem Adapter.

    Returns:
        Verzeichnis ``templates\\`` (dieser Adapter liegt zwei Ebenen
        darunter in ``jobcockpit/application_pack/render_adapters``).
    """
    return Path(__file__).resolve().parents[3] / "templates"


def load_template(name: str) -> ModuleType:
    """Laedt die Vorlage aus ``templates\\`` als Modul (Original unveraendert).

    Args:
        name: Dateiname der Vorlage in ``templates\\``.

    Returns:
        Geladenes Modul mit ``DATA`` und ``render``.

    Raises:
        FileNotFoundError: Wenn die Vorlage fehlt.
    """
    path = templates_dir() / name
    if not path.is_file():
        raise FileNotFoundError(f"Vorlage fehlt: {path}")
    spec = importlib.util.spec_from_file_location(f"template_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Vorlage laedt nicht: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str]) -> int:
    """Rendert den Lebenslauf aus Payload-Datei in Zielpfad.

    Args:
        argv: ``[payload.json, ziel.pdf]``.

    Returns:
        0 bei Erfolg, 1 bei Benutzungs-/Vorlagenfehler, 2 bei fehlender
        Eingabedatei.
    """
    if len(argv) != 3:
        print("usage: cv_masterprofil_en.py <payload.json> <ziel.pdf>", file=sys.stderr)
        return 1
    payload_path = Path(argv[1])
    if not payload_path.is_file():
        print(f"payload fehlt: {payload_path}", file=sys.stderr)
        return 2
    data = json.loads(payload_path.read_text(encoding="utf-8"))
    try:
        module = load_template(TEMPLATE_NAME)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    photo = templates_dir() / PHOTO_NAME
    if photo.is_file():
        setattr(module, "PHOTO", str(photo))
    module.render(data, str(Path(argv[2]).resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
