"""Atomare, kollisionsfreie Erzeugung lokaler Bewerbungsordner (I04).

Ablauf: Alle Dateien werden in ein Temp-Verzeichnis geschrieben, das erst am
Ende per os.replace atomar auf den endgültigen, dateisystemsicheren und
kollisionsfreien Namen gehoben wird. Bestehende Ordner und damit manuell
bearbeitete Dateien werden niemals überschrieben; ein erneuter Lauf erzeugt
einen neuen Ordner mit Suffix. Schreibfehler werfen PackWriteError und der
Temp-Stand wird rückstandslos entfernt.

Ordnerinhalt gemäss Produktanforderungen: job.json, job_source.* (falls
Rohquelle vorhanden), job_summary.md, fit_analysis.md, checkliste.md,
Stellenanzeige.url und felder.json. Anschreiben.pdf, Lebenslauf.pdf und
Zusatzunterlagen ergaenzt T11 (``documents.generate_application_documents``)
im selben Ordner; diese Dateien werden hier nie ueberschrieben. Unbelegte
Kandidatenaussagen in der Eignungsanalyse werden gegen den Evidence Ledger
geprueft und sichtbar markiert.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from jobcockpit.application_pack.evidence import EvidenceLedger
from jobcockpit.application_pack.ai_handoff import write_handoff
from jobcockpit.application_pack.exceptions import PackWriteError
from jobcockpit.application_pack.form_fields import FormFields, fields_json_text
from jobcockpit.domain.job_detail import JobDetail
from jobcockpit.ingestion.normalization import NormalizedJob
from jobcockpit.ingestion.raw_source import RawSource, SourceKind
from jobcockpit.llm.models import FitAnalysisResponse, FitClaim

# Maximale Ordnername-Laenge vor dem Kollisionssuffix (Windows-kompatibel).
_MAX_NAME_LENGTH = 72
# Harte Obergrenze fuer Kollisionsversuche pro Lauf.
_MAX_ATTEMPTS = 50

# Dateisystemsichere Ordnernamen: nur Kleinbuchstaben, Ziffern, Bindestrich.
_SAFE_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_SOURCE_SUFFIX: dict[SourceKind, str] = {
    SourceKind.MANUAL: ".json",
    SourceKind.HTML_FILE: ".html",
    SourceKind.JSON_FILE: ".json",
}


def _slug(value: str) -> str:
    """Erzeugt einen dateisystemsicheren Slug aus freiem Text.

    Args:
        value: Beliebiger Text (Firmenname, Titel).

    Returns:
        Lowercase-Slug aus [a-z0-9-]; leerer Input ergibt 'stelle'.
    """
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug or "stelle"


@dataclass(frozen=True)
class ApplicationPackResult:
    """Ergebnis eines erfolgreichen Bewerbungsordner-Laufs.

    Attribute:
        pack_dir: Endgueltiger Ordnerpfad.
        files: Geschriebene Dateien (relativ nicht garantiert, absolut).
        warnings: Markierungen unbelegter Aussagen und Quellenwarnungen.
    """

    pack_dir: Path
    files: tuple[Path, ...]
    warnings: tuple[str, ...]


class ApplicationPackService:
    """Erzeugt Bewerbungsordner unter einem konfigurierten Ausgabeverzeichnis."""

    def __init__(self, output_root: Path) -> None:
        """Initialisiert den Service.

        Args:
            output_root: Basisverzeichnis fuer Bewerbungsordner.
        """
        self._output_root = output_root

    @staticmethod
    def _base_name(job: NormalizedJob) -> str:
        """Bildet den Basis-Ordnernamen eines Bewerbungsordners.

        Args:
            job: normalisiertes Jobangebot.

        Returns:
            gekuerzter Basisname ohne Kollisionsnummer; die Nummer haengt
            ``create_pack`` bzw. ``plan_pack`` erst bei einem Konflikt an.
        """
        base = f"{_slug(job.company)}-{_slug(job.title)}-{job.fingerprint[:8]}"
        return base[:_MAX_NAME_LENGTH].rstrip("-")

    def plan_pack(self, job: NormalizedJob) -> Path:
        """Sagt den Zielordner des naechsten Laufs voraus, ohne zu schreiben.

        Args:
            job: normalisiertes Jobangebot.

        Returns:
            Pfad des Ordners, den ``create_pack`` anlegen wuerde - inklusive
            der Nummer, die einen Bestandsordner erhalten laesst. Das
            Detailfenster zeigt genau diesen Pfad in seiner Vorschau, damit
            Vorschau und spaeteres Anlegen identisch bleiben.
        """
        base = self._base_name(job)
        root = self._output_root
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            name = base if attempt == 1 else f"{base}-{attempt}"
            if not _SAFE_NAME_RE.match(name):
                name = f"{name.strip('-')}-stelle".strip("-")
            candidate = root / name
            if not candidate.exists():
                return candidate
        return root / base

    def create_pack(
        self,
        job: NormalizedJob,
        ledger: EvidenceLedger,
        raw_source: RawSource | None = None,
        fit: FitAnalysisResponse | None = None,
        detail: JobDetail | None = None,
        form_fields: FormFields | None = None,
    ) -> ApplicationPackResult:
        """Erzeugt einen vollstaendigen Bewerbungsordner atomar und kollisionsfrei.

        Args:
            job: Normalisiertes Jobangebot (I03).
            ledger: Evidence Ledger des Kandidaten.
            raw_source: Optionale unveraenderte Rohquelle fuer job_source.*.
            fit: Optionale validierte Eignungsanalyse; None laeuft ohne LLM.
            detail: Optionales Stellendetail (T12) fuer job.json und die
                Pruefliste; None laeuft ohne Detail.
            form_fields: Optionale Personalkonfiguration fuer felder.json;
                None fuellt alle Felder leer und markiert sie als fehlend.

        Returns:
            ApplicationPackResult mit Ordner, Dateien und Warnungen.

        Raises:
            PackWriteError: Bei Schreibfehlern (Temp-Stand wird entfernt) oder
                wenn die Kollisionsgrenze ueberschritten wird.
        """
        base = self._base_name(job)
        root = self._output_root
        if root.exists() and not root.is_dir():
            # Vor Windows wandelt mkdir eine Datei-Wurzel sonst in
            # FileExistsError um und der Lauf laeuft 50 sinnlose Runden.
            raise PackWriteError(
                "Ausgabewurzel ist kein Verzeichnis",
                details=f"{root}: eine Datei blockiert den Ausgabepfad",
            )
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            name = base if attempt == 1 else f"{base}-{attempt}"
            if not _SAFE_NAME_RE.match(name):
                name = f"{name.strip('-')}-stelle".strip("-")
            final = root / name
            temp = root / f"{name}.tmp-{uuid4().hex[:8]}"
            try:
                temp.mkdir(parents=True)
                files, warnings = self._write_files(
                    temp, job, ledger, raw_source, fit, detail, form_fields
                )
                if final.exists():
                    raise FileExistsError(str(final))
                os.replace(temp, final)
            except FileExistsError:
                shutil.rmtree(temp, ignore_errors=True)
                continue
            except OSError as exc:
                shutil.rmtree(temp, ignore_errors=True)
                raise PackWriteError(
                    "Bewerbungsordner konnte nicht geschrieben werden",
                    details=f"{temp}: {exc}",
                ) from exc
            relocated = tuple(final / f.relative_to(temp) for f in files)
            return ApplicationPackResult(
                pack_dir=final, files=relocated, warnings=warnings
            )
        raise PackWriteError(
            "zu viele Namenskonflikte in Folge",
            details=f"{base} ({_MAX_ATTEMPTS} Versuche)",
        )

    def _write_files(
        self,
        temp: Path,
        job: NormalizedJob,
        ledger: EvidenceLedger,
        raw_source: RawSource | None,
        fit: FitAnalysisResponse | None,
        detail: JobDetail | None = None,
        form_fields: FormFields | None = None,
    ) -> tuple[tuple[Path, ...], tuple[str, ...]]:
        """Schreibt alle Ordnerdateien ins Temp-Verzeichnis.

        Args:
            temp: Temp-Verzeichnis.
            job: Normalisiertes Jobangebot.
            ledger: Evidence Ledger fuer die Nachweispruefung.
            raw_source: Optionale Rohquelle.
            fit: Optionale Eignungsanalyse.
            detail: Optionales Stellendetail (T12).
            form_fields: Optionale Personalkonfiguration (T12).

        Returns:
            Tuple (geschriebene Dateien, Warnungen).

        Raises:
            OSError: Bei Schreibfehlern; create_pack faengt den Fehler,
                entfernt den Temp-Stand und meldet PackWriteError.
        """
        warnings: list[str] = []
        files: list[Path] = []

        def write(name: str, content: str) -> None:
            """Legt eine Packdatei im Temp-Ordner ab und merkt sie sich.

            Args:
                name: Dateiname innerhalb des Bewerbungsordners.
                content: Textinhalt der Datei (UTF-8).

            Raises:
                OSError: Bei Schreibfehlern; bewusst nicht umgewandelt.
            """
            # OSError wird bewusst NICHT umgewandelt: nur ein bis create_pack
            # durchgereichter Fehler loest dort den Temp-Raum auf.
            path = temp / name
            path.write_text(content, encoding="utf-8")
            files.append(path)

        write("job.json", self._job_json(job, raw_source, detail))
        if raw_source is not None:
            suffix = _SOURCE_SUFFIX[raw_source.kind]
            write(f"job_source{suffix}", raw_source.content)
        else:
            warnings.append("keine Rohquelle verfuegbar; job_source.* fehlt")
        write("job_summary.md", self._job_summary_md(job))
        fit_text, fit_warnings = self._fit_analysis_md(fit, ledger)
        warnings.extend(fit_warnings)
        write("fit_analysis.md", fit_text)
        if job.url:
            write("Stellenanzeige.url", self._internet_shortcut(job.url))
        else:
            warnings.append("keine Anzeige-URL gespeichert; Stellenanzeige.url fehlt")
        if form_fields is None:
            warnings.append(
                "keine Personalkonfiguration geladen; felder.json ist leer"
            )
        write(
            "felder.json",
            fields_json_text(
                form_fields,
                route=detail.route if detail is not None else "",
                url=job.url,
                deadline=detail.deadline if detail is not None else "",
            ),
        )
        write("checkliste.md", self._checklist_md(job, detail))
        from jobcockpit.application_pack.ai_handoff import enabled as ai_handoff_enabled
        if ai_handoff_enabled():
            ai_files, ai_warnings = write_handoff(temp, job)
            files.extend(ai_files)
            warnings.extend(ai_warnings)
        return tuple(files), tuple(warnings)

    @staticmethod
    def _job_json(
        job: NormalizedJob,
        raw_source: RawSource | None,
        detail: JobDetail | None = None,
    ) -> str:
        """Serialisiert normalisierte Daten plus Rohquellen- und Detail-Nachweis.

        Args:
            job: Normalisiertes Jobangebot.
            raw_source: Optionale Rohquelle.
            detail: Optionales Stellendetail (T12); getrennt von den
                normalisierten Rohdaten, damit die Herkunft nachvollziehbar
                bleibt.

        Returns:
            JSON-Text mit sortierten Schluesseln.
        """
        payload: dict[str, Any] = {"job": job.to_dict()}
        if detail is not None:
            payload["detail"] = detail.to_dict()
        if raw_source is not None:
            payload["raw_source"] = {
                "kind": raw_source.kind.value,
                "url": raw_source.url,
                "provider": raw_source.provider,
                "retrieved_at": raw_source.retrieved_at.isoformat(),
                "fingerprint": raw_source.fingerprint,
                "encoding": raw_source.encoding,
                "file_path": raw_source.file_path,
            }
        return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)

    @staticmethod
    def _job_summary_md(job: NormalizedJob) -> str:
        """Erzeugt die belegte Zusammenfassung mit Unsicherheiten.

        Args:
            job: Normalisiertes Jobangebot.

        Returns:
            Markdown-Text.
        """
        lines = [
            f"# {job.title}",
            "",
            f"- Firma: {job.company}",
            f"- Standort: {job.location or 'nicht angegeben'}",
            f"- Bewerbungsfrist: "
            f"{job.deadline.date().isoformat() if job.deadline else 'nicht angegeben'}",
            f"- URL: {job.url or 'nicht angegeben'}",
            f"- Quelle: {job.source_name} (abgerufen "
            f"{job.retrieved_at.isoformat() if job.retrieved_at else 'unbekannt'})",
            f"- Fingerprint (SHA-256): {job.fingerprint}",
            "",
            "## Unsicherheiten",
            "",
        ]
        unknown = [
            name
            for name, value in (
                ("location", job.location),
                ("deadline", job.deadline),
                ("external_job_id", job.external_job_id),
            )
            if not value
        ]
        for name in unknown:
            lines.append(f"- {name}: nicht angegeben (nicht erfunden)")
        if job.warnings:
            lines.append("")
            lines.append("## Extraktionswarnungen")
            lines.append("")
            lines.extend(f"- {warning}" for warning in job.warnings)
        if job.job_text:
            lines.extend(["", "## Anzeigentext (untrusted)", ""])
            lines.append(job.job_text)
        return "\n".join(lines) + "\n"

    @staticmethod
    def _fit_analysis_md(
        fit: FitAnalysisResponse | None, ledger: EvidenceLedger
    ) -> tuple[str, tuple[str, ...]]:
        """Erzeugt die Eignungsanalyse mit sichtbarer Nachweispruefung.

        Args:
            fit: Validierte Analyse oder None (Kern laeuft ohne LLM).
            ledger: Evidence Ledger fuer die Pruefung jedes Claim-Belegs.

        Returns:
            Tuple aus Markdown-Text und Warnungen zu unbelegten Aussagen.
        """
        if fit is None:
            return (
                "# Eignungsanalyse\n\n"
                "Keine Eignungsanalyse erstellt: der Kern laeuft ohne LLM.\n",
                (),
            )
        warnings: list[str] = []
        lines = [
            "# Eignungsanalyse",
            "",
            f"- Score: {fit.score}/100",
            f"- Provider-Aussage: {fit.summary}",
            "",
            "## Staerken",
            "",
        ]
        if fit.strengths:
            for claim in fit.strengths:
                marker, warning = _claim_marker(claim, ledger)
                lines.append(f"- {claim.text} {marker}")
                if warning:
                    warnings.append(warning)
        else:
            lines.append("- (keine)")
        lines.extend(["", "## Bedenken", ""])
        if fit.concerns:
            for claim in fit.concerns:
                marker, warning = _claim_marker(claim, ledger)
                lines.append(f"- {claim.text} {marker}")
                if warning:
                    warnings.append(warning)
        else:
            lines.append("- (keine)")
        lines.extend(
            [
                "",
                "Nachweispruefung: Aussagen ohne freigegebenen Ledger-Beleg sind",
                "mit UNBELEGT bzw. NICHT FREIGEGEBEN markiert.",
                "",
            ]
        )
        return "\n".join(lines), tuple(warnings)

    @staticmethod
    def _internet_shortcut(url: str) -> str:
        """Erzeugt eine Windows-Verknuepfungsdatei fuer die Anzeige-URL.

        Args:
            url: exakte Anzeige-URL der Stelle.

        Returns:
            Ini-Text fuer ``Stellenanzeige.url``.
        """
        return f"[InternetShortcut]{os.linesep}URL={url.strip()}{os.linesep}"

    @staticmethod
    def _checklist_md(job: NormalizedJob, detail: JobDetail | None) -> str:
        """Erzeugt die manuelle Pruef- und Versandliste.

        Args:
            job: Normalisiertes Jobangebot.
            detail: Optionales Stellendetail mit Route, Frist und Luecken.

        Returns:
            Markdown-Checkliste; der Versand bleibt immer manuell.
        """
        deadline = detail.deadline if detail is not None and detail.deadline else (
            job.deadline.date().isoformat() if job.deadline else "nicht angegeben"
        )
        route = detail.route if detail is not None else ""
        gaps = detail.gaps if detail is not None else ()
        lines = [
            "# Prüf- und Versandliste",
            "",
            "Diese Liste ist bewusst manuell abzuarbeiten; JobCockpit",
            "versendet niemals automatisch und fuellt keine Formulare aus.",
            "",
            f"- [ ] Stellentitel und Firma gegen {job.url or 'Quelle'} pruefen",
            f"- [ ] Bewerbungsfrist beachten: {deadline}",
            f"- [ ] Bewerbungsweg pruefen: {route or 'nicht erkannt'}",
            "- [ ] job_summary.md auf Plausibilitaet pruefen",
            "- [ ] fit_analysis.md: markierte Aussagen klaeren",
            "- [ ] felder.json-Werte gegen die Personalkonfiguration pruefen",
            "- [ ] Anschreiben.pdf und Lebenslauf.pdf vorhanden und aktuell",
            "- [ ] Zusatzunterlagen (Zertifikate) vollzaehlig im Ordner",
            "- [ ] Vollstaendigkeit pruefen und Versand selbst ausloesen",
        ]
        if gaps:
            lines.extend(["", "## Offene Anforderungsuecken", ""])
            lines.extend(f"- [ ] klaeren: {gap.text}" for gap in gaps)
        if detail is not None and detail.contact:
            lines.extend(["", "## Ansprechpartner", "", detail.contact])
        return "\n".join(lines) + "\n"


def _claim_marker(claim: FitClaim, ledger: EvidenceLedger) -> tuple[str, str | None]:
    """Prueft einen Claim gegen den Ledger und erzeugt Marker plus Warnung.

    Args:
        claim: Aussage der Eignungsanalyse.
        ledger: Evidence Ledger.

    Returns:
        Tuple (Marker-Text, Warnung oder None).
    """
    if not claim.evidence_ids:
        return (
            "**[UNBELEGT: kein Nachweis referenziert]**",
            f"unbelegte Aussage ohne Referenz: {claim.text}",
        )
    problems: list[str] = []
    ok: list[str] = []
    for evidence_id in claim.evidence_ids:
        entry = ledger.get(evidence_id)
        if entry is None:
            problems.append(f"Nachweis unbekannt: {evidence_id}")
        elif not entry.approved:
            problems.append(f"Nachweis nicht freigegeben: {evidence_id}")
        else:
            ok.append(evidence_id)
    if problems:
        return (
            f"**[UNBELEGT: {'; '.join(problems)}]**",
            f"unbelegte Aussage: {claim.text} ({'; '.join(problems)})",
        )
    return (f"[Nachweis: {', '.join(ok)}]", None)
