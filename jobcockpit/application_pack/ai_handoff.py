"""Portable review-only handoff. No personal originals or automatic delivery."""
from pathlib import Path
import os
APPROVED_SHA256 = {}
def enabled():
    return os.getenv("JOBCOCKPIT_AI_HANDOFF", "") == "1"
def missing_assets():
    return ("Eigene Vorlagen und Belege separat hinzufuegen",)
def plan_files():
    return ("KI_AUFTRAG.md", "Stellenanzeige_Zusammenfassung.txt")
def write_handoff(pack_dir, job):
    pack_dir = Path(pack_dir)
    prompt = pack_dir / "KI_AUFTRAG.md"
    prompt.write_text(f"# Bewerbungsentwurf – nicht versenden\n\nStelle: {job.title}\nFirma: {job.company}\nURL: {job.url}\n\nPruefe die offizielle Anzeige. Verwende ausschliesslich vom Bewerber bestaetigte Qualifikationen und seine eigenen Vorlagen. Erfinde keine Erfahrungen. Pruefe alle PDFs visuell. Keine E-Mail, kein Portalversand.\n", encoding="utf-8")
    summary = pack_dir / "Stellenanzeige_Zusammenfassung.txt"
    summary.write_text(str(job.job_text or ""), encoding="utf-8")
    return (prompt, summary), ("Eigene Vorlagen erforderlich; kein Versand.",)
