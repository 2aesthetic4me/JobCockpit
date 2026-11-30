"""Erzeugung der Bewerbungsdokumente aus Vorlagen (T11).

Verdrahtet die Stuecke zu einem deterministischen Ablauf:

1. Anschreiben-Inhalt streng validieren (Schema, Zeilenlimits),
2. Belegpflicht deterministisch pruefen (Master-JSON bzw. Ledger),
3. CV-Auswahl validieren und Druckdaten nur aus Master-Originalwerten bauen,
4. beide Dokumente per Unterprozess-Renderer in den Zielordner rendern,
5. Zertifikate als Zusatzunterlagen mitkopieren.

Der Lebenslauf darf hoechstens ``MAX_CV_PAGES`` Seiten fuellen (T75). Dafuer
werden die BlueFade-Stufen der Kurzfassung der Reihe nach durchprobiert: erst
als Unterprozess gerendert, dann die Seiten nachgezaehlt. Was am Ende steht,
ist die gemessene Wahrheit aus der Datei, nicht eine Abschaetzung.

Bestehende Dateien im Zielordner werden nie ueberschrieben. Persoenliche
Vorlagendateien (PDF, Foto, Unterschrift) werden von diesem Modul nie
geoeffnet; die Renderer erledigen das in ihrem eigenen Unterprozess.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from jobcockpit.application_pack.bluefade_data import (
    FIT_LEVELS,
    LEVEL_LABELS,
    BlueFadeBuild,
    BlueFadeDataError,
    build_bluefade_payload,
)
from jobcockpit.application_pack.cover_letter import (
    CoverLetterDraft,
    parse_cover_letter_payload,
)
from jobcockpit.application_pack.cv_selection import (
    CvSelection,
    build_cv_payload,
    parse_cv_selection,
)
from jobcockpit.application_pack.evidence_rules import (
    SupportedEvidenceProtocol,
    verify_cover_letter,
)
from jobcockpit.application_pack.exceptions import (
    ApplicationPackError,
    PackWriteError,
    RendererError,
)
from jobcockpit.application_pack.master_profile import CvMasterProfile
from jobcockpit.application_pack.renderer import (
    DEFAULT_TIMEOUT_SECONDS,
    render_pdf,
)

#: Standard-Ausgabenamen im Bewerbungsordner.
COVER_OUTPUT_NAME = "Anschreiben.pdf"
CV_OUTPUT_NAME = "Lebenslauf.pdf"

#: Lebenslaeufer, die "Bewerben" drucken kann (T75).
CV_LAYOUT_BLUEFADE = "bluefade"
CV_LAYOUT_MASTERPROFIL = "masterprofil"

#: Seitengrenze des Lebenslaufs; darueber wird gekuerzt und am Ende gewarnt.
MAX_CV_PAGES = 2

#: Muster der Seitensobjekte in einer unkomprimierten PDF-Datei.
_PAGE_OBJECT = re.compile(rb"/Type\s*/Page(?![sS])")


@dataclass(frozen=True)
class ApplicationDocumentsResult:
    """Ergebnis eines erfolgreichen Dokumentenlaufs.

    Attribute:
        cover_pdf: Gerenderte Anschreibendatei im Zielordner.
        cv_pdf: Gerenderte Lebenslaufdatei im Zielordner.
        certificates: Kopierte Zertifikatsdateien im Zielordner.
        warnings: Hinweise (z. B. uebersprungene Zertifikate mit Suffix).
    """

    cover_pdf: Path
    cv_pdf: Path
    certificates: tuple[Path, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class CvRenderOutcome:
    """Ergebnis des Lebenslauf-Renderlaufs (T75).

    Attribute:
        cv_pdf: Gerenderte Lebenslaufdatei im Zielordner.
        layout: Gedruckter Lebenslauf-Typ (``CV_LAYOUT_BLUEFADE`` oder
            ``CV_LAYOUT_MASTERPROFIL``).
        pages: Nachgezaehlte Seiten der fertigen Datei.
        fit_level: Bei BlueFade die verwendete Stufe der Kurzfassung, sonst
            ``None``.
        warnings: Hinweise zu gekuerzten Eintraegen oder einer ueberschrittenen
            Seitengrenze.
    """

    cv_pdf: Path
    layout: str
    pages: int
    fit_level: int | None
    warnings: tuple[str, ...]


def count_pdf_pages(path: Path) -> int:
    """Zaehlt die Seiten einer gerenderten PDF-Datei.

    Der Wert stammt aus der fertigen Datei: ``pypdf`` zaehlt, wenn es
    installiert ist (Entwicklungsumgebung). Kann es die Datei nicht lesen,
    zaehlt es die Seitensobjekte der unkomprimierten PDF; beide Wege ergeben
    fuer die Renderer dieses Projekts dieselbe Zahl. Findet auch der zweite
    Weg nichts, ist die Datei kaputt.

    Args:
        path: PDF-Datei.

    Returns:
        Anzahl Seiten.

    Raises:
        ApplicationPackError: Datei nicht lesbar oder ohne Seitensobjekt.
    """
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ApplicationPackError(
            "Gerenderte Datei nicht lesbar", details=f"{path}: {exc}"
        ) from exc
    pypdf_note = ""
    try:
        from pypdf import PdfReader
    except ImportError:
        pypdf_note = "pypdf nicht installiert"
    else:
        try:
            return len(PdfReader(path).pages)
        except Exception as exc:  # Grenzadapter: unvollstaendige PDF-Datei
            pypdf_note = f"pypdf: {exc}"
    pages = len(_PAGE_OBJECT.findall(raw))
    if pages == 0:
        raise ApplicationPackError(
            "Seitenzahl der gerenderten Datei nicht lesbar",
            details=f"{path}; {pypdf_note}",
        )
    return pages


def copy_certificates(
    sources: Sequence[Path], target_dir: Path
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """Kopiert Zertifikate in den Zielordner, ohne je zu ueberschreiben.

    Args:
        sources: Quelldateien (z. B. Zertifikats-PDFs).
        target_dir: Zielordner fuer Zusatzunterlagen.

    Returns:
        Tuple (kopierte Zielpfade, Warnungen bei Namenskonflikten mit
        Suffixloesung).

    Raises:
        ApplicationPackError: Quelle fehlt oder Kopie schlug fehl.
    """
    target_dir = Path(target_dir)
    copied: list[Path] = []
    warnings: list[str] = []
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PackWriteError(
            "Zielordner fuer Zertifikate nicht anlegbar",
            details=f"{target_dir}: {exc}",
        ) from exc
    for source in sources:
        source = Path(source)
        if not source.is_file():
            raise ApplicationPackError(
                "Zertifikat nicht gefunden", details=str(source)
            )
        target = target_dir / source.name
        if target.exists():
            stem, suffix = target.stem, target.suffix
            counter = 2
            while target.exists():
                target = target_dir / f"{stem}-{counter}{suffix}"
                counter += 1
            warnings.append(
                f"Namenskonflikt: {source.name} als {target.name} kopiert"
            )
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            raise ApplicationPackError(
                "Zertifikat konnte nicht kopiert werden",
                details=f"{source} -> {target}: {exc}",
            ) from exc
        copied.append(target)
    return tuple(copied), tuple(warnings)


def generate_application_documents(
    *,
    cover_payload: Mapping[str, Any],
    cover_script: Path,
    cv_script: Path,
    master: CvMasterProfile,
    cv_selection: Mapping[str, Any] | CvSelection,
    output_dir: Path,
    certificates: Sequence[Path] = (),
    ledger: SupportedEvidenceProtocol | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    cover_output_name: str = COVER_OUTPUT_NAME,
    cv_output_name: str = CV_OUTPUT_NAME,
    cv_layout: str = CV_LAYOUT_BLUEFADE,
    cv_fallback_script: Path | None = None,
) -> ApplicationDocumentsResult:
    """Erzeugt Anschreiben, Lebenslauf und Zertifikatskopien im Zielordner.

    Pruefungen (Schema, Belegpflicht, Auswahl) laufen vor dem ersten
    Rendereraufruf: bei einem Verstoss entsteht keine einzige Datei.

    Args:
        cover_payload: Variabler Anschreiben-Inhalt als JSON-Objekt.
        cover_script: Pfad zum Anschreiben-Renderer (unveraenderlich).
        cv_script: Pfad zum CV-Renderer (unveraenderlich).
        master: Master-Profil als einzige Faktenbasis.
        cv_selection: CV-Auswahl als JSON-Objekt oder fertige ``CvSelection``.
        output_dir: Bewerbungsordner; Dateien werden nie ueberschrieben.
        certificates: Zertifikatsdateien fuer Zusatzunterlagen.
        ledger: Optionaler EvidenceLedger fuer Nicht-Master-Belege.
        timeout_seconds: Zeitlimit je Renderer-Unterprozess.
        cover_output_name: Dateiname des Anschreibens; ein zweiter Lauf
            bekommt darin einen eigenen Namen (T58).
        cv_output_name: Dateiname des Lebenslaufs, gleiche Regel.
        cv_layout: Lebenslauf-Aufbau; ``CV_LAYOUT_BLUEFADE`` ist der Standard
            des deutschen Lebenslaufs (T75), ``CV_LAYOUT_MASTERPROFIL`` der
            bisherige Weg (englischer Lebenslauf, Rueckfallpfad).
        cv_fallback_script: Ersatz-CV-Renderer fuer den Fall, dass der Stoff des
            Masterprofils in keine Kurzfassung der Standardvorlage passt (T75).

    Returns:
        ``ApplicationDocumentsResult`` mit allen erzeugten Pfaden.

    Raises:
        CoverLetterSchemaError: Anschreiben-Inhalt ungueltig.
        ClaimVerificationError: Belegpflicht verletzt.
        CvSelectionError: CV-Auswahl ungueltig oder Sprachkonflikt.
        BlueFadeDataError: Der Master-Stoff passt in keine Kurzfassung des
            BlueFade-Lebenslaufs (T75).
        RendererError: Renderer fehlgeschlagen (Timeout, Fehler, keine Datei).
        PackWriteError: Zielpfad existiert oder Schreiben fehlgeschlagen.
    """
    draft: CoverLetterDraft = parse_cover_letter_payload(cover_payload)
    verify_cover_letter(draft, master, ledger=ledger)
    selection = (
        cv_selection
        if isinstance(cv_selection, CvSelection)
        else parse_cv_selection(cv_selection)
    )

    cover_pdf = render_pdf(
        script=cover_script,
        payload=draft.to_renderer_payload(),
        output_name=cover_output_name,
        output_dir=output_dir,
        timeout_seconds=timeout_seconds,
    )
    cv = generate_cv_document(
        cv_script=cv_script,
        master=master,
        cv_selection=selection,
        output_dir=output_dir,
        cv_layout=cv_layout,
        cv_output_name=cv_output_name,
        cv_fallback_script=cv_fallback_script,
        timeout_seconds=timeout_seconds,
    )
    cert_copies, warnings = copy_certificates(certificates, output_dir)
    return ApplicationDocumentsResult(
        cover_pdf=cover_pdf,
        cv_pdf=cv.cv_pdf,
        certificates=cert_copies,
        warnings=warnings + cv.warnings,
    )


def generate_cv_document(
    *,
    cv_script: Path,
    master: CvMasterProfile,
    cv_selection: Mapping[str, Any] | CvSelection,
    output_dir: Path,
    cv_layout: str = CV_LAYOUT_BLUEFADE,
    cv_output_name: str = CV_OUTPUT_NAME,
    cv_fallback_script: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_pages: int = MAX_CV_PAGES,
) -> CvRenderOutcome:
    """Erzeugt den Lebenslauf im Zielordner und prueft seine Seitenzahl (T75).

    BlueFade ist der Standard des deutschen Lebenslaufs: die Stufen der
    Kurzfassung werden der Reihe nach gebaut, gerendert und nachgezaehlt, bis
    die Datei die Seitengrenze einhaelt. Reicht keine Stufe, bleibt die kleinste
    Datei stehen und das Ergebnis traegt eine eindeutige Warnung - nie eine
    still gedruckte dritte Seite. Der Masterprofil-Aufbau (etwa fuer den
    englischen Lebenslauf) laeuft unveraendert durch denselben Seitencheck.

    Args:
        cv_script: Pfad zum CV-Renderer (unveraenderlich).
        master: Master-Profil als einzige Faktenbasis.
        cv_selection: CV-Auswahl als JSON-Objekt oder fertige ``CvSelection``.
        output_dir: Bewerbungsordner; Dateien werden nie ueberschrieben.
        cv_layout: ``CV_LAYOUT_BLUEFADE`` oder ``CV_LAYOUT_MASTERPROFIL``.
        cv_output_name: Dateiname des Lebenslaufs.
        cv_fallback_script: Ersatz-Renderer, wenn keine Stufe der Standardvorlage
            aus dem Masterprofil baubar ist; ohne ihn bleibt es beim Fehler.
        timeout_seconds: Zeitlimit je Renderer-Unterprozess.
        max_pages: Seitengrenze des Lebenslaufs.

    Returns:
        ``CvRenderOutcome`` mit Pfad, Seitenzahl, Stufe und Hinweisen.

    Raises:
        CvSelectionError: CV-Auswahl ungueltig oder Sprachkonflikt.
        ValueError: Unbekannter Lebenslauf-Aufbau.
        RendererError: Renderer fehlgeschlagen (Timeout, Fehler, keine Datei).
        PackWriteError: Zielpfad existiert oder Schreiben fehlgeschlagen.
        BlueFadeDataError: Master-Stoff passt nicht in BlueFade und keine
            Ersatzvorlage steht bereit.
        ApplicationPackError: Gerenderte Datei nicht lesbar.
    """
    if cv_layout not in (CV_LAYOUT_BLUEFADE, CV_LAYOUT_MASTERPROFIL):
        raise ValueError(f"unbekannter Lebenslauf-Aufbau: {cv_layout}")
    if max_pages < 1:
        raise ValueError("Seitengrenze muss mindestens eine Seite sein")
    selection = (
        cv_selection
        if isinstance(cv_selection, CvSelection)
        else parse_cv_selection(cv_selection)
    )
    levels = FIT_LEVELS if cv_layout == CV_LAYOUT_BLUEFADE else (0,)
    warnings: list[str] = []
    attempts: list[str] = []
    rendered_layout = cv_layout
    with tempfile.TemporaryDirectory(prefix="jc-cv-") as scratch:
        scratch_dir = Path(scratch)
        best_path: Path | None = None
        best_pages = 0
        best_level: int | None = None
        best_dropped: tuple[str, ...] = ()
        last_error: RendererError | None = None
        for level in levels:
            try:
                payload, dropped = _cv_payload(master, selection, cv_layout, level)
            except BlueFadeDataError as exc:
                attempts.append(f"{LEVEL_LABELS[level]}: {exc}")
                continue
            candidate_name = f"lebenslauf-stufe-{level}.pdf"
            try:
                render_pdf(
                    script=cv_script,
                    payload=payload,
                    output_name=candidate_name,
                    output_dir=scratch_dir,
                    timeout_seconds=timeout_seconds,
                )
            except RendererError as exc:
                last_error = exc
                attempt = f"{LEVEL_LABELS[level]}: {exc.message}"
                if exc.details:
                    attempt = f"{attempt} ({exc.details})"
                attempts.append(attempt)
                continue
            pages = count_pdf_pages(scratch_dir / candidate_name)
            if best_path is None or pages < best_pages:
                best_path = scratch_dir / candidate_name
                best_pages = pages
                best_level = level
                best_dropped = dropped
            if pages <= max_pages:
                break
        if best_path is None:
            if (
                cv_fallback_script is not None
                and cv_fallback_script.is_file()
                and cv_fallback_script != cv_script
            ):
                candidate = scratch_dir / "lebenslauf-ersatz.pdf"
                best_pages = _render_fallback_cv(
                    candidate,
                    cv_fallback_script,
                    master,
                    selection,
                    timeout_seconds,
                )
                best_path = candidate
                rendered_layout = CV_LAYOUT_MASTERPROFIL
                warnings.append(
                    "Standardvorlage liesse sich aus dem Masterprofil nicht "
                    "drucken; der Lebenslauf kam aus der Ersatzvorlage "
                    f"{cv_fallback_script.name}."
                )
                for attempt in attempts:
                    warnings.append(f"Versuch der Standardvorlage: {attempt}")
            elif last_error is not None:
                raise last_error
            else:
                raise BlueFadeDataError(
                    "Lebenslauf in keiner Kurzfassung baubar",
                    details="; ".join(attempts) or str(cv_script),
                )
        target = Path(output_dir) / cv_output_name
        if target.exists():
            raise PackWriteError(
                "Ausgabedatei existiert bereits",
                details=f"{target}; vorhandene Dateien werden nie ueberschrieben",
            )
        try:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
            shutil.copy2(best_path, target)
        except OSError as exc:
            raise PackWriteError(
                "Lebenslauf konnte nicht in den Zielordner kopiert werden",
                details=f"{best_path} -> {target}: {exc}",
            ) from exc
    if best_pages > max_pages:
        warnings.append(
            f"Lebenslauf hat {best_pages} Seiten; erwartet werden hoechstens {max_pages}. "
            "Der Master-Profil-Stoff reicht nicht fuer eine gekuerzte Fassung."
        )
    if best_level:
        warnings.append(
            f"Lebenslauf gekuerzt ({LEVEL_LABELS[best_level]}), damit er in "
            f"{max_pages} Seiten passt."
        )
    if best_dropped:
        warnings.append(
            "Nicht gedruckt im Lebenslauf: " + ", ".join(best_dropped)
        )
    return CvRenderOutcome(
        cv_pdf=target,
        layout=rendered_layout,
        pages=best_pages,
        fit_level=best_level,
        warnings=tuple(warnings),
    )


def _render_fallback_cv(
    candidate: Path,
    cv_fallback_script: Path,
    master: CvMasterProfile,
    selection: CvSelection,
    timeout_seconds: float,
) -> int:
    """Rendert den Lebenslauf mit der Ersatzvorlage und zaehlt seine Seiten.

    Args:
        candidate: Zielpfad im Arbeitsordner des Laufs.
        cv_fallback_script: Ersatz-Renderer (unveraenderlich).
        master: Master-Profil als einzige Faktenbasis.
        selection: Gueltige CV-Auswahl.
        timeout_seconds: Zeitlimit des Renderer-Unterprozesses.

    Returns:
        Seitenzahl der gerenderten Datei.

    Raises:
        RendererError: Ersatz-Renderer fehlgeschlagen.
    """
    payload, _ = _cv_payload(master, selection, CV_LAYOUT_MASTERPROFIL, 0)
    render_pdf(
        script=cv_fallback_script,
        payload=payload,
        output_name=candidate.name,
        output_dir=candidate.parent,
        timeout_seconds=timeout_seconds,
    )
    return count_pdf_pages(candidate)


def _cv_payload(
    master: CvMasterProfile, selection: CvSelection, cv_layout: str, level: int
) -> tuple[Mapping[str, Any], tuple[str, ...]]:
    """Baut die Druckdaten des Lebenslaufs fuer eine Stufe der Kurzfassung.

    Args:
        master: Master-Profil als einzige Faktenbasis.
        selection: Gueltige CV-Auswahl (Auswahl und Reihenfolge der Eintraege).
        cv_layout: ``CV_LAYOUT_BLUEFADE`` oder ``CV_LAYOUT_MASTERPROFIL``.
        level: Stufe der Kurzfassung.

    Returns:
        Tuple aus Druckdaten und Titeln der nicht gedruckten Eintraege.

    Raises:
        BlueFadeDataError: Der Master-Stoff passt nicht in BlueFade.
    """
    selected = build_cv_payload(master, selection)
    if cv_layout == CV_LAYOUT_MASTERPROFIL:
        return selected, ()
    build: BlueFadeBuild = build_bluefade_payload(selected, level, master.language.value)
    return build.payload, build.dropped_jobs
