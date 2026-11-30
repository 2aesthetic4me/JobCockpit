"""Tagesbericht mit Ziel 6 bis 10 Stellen und hoechstens einer pro Arbeitgeber.

Der Bericht ist eine reine Funktion der Siebergebnisse: keine Datenbank, kein
Netzwerk, kein LLM. Er fuellt das Ziel nie auf. Findet er weniger als die
Untergrenze, sagt er das ausdruecklich. Ausgeschlossene Stellen tauchen im
Bericht nicht auf.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional, Sequence

from jobcockpit.matching.fit_classes import (
    FitClass,
    RequirementCategory,
    RequirementKind,
    RequirementStatus,
)
from jobcockpit.matching.screening import ScreenedJob

__all__ = [
    "ReportEntry",
    "DailyReport",
    "DailyReportBuilder",
    "detect_salary",
]

#: Zielgrenzen des Tagesberichts (PHASE2.md: 6 bis 10 Stellen).
DEFAULT_TARGET_MIN = 6
DEFAULT_TARGET_MAX = 10

#: Hoechstzahl staerkster Belege pro Berichtseintrag.
_MAX_EVIDENCE_ITEMS = 3

#: Gehaltsangaben wie '60.000 EUR', '55.000 - 70.000 €' oder '4.500 brutto'.
_SALARY_RE = re.compile(
    r"(?:(?:gehalt|verg[uü]tung|brutto|netto|entgelt)\s*[:\-]?\s*)?"
    r"(?P<amount>\d{1,3}(?:[.\s]\d{3})*(?:\s*[-–—]\s*\d{1,3}(?:[.\s]\d{3})*)?\s*"
    r"(?:€|eur|euro|franken|chf|gbp|usd))",
    re.IGNORECASE,
)

#: Geschlechts- und Klammersuffixe in Stellentiteln, fuer Titelvergleiche.
_TITLE_NOISE_RE = re.compile(r"[\(\)\[\]/,.\-|]+")

_FIT_RANK: dict[FitClass, int] = {
    FitClass.CORE_MATCH: 0,
    FitClass.STRETCH: 1,
    FitClass.LONG_SHOT: 2,
}


@dataclass(frozen=True)
class ReportEntry:
    """Eine berichtete Stelle mit allen Pflichtangaben aus PHASE2.md.

    Args:
        company: Firmenname.
        title: Exakter Stellentitel.
        location: Ort, leer wenn unbekannt.
        fit_class: Fit-Klasse als Text.
        evidence: Staerkste Belege aus dem Kandidatenprofil.
        requirement: Geforderte Erfahrung oder geforderter Abschluss.
        main_gap: Wichtigste nicht verpflichtende Luecke, leer wenn keine.
        salary: Gehaltsangabe aus der Anzeige, leer wenn nicht bekannt.
        route: Erkannte Bewerbungsroute.
        url: Kanonischer Link zur Anzeige.
        source: Quelle der Anzeige.
    """

    company: str
    title: str
    location: str
    fit_class: str
    evidence: tuple[str, ...]
    requirement: str
    main_gap: str
    salary: str
    route: str
    url: str
    source: str

    def to_dict(self) -> dict[str, object]:
        """Zeigt den Berichtseintrag als dict fuer Exporte."""
        return {
            "company": self.company,
            "title": self.title,
            "location": self.location,
            "fit_class": self.fit_class,
            "evidence": list(self.evidence),
            "requirement": self.requirement,
            "main_gap": self.main_gap,
            "salary": self.salary,
            "route": self.route,
            "url": self.url,
            "source": self.source,
        }

    def to_text(self) -> str:
        """Zeigt den Eintrag als lesbaren Berichtblock in deutscher Sprache."""
        lines = [
            f"{self.company} - {self.title}",
            f"  Ort: {self.location or 'unbekannt'} | Fit: {self.fit_class}",
            f"  Belege: {', '.join(self.evidence) if self.evidence else 'keine'}",
            f"  Gefordert: {self.requirement or 'keine Angabe'}",
            f"  Luecke: {self.main_gap or 'keine wesentliche Luecke'}",
            f"  Gehalt: {self.salary or 'nicht bekannt'}",
            f"  Route: {self.route or 'unbekannt'}",
            f"  Link: {self.url}",
        ]
        return "\n".join(lines)


@dataclass(frozen=True)
class DailyReport:
    """Abgeschlossener Tagesbericht.

    Args:
        report_date: Berichtsdatum als ISO-Text.
        entries: Berichtete Stellen in Ausgabereihenfolge.
        target_min: Untergrenze des Ziels.
        target_max: Obergrenze des Ziels.
        shortfall_note: Ausdruckliche Meldung bei zu wenig Stellen, sonst leer.
    """

    report_date: str
    entries: tuple[ReportEntry, ...]
    target_min: int = DEFAULT_TARGET_MIN
    target_max: int = DEFAULT_TARGET_MAX
    shortfall_note: str = ""

    @property
    def meets_target(self) -> bool:
        """True, wenn die Anzahl der Stellen innerhalb des Ziels liegt."""
        return self.target_min <= len(self.entries) <= self.target_max

    def to_text(self) -> str:
        """Zeigt den Bericht als zusammenhaengenden Text."""
        header = f"Tagesbericht {self.report_date}: {len(self.entries)} Stellen"
        blocks = [entry.to_text() for entry in self.entries]
        if self.shortfall_note:
            blocks.append(self.shortfall_note)
        return "\n\n".join([header, *blocks])


class DailyReportBuilder:
    """Baut den Tagesbericht aus gesiebten Stellen.

    Args:
        target_min: Untergrenze des Ziels, standardmaessig 6.
        target_max: Obergrenze des Ziels, standardmaessig 10.
        allow_second_per_employer: Eine zweite Stelle derselben Firma darf nur
            bei klar anderer und ebenfalls starker Stelle berichten.
    """

    def __init__(
        self,
        target_min: int = DEFAULT_TARGET_MIN,
        target_max: int = DEFAULT_TARGET_MAX,
        *,
        allow_second_per_employer: bool = True,
    ) -> None:
        """Richtet die Zielgrenzen ein; aufgefuet wird niemals."""
        if target_min < 0 or target_max < target_min:
            raise ValueError("DailyReportBuilder requires 0 <= target_min <= target_max")
        self._target_min = target_min
        self._target_max = target_max
        self._allow_second = allow_second_per_employer

    def build(
        self,
        screened: Sequence[ScreenedJob] | Iterable[ScreenedJob],
        *,
        report_date: Optional[date] = None,
    ) -> DailyReport:
        """Stellt den Tagesbericht zusammen.

        Args:
            screened: Siebergebnisse des Tages, beliebige Reihenfolge.
            report_date: Berichtsdatum; None verwendet das heutige Datum.

        Returns:
            DailyReport mit hoechstens ``target_max`` Eintraegen und einer
            ausdruecklichen Meldung, wenn das Ziel nicht erreicht wurde.
        """
        candidates = self._ordered([item for item in screened if not item.excluded])
        entries: list[ReportEntry] = []
        per_company: dict[str, list[str]] = {}
        for item in candidates:
            if len(entries) >= self._target_max:
                break
            entry = self._entry_for(item)
            key = entry.company.casefold()
            titles = per_company.setdefault(key, [])
            if titles and not self._second_allowed(item, titles):
                continue
            titles.append(entry.title)
            entries.append(entry)
        day = report_date or date.today()
        note = ""
        if len(entries) < self._target_min:
            note = (
                f"Ziel von {self._target_min} bis {self._target_max} Stellen nicht "
                f"erreicht: nur {len(entries)} zulaessige Stelle(n) gefunden. Es wird "
                "nicht aufgefuet."
            )
        return DailyReport(
            report_date=day.isoformat(),
            entries=tuple(entries),
            target_min=self._target_min,
            target_max=self._target_max,
            shortfall_note=note,
        )

    def _ordered(self, items: list[ScreenedJob]) -> list[ScreenedJob]:
        """Sortiert Kandidaten deterministisch nach Fit-Klasse und Belegen.

        Args:
            items: Nicht ausgeschlossene Siebergebnisse.

        Returns:
            Sortierte Liste; bei Gleichstand entscheiden Firma und Titel.
        """
        return sorted(
            items,
            key=lambda item: (
                _FIT_RANK.get(item.fit.fit_class, 3)
                if item.fit.fit_class is not None
                else 3,
                -len(item.fit.requirements),
                item.job.company.casefold(),
                item.job.title.casefold(),
            ),
        )

    def _second_allowed(self, item: ScreenedJob, titles: Sequence[str]) -> bool:
        """Prueft, ob eine zweite Stelle derselben Firma berichten darf.

        Args:
            item: Kandidat fuer die zweite Stelle.
            titles: Bereits berichtete Titel derselben Firma.

        Returns:
            True nur bei zweiter, klar anderer und ebenfalls starker Stelle.
        """
        if not self._allow_second:
            return False
        if item.fit.fit_class is not FitClass.CORE_MATCH:
            return False
        return all(
            _title_overlap(existing, item.job.title) < 0.5 for existing in titles
        )

    @staticmethod
    def _entry_for(item: ScreenedJob) -> ReportEntry:
        """Macht aus einem Siebergebnis einen Berichtseintrag.

        Args:
            item: Nicht ausgeschlossenes Siebergebnis.

        Returns:
            ReportEntry mit allen Pflichtangaben.
        """
        signals: list[str] = []
        for check in item.fit.requirements:
            if check.status is not RequirementStatus.MATCHED:
                continue
            if check.evidence and check.evidence not in signals:
                signals.append(check.evidence)
            if len(signals) >= _MAX_EVIDENCE_ITEMS:
                break
        requirements = [
            check.text
            for check in item.fit.requirements
            if check.kind is RequirementKind.MANDATORY
            and check.category
            in (RequirementCategory.DEGREE, RequirementCategory.EXPERIENCE)
        ]
        return ReportEntry(
            company=item.job.company,
            title=item.job.title,
            location=item.job.location,
            fit_class=item.fit_label,
            evidence=tuple(signals),
            requirement="; ".join(requirements),
            main_gap=item.fit.main_gap,
            salary=detect_salary(item.job.text),
            route=item.gate.route.route.value if item.gate.route is not None else "",
            url=item.job.url,
            source=item.job.source_name,
        )


def detect_salary(text: str) -> str:
    """Findet eine Gehaltsangabe im Anzeigentext.

    Args:
        text: Anzeigentext.

    Returns:
        Gefundene Gehaltsangabe ohne vorangestelltes Wort wie 'Gehalt:',
        sonst leer. Es wird nichts ergaenzt.
    """
    if not text.strip():
        return ""
    match = _SALARY_RE.search(text)
    if match is None:
        return ""
    amount = match.group("amount") or match.group(0)
    return " ".join(amount.split())


def _title_overlap(first: str, second: str) -> float:
    """Misst die Wortueberschneidung zweier Stellentitel.

    Args:
        first: Erster Titel.
        second: Zweiter Titel.

    Returns:
        Anteil gemeinsamer Wörter zwischen 0 und 1.
    """
    first_words = set(_title_words(first))
    second_words = set(_title_words(second))
    if not first_words or not second_words:
        return 0.0
    return len(first_words & second_words) / max(len(first_words), len(second_words))


def _title_words(title: str) -> list[str]:
    """Zerlegt einen Stellentitel in vergleichbare Woerter."""
    cleaned = _TITLE_NOISE_RE.sub(" ", title).casefold()
    return [word for word in cleaned.split() if len(word) > 2]
