"""Sieblauf: hartes Gate zuerst, Fit-Klasse, optionale LLM-Begruendung (T06).

Die Reihenfolge ist absichtlich unveraenderlich:

1. das harte Eignungs-Gate entscheidet ueber Ausschluss,
2. die Fit-Klassifizierung entscheidet ueber Kernmatch, Dehnung oder
   Fernkandidat,
3. ein LLM darf erst danach eine Begruendung liefern.

Das Ergebnis des LLM wird nur als Text weitergereicht. Es kann weder einen
Ausschluss aufheben noch eine Fit-Klasse veraendern. Bei einem Providerfehler
oder einer abgelehnten Antwort laeuft das Sieb ohne Begruendung weiter; der
Grund wird sichtbar protokolliert und nicht verschluckt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Protocol

from jobcockpit.domain.candidate_profile import CandidateProfile, DegreeStatus
from jobcockpit.llm.exceptions import LLMError
from jobcockpit.llm.gateway import FitAnalysisGateway
from jobcockpit.llm.models import CandidateEvidence, FitAnalysisRequest
from jobcockpit.matching.eligibility_gate import (
    EligibilityGate,
    GateDecision,
    GateInput,
    GateRules,
    KnownJobLookup,
)
from jobcockpit.matching.fit_classes import (
    DEFAULT_FIT_RULES,
    FitAssessment,
    FitClass,
    FitRules,
    RequirementKind,
    RequirementStatus,
    classify_fit,
)

__all__ = [
    "ScreeningJob",
    "ScreenedJob",
    "JobScreener",
    "JobLike",
    "missing_mandatory_requirements",
]

_LLM_NOT_ASKED = "nicht angefragt"
_LLM_USED = "genutzt"
_LLM_REJECTED = "abgelehnt"
_LLM_FAILED = "fehlgeschlagen"

#: Ab diesen LLM-Scores gilt die Begruendung als Widerspruch zur eigenen Klasse.
_LLM_CORE_MIN_SCORE = 70
_LLM_LONG_SHOT_MAX_SCORE = 30

_EVIDENCE_SOURCE = "Kandidatenprofil"


class JobLike(Protocol):
    """Mindestform einer Stelle, die das Sieb verarbeiten kann.

    Die Struktur entspricht der normalisierten Stelle aus der Aufnahme, ohne
    dass die Fachschicht die Aufnahmeschicht importieren muss.
    """

    @property
    def title(self) -> str:
        """Stellentitel."""

    @property
    def company(self) -> str:
        """Arbeitgeber."""

    @property
    def location(self) -> Optional[str]:
        """Dienstort oder None."""

    @property
    def url(self) -> str:
        """URL der Anzeige."""

    @property
    def source_name(self) -> str:
        """Name der Quelle."""

    @property
    def retrieved_at(self) -> Optional[datetime]:
        """Abrufzeit der Anzeige oder None."""

    @property
    def job_text(self) -> Optional[str]:
        """Anzeigentext oder None."""

    @property
    def deadline(self) -> Optional[datetime]:
        """Bewerbungsfrist oder None."""


@dataclass(frozen=True)
class ScreeningJob:
    """Eingabe fuer das Sieb, unabhaengig von der Aufnahmeschicht.

    Args:
        company: Arbeitgeber der Stelle.
        title: Stellentitel.
        url: URL der Anzeige, leer wenn unbekannt.
        location: Dienstort, leer wenn unbekannt.
        text: Anzeigentext inklusive Merkmalsliste, leer wenn unbekannt.
        source_name: Quelle der Anzeige, leer wenn unbekannt.
        verified_at: Letzte Live-Pruefung der Anzeige, None wenn nie.
        deadline: Bewerbungsfrist, None wenn unbekannt.
    """

    company: str
    title: str
    url: str = ""
    location: str = ""
    text: str = ""
    source_name: str = ""
    verified_at: Optional[datetime] = None
    deadline: Optional[datetime] = None

    @classmethod
    def from_job(cls, job: JobLike) -> "ScreeningJob":
        """Uebernimmt eine normalisierte Stelle in die Siebform.

        Args:
            job: Stelle, die die Struktur :class:`JobLike` erfuellt.

        Returns:
            ScreeningJob mit denselben fachlichen Feldern.
        """
        return cls(
            company=job.company,
            title=job.title,
            url=job.url or "",
            location=job.location or "",
            text=job.job_text or "",
            source_name=job.source_name or "",
            verified_at=job.retrieved_at,
            deadline=job.deadline,
        )


@dataclass(frozen=True)
class ScreenedJob:
    """Abgeschlossener Siebergebnis fuer eine Stelle.

    Args:
        job: Gepruefte Stelle.
        gate: Entscheidung des harten Gates.
        fit: Fit-Klassifizierung.
        llm_status: Status der optionalen Begruendung.
        llm_summary: Begruendungstext des LLM, leer wenn keine.
        llm_note: Hinweis auf Fehler, Widerspruch oder Grund des Verzichts.
    """

    job: ScreeningJob
    gate: GateDecision
    fit: FitAssessment
    llm_status: str = _LLM_NOT_ASKED
    llm_summary: str = ""
    llm_note: str = ""

    @property
    def excluded(self) -> bool:
        """True, wenn Gate oder fehlende Pflichtanforderung ausschliessen."""
        return not self.gate.passed or self.fit.excluded

    @property
    def exclusion_reason(self) -> str:
        """Ausschlussgrund als Text, leer wenn die Stelle durch ist."""
        gate_reason = self.gate.exclusion_reason
        if gate_reason:
            return gate_reason
        if self.fit.excluded:
            return "; ".join(self.fit.reasons)
        return ""

    @property
    def fit_label(self) -> str:
        """Fit-Klasse als Text, ``Ausschluss`` bei ausgeschlossener Stelle."""
        return self.fit.fit_label

    @property
    def review_flags(self) -> tuple[str, ...]:
        """Pruef-Vermerke aus Gate und Klassifizierung."""
        flags = [f"{flag.topic}: {flag.message}" for flag in self.gate.review_flags]
        if self.llm_note:
            flags.append(f"LLM: {self.llm_note}")
        return tuple(flags)

    def to_dict(self) -> dict[str, object]:
        """Zeigt das Siebergebnis als dict fuer Berichte und Exporte."""
        return {
            "company": self.job.company,
            "title": self.job.title,
            "url": self.job.url,
            "location": self.job.location,
            "source_name": self.job.source_name,
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
            "fit_class": self.fit_label,
            "fit_reasons": list(self.fit.reasons),
            "review_flags": list(self.review_flags),
            "verification": self.gate.verification.status.value
            if self.gate.verification is not None
            else "",
            "route": self.gate.route.route.value if self.gate.route is not None else "",
            "llm_status": self.llm_status,
            "llm_summary": self.llm_summary,
        }


class JobScreener:
    """Siebt Stellen durch Gate, Fit-Klasse und optionale Begruendung.

    Args:
        profile: Kandidatenprofil aus ``data/profile.json``.
        rules: Gate-Regeln, standardmaessig die Daten aus PHASE2.md.
        known_lookup: Adapter auf bereits bekannte Stellen, optional.
        fit_rules: Schwellen der Fit-Klassen, standardmaessig die Defaultwerte.
        gateway: LLM-Grenze fuer die Begruendung, None ohne Begruendung.
        prefer_research: Promotionsnahe Rollen bevorzugen.
    """

    def __init__(
        self,
        profile: CandidateProfile,
        *,
        rules: GateRules | None = None,
        known_lookup: KnownJobLookup | None = None,
        fit_rules: FitRules | None = None,
        gateway: FitAnalysisGateway | None = None,
        prefer_research: bool = False,
    ) -> None:
        """Richtet das Sieb ein; ohne Gateway laeuft es vollstaendig ohne LLM."""
        self._profile = profile
        self._fit_rules = fit_rules or DEFAULT_FIT_RULES
        self._gateway = gateway
        self._prefer_research = prefer_research
        self._gate = EligibilityGate(rules=rules, known_lookup=known_lookup)

    @property
    def profile(self) -> CandidateProfile:
        """Das Kandidatenprofil, gegen das gesiebt wird."""
        return self._profile

    def screen(
        self,
        job: ScreeningJob | JobLike,
        *,
        now: Optional[datetime] = None,
    ) -> ScreenedJob:
        """Siebt eine Stelle.

        Args:
            job: Stelle in Siebform oder normalisierte Stelle.
            now: Referenzzeitpunkt fuer Verifikation und Abschluesse; None
            verwendet die heutige Zeit.

        Returns:
            ScreenedJob mit Gate-Entscheidung, Fit-Klasse und moeglicher
            Begruendung. Die Reihenfolge Gate vor Fit vor LLM ist garantiert.
        """
        screening_job = job if isinstance(job, ScreeningJob) else ScreeningJob.from_job(job)
        decision = self._gate.evaluate(
            GateInput(
                company=screening_job.company,
                title=screening_job.title,
                location=screening_job.location or None,
                url=screening_job.url or None,
                text=screening_job.text,
                source_name=screening_job.source_name or None,
                verified_at=screening_job.verified_at,
                deadline=screening_job.deadline,
                now=now,
            ),
            self._profile,
        )
        if not decision.passed:
            fit = FitAssessment(
                fit_class=None,
                excluded=True,
                reasons=tuple(
                    f"{finding.reason.value}: {finding.message}"
                    for finding in decision.findings
                ),
            )
            return ScreenedJob(job=screening_job, gate=decision, fit=fit)

        fit = classify_fit(
            screening_job.text,
            self._profile,
            region=screening_job.location,
            rules=self._fit_rules,
            prefer_research=self._prefer_research,
        )
        summary, status, note = self._ask_for_justification(screening_job, fit)
        return ScreenedJob(
            job=screening_job,
            gate=decision,
            fit=fit,
            llm_status=status,
            llm_summary=summary,
            llm_note=note,
        )

    def _ask_for_justification(
        self,
        job: ScreeningJob,
        fit: FitAssessment,
    ) -> tuple[str, str, str]:
        """Holt optional eine Begruendung; das Ergebnis bleibt unmassgeblich.

        Args:
            job: Gepruefte Stelle.
            fit: Bereits bestimmte Fit-Klasse.

        Returns:
            Dreier-Tuple aus Begruendungstext, Status und Hinweis. Ein
            Widerspruch des LLM wird nur als Hinweis vermerkt.
        """
        if self._gateway is None or not self._gateway.is_available:
            return "", _LLM_NOT_ASKED, ""
        if fit.excluded:
            return "", _LLM_NOT_ASKED, "keine Begruendung bei Ausschluss"
        if not job.text.strip():
            return "", _LLM_NOT_ASKED, "kein Anzeigentext fuer Begruendung"
        request = FitAnalysisRequest(
            job_title=job.title,
            company_name=job.company,
            job_text=job.text,
            evidence=self._profile_evidence(),
        )
        try:
            response = self._gateway.analyze_fit(request)
        except LLMError as exc:
            return "", _LLM_FAILED, f"{exc.message}"
        conflict = self._conflict_note(fit, response.score)
        return response.summary, _LLM_USED, conflict

    def _profile_evidence(self) -> tuple[CandidateEvidence, ...]:
        """Baut die belegten Kandidatenaussagen fuer die LLM-Anfrage.

        Returns:
            Evidence-Eintraege nur aus dem hinterlegten Kandidatenprofil; das
            LLM erhaelt damit keine erfundenen Aussagen.
        """
        evidence: list[CandidateEvidence] = []
        index = 0
        for degree in self._profile.degrees:
            if degree.status is not DegreeStatus.ABGESCHLOSSEN:
                continue
            index += 1
            evidence.append(
                CandidateEvidence(
                    evidence_id=f"abschluss-{index}",
                    statement=f"Abgeschlossener Abschluss: {degree.name}",
                    source_label=_EVIDENCE_SOURCE,
                )
            )
        for name in self._profile.credentials:
            index += 1
            evidence.append(
                CandidateEvidence(
                    evidence_id=f"nachweis-{index}",
                    statement=f"Vorhandener Nachweis: {name}",
                    source_label=_EVIDENCE_SOURCE,
                )
            )
        for tool in self._profile.tools:
            index += 1
            evidence.append(
                CandidateEvidence(
                    evidence_id=f"werkzeug-{index}",
                    statement=f"Beherrschtes Werkzeug: {tool}",
                    source_label=_EVIDENCE_SOURCE,
                )
            )
        return tuple(evidence)

    @staticmethod
    def _conflict_note(fit: FitAssessment, score: int) -> str:
        """Merkt einen Widerspruch zwischen LLM-Score und eigener Klasse vor.

        Args:
            fit: Eigene, unveraenderliche Fit-Klasse.
            score: Vom LLM gemeldeter Eignungsscore.

        Returns:
            Hinweistext bei Widerspruch, sonst leer. Die Fit-Klasse wird durch
            den Hinweis niemals geaendert.
        """
        if fit.fit_class is FitClass.CORE_MATCH and score < _LLM_LONG_SHOT_MAX_SCORE:
            return (
                f"LLM-Score {score} widerspricht Kernmatch; Klasse bleibt "
                f"{fit.fit_label}"
            )
        if fit.fit_class is FitClass.LONG_SHOT and score >= _LLM_CORE_MIN_SCORE:
            return (
                f"LLM-Score {score} widerspricht Fernkandidat; Klasse bleibt "
                f"{fit.fit_label}"
            )
        return ""


def missing_mandatory_requirements(fit: FitAssessment) -> tuple[str, ...]:
    """Listet die Wortlaut harter Pflichtanforderungen, die dem Profil fehlen.

    Args:
        fit: Fit-Klassifizierung einer Stelle.

    Returns:
        Anforderungswortlaute in Lesereihenfolge.
    """
    return tuple(
        check.text
        for check in fit.requirements
        if check.kind is RequirementKind.MANDATORY
        and check.status is RequirementStatus.MISSING
    )
