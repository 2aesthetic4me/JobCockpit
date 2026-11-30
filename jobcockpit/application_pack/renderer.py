"""Unterprozess-Wrapper fuer die Vorlagen-Renderer (T11).

Die Vorlagenskripte in ``templates/`` bleiben der deterministische Renderer
und werden niemals veraendert. Der Wrapper startet sie als Unterprozess mit
demselben Python-Interpreter (``sys.executable``) in einem temporaeren
Verzeichnis, uebergibt die Druckdaten als ``data.json`` und kopiert die
Ausgabe in den Bewerbungsordner. Zeitlimit, Fehlerbehandlung und
Raumaufraeumung sind Teil des Vertrags.

Sicherheitsgrenze: Es wird ausschliesslich das angegebene Skript gelesen;
PDFs, Bilder oder personenbezogene Dateien der Vorlage werden vom Wrapper
nie geoeffnet. Getestet wird mit synthetischen Mini-Vorlagen in Temp-Ordnern.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

from jobcockpit.application_pack.exceptions import (
    PackWriteError,
    RendererError,
)

#: Standard-Zeitlimit des Renderer-Unterprozesses in Sekunden.
DEFAULT_TIMEOUT_SECONDS = 60.0

#: Maximale Laenge uebernommener Renderer-Meldungen (Fehlerdetails).
_MAX_MESSAGE_CHARS = 400


def _tail(value: str) -> str:
    """Kuerzt eine Renderer-Meldung auf meldbare Laenge.

    Args:
        value: Rohe Stdout-/Stdout-Ausgabe.

    Returns:
        Die letzten ``_MAX_MESSAGE_CHARS`` Zeichen, einzeilig gemacht.
    """
    flat = " ".join(value.split())
    return flat[-_MAX_MESSAGE_CHARS:] if len(flat) > _MAX_MESSAGE_CHARS else flat


def render_pdf(
    *,
    script: Path,
    payload: Mapping[str, Any],
    output_name: str,
    output_dir: Path,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Path:
    """Rendert ein Dokument im Unterprozess und kopiert es in den Zielordner.

    Ablauf: Temp-Verzeichnis anlegen, Druckdaten als ``data.json`` schreiben,
    ``python <script> data.json out.pdf`` mit Zeitlimit ausfuehren, die
    Ausgabe in ``output_dir/output_name`` kopieren und das Temp-Verzeichnis
    rueckstandlos entfernen. Das Vorlagenskript wird nur gelesen.

    Args:
        script: Pfad zum Vorlagen-Renderer (unveraenderlich).
        payload: JSON-artige Druckdaten gemaess Vorlagenschema.
        output_name: Dateiname der Ausgabe im Zielordner (einfacher Name).
        output_dir: Zielordner (Bewerbungsordner); wird bei Bedarf angelegt.
        timeout_seconds: Zeitlimit des Unterprozesses.

    Returns:
        Pfad der kopierten Ausgabedatei.

    Raises:
        RendererError: Skript fehlt, Timeout, Nicht-Null-Exitcode oder
            fehlende Ausgabedatei.
        PackWriteError: Ziel existiert bereits (nie ueberschreiben) oder
            Kopie/Schreiben schlug fehl.
    """
    script = Path(script)
    output_dir = Path(output_dir)
    if not script.is_file():
        raise RendererError("Renderer-Skript nicht gefunden", details=str(script))
    if not output_name or Path(output_name).name != output_name:
        raise RendererError(
            "Ausgabename muss ein einfacher Dateiname sein",
            details=output_name,
        )
    if timeout_seconds <= 0:
        raise RendererError(
            "Zeitlimit muss positiv sein", details=str(timeout_seconds)
        )

    target = output_dir / output_name
    if target.exists():
        raise PackWriteError(
            "Ausgabedatei existiert bereits",
            details=f"{target}; vorhandene Dateien werden nie ueberschrieben",
        )

    with tempfile.TemporaryDirectory(prefix="jc-render-") as tmp_name:
        tmp = Path(tmp_name)
        data_path = tmp / "data.json"
        out_path = tmp / "out.pdf"
        try:
            data_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            raise RendererError(
                "Druckdaten konnten nicht geschrieben werden",
                details=str(exc),
            ) from exc
        try:
            completed = subprocess.run(
                [sys.executable, str(script), "data.json", "out.pdf"],
                cwd=str(tmp),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise RendererError(
                f"Renderer ueberschreitet Zeitlimit von {timeout_seconds}s",
                details=script.name,
            ) from exc
        except OSError as exc:
            raise RendererError(
                "Renderer-Unterprozess konnte nicht gestartet werden",
                details=f"{script}: {exc}",
            ) from exc
        if completed.returncode != 0:
            raise RendererError(
                "Renderer meldete Fehler",
                details=(
                    f"exit={completed.returncode}; "
                    f"stderr: {_tail(completed.stderr) or _tail(completed.stdout)}"
                ),
            )
        if not out_path.is_file():
            raise RendererError(
                "Renderer schrieb keine Ausgabedatei",
                details=f"{script.name}; stdout: {_tail(completed.stdout)}",
            )
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out_path, target)
        except OSError as exc:
            raise PackWriteError(
                "Renderausgabe konnte nicht kopiert werden",
                details=f"{out_path} -> {target}: {exc}",
            ) from exc
    return target
