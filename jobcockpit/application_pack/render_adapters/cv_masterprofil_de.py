"""Adapter des Lebenslauf-Renderers ``CV_Masterprofil_DE_v4.py`` (T58).

Startet die unveraenderte Vorlage aus ``templates/`` fuer den
Renderer-Unterprozess aus ``jobcockpit.application_pack.renderer``. Zwei
Anpassungen sind noetig, weil die Vorlage aus einer anderen Umgebung stammt:

1. Die Vorlage haelt einen Foto-Pfad aus einer fremden Maschine
   (``/mnt/data/...``); der Adapter setzt ihn auf das Bewerbungsfoto im
   Vorlagenordner um.
2. Die Vorlage legt den Ordner ihrer Ausgabe an. Der Renderer-Unterprozess
   startet in einem temporaeren Verzeichnis mit dem relativen Namen
   ``out.pdf``, und ``os.makedirs('')`` scheitert daran; der Adapter uebergibt
   deshalb einen absoluten Ausgabepfad.

Die Vorlage selbst wird nur gelesen, nie veraendert. Das Skript importiert
kein JobCockpit-Modul, weil es als eigenstaendiger Unterprozess laeuft.

Aufruf: ``python cv_masterprofil_de.py data.json out.pdf``
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

#: Vorlagenskript im Vorlagenordner der Repository-Wurzel.
TEMPLATE_NAME = "CV_Masterprofil_DE_v4.py"
#: Foto der Vorlage; die Vorlage nennt einen ungueltigen Fremd-Pfad.
PHOTO_NAME = "Bewerbungsfoto_Anzug.png"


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
        Ausgefuehrtes Vorlagenmodul mit ``render(data, out)``.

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


def main(argv: list[str]) -> int:
    """Rendert den Lebenslauf; Rueckgabe ist der Exitcode des Prozesses.

    Args:
        argv: Programmname, Pfad der Druckdaten, Pfad der Ausgabe.

    Returns:
        0 bei Erfolg, 2 bei falscher Aufrufform, 1 bei einem Fehler, den die
        Vorlage oder eine fehlende Vorlagendatei meldet.
    """
    if len(argv) != 3:
        print(
            f"usage: {Path(argv[0]).name} data.json out.pdf",
            file=sys.stderr,
        )
        return 2
    directory = templates_dir()
    photo = directory / PHOTO_NAME
    if not photo.is_file():
        print(f"Bewerbungsfoto fehlt: {photo}", file=sys.stderr)
        return 1
    try:
        module = load_template(directory)
        data: Any = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Lebenslauf-Vorlage nicht startbereit: {exc}", file=sys.stderr)
        return 1
    setattr(module, "PHOTO", str(photo))
    try:
        module.render(data, str(Path(argv[2]).resolve()))
    except Exception as exc:  # Grenzadapter: Vorlagenfehler als Exitcode melden
        print(f"Lebenslauf-Renderer meldete Fehler: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
