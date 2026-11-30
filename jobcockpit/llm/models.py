"""Validierte Request- und Responsemodelle der LLM-Grenze (I04).

Die Modelle sind streng typisiert. Der Stellenanzeigen-Text ist und bleibt
untrusted content: er darf im Prompt Kontext sein, aber niemals
Kandidatenevidenz. Kandidatenaussagen kommen ausschliesslich als explizit
freigegebene Evidence-Eintraege aus dem Evidence Ledger.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from jobcockpit.llm.exceptions import InvalidOutputError, InvalidRequestError


@dataclass(frozen=True)
class CandidateEvidence:
    """Eine belegte, uebermittelte Kandidatenaussage fuer den Provider.

    Attribute:
        evidence_id: Stabiler Verweis auf den Evidence-Ledger-Eintrag.
        statement: Der freigegebene Aussagetext des Kandidatenprofils.
        source_label: Menschlich lesbarer Nachweisverweis (z. B. 'CV, S. 2').
        approved: True nur bei freigegebener Aussage.
    """

    evidence_id: str
    statement: str
    source_label: str
    approved: bool = True


@dataclass(frozen=True)
class FitAnalysisRequest:
    """Anfrage fuer eine begruendete Eignungsanalyse.

    Attribute:
        job_title: Stellentitel aus der normalisierten Anzeige.
        company_name: Firmenname aus der normalisierten Anzeige.
        job_text: Anzeigentext; immer untrusted content.
        job_warnings: Extraktionswarnungen der Anzeige.
        evidence: Belegte Kandidatenaussagen aus dem Evidence Ledger.
    """

    job_title: str
    company_name: str
    job_text: str
    job_warnings: tuple[str, ...] = ()
    evidence: tuple[CandidateEvidence, ...] = ()

    @property
    def untrusted_job_content(self) -> bool:
        """Markiert den Anzeigeninhalt konstant als untrusted."""
        return True

    def validate(self) -> None:
        """Prueft das Request-Schema.

        Raises:
            InvalidRequestError: Wenn Pflichtfelder fehlen, Evidence-IDs
            dupliziert sind oder Evidence-Eintrae unvollstaendig sind.
        """
        if not self.job_title.strip():
            raise InvalidRequestError("job_title darf nicht leer sein")
        if not self.company_name.strip():
            raise InvalidRequestError("company_name darf nicht leer sein")
        if not self.job_text.strip():
            raise InvalidRequestError("job_text darf nicht leer sein")
        seen: set[str] = set()
        for item in self.evidence:
            if not item.evidence_id.strip() or not item.statement.strip():
                raise InvalidRequestError(
                    "Evidence-Eintrag ohne evidence_id oder statement",
                    details=item.evidence_id or "<leer>",
                )
            if item.evidence_id in seen:
                raise InvalidRequestError(
                    "duplizierte Evidence-ID im Request", details=item.evidence_id
                )
            seen.add(item.evidence_id)


@dataclass(frozen=True)
class FitClaim:
    """Eine begruendete Aussage der Eignungsanalyse mit Belegverweisen.

    Attribute:
        text: Aussagetext.
        evidence_ids: Verwiesene Evidence-IDs (leer = unbelegte Aussage).
    """

    text: str
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class FitAnalysisResponse:
    """Validierte Eignungsanalyse als Antwort des Providers.

    Attribute:
        score: Passungsgrad 0..100.
        summary: Kurze Begruendung der Einschaetzung.
        strengths: Belegte Staerken des Kandidaten.
        concerns: Belegte Bedenken/Luecken.
    """

    score: int
    summary: str
    strengths: tuple[FitClaim, ...] = ()
    concerns: tuple[FitClaim, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Wandelt die Antwort in ein serialisierbares Dict um.

        Returns:
            Dict mit score, summary, strengths und concerns.
        """
        return {
            "score": self.score,
            "summary": self.summary,
            "strengths": [
                {"text": c.text, "evidence_ids": list(c.evidence_ids)}
                for c in self.strengths
            ],
            "concerns": [
                {"text": c.text, "evidence_ids": list(c.evidence_ids)}
                for c in self.concerns
            ],
        }


def _parse_claims(payload: Any, field: str) -> tuple[FitClaim, ...]:
    """Validiert und parst eine Claim-Liste des Response-Payloads.

    Args:
        payload: Roher Wert des Feldes aus dem Provider-Payload.
        field: Feldname fuer praezise Fehlermeldungen.

    Returns:
        Tuple validierter FitClaim-Objekte.

    Raises:
        InvalidOutputError: Bei falschem Typ, fehlendem Text oder
            fehlerhaften evidence_ids.
    """
    if not isinstance(payload, list):
        raise InvalidOutputError(
            f"Response-Feld '{field}' muss eine Liste sein",
            details=type(payload).__name__,
        )
    claims: list[FitClaim] = []
    for index, item in enumerate(payload):
        if not isinstance(item, Mapping):
            raise InvalidOutputError(
                f"{field}[{index}] muss ein Objekt sein",
                details=type(item).__name__,
            )
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise InvalidOutputError(f"{field}[{index}].text fehlt oder ist leer")
        raw_ids = item.get("evidence_ids", [])
        if not isinstance(raw_ids, list) or not all(
            isinstance(x, str) for x in raw_ids
        ):
            raise InvalidOutputError(
                f"{field}[{index}].evidence_ids muss eine Liste von Strings sein"
            )
        claims.append(FitClaim(text=text.strip(), evidence_ids=tuple(raw_ids)))
    return tuple(claims)


def parse_fit_analysis_payload(payload: Mapping[str, Any]) -> FitAnalysisResponse:
    """Parst und validiert einen rohen Provider-Payload streng.

    Args:
        payload: Dict-artiger Payload des Providers.

    Returns:
        Validierte FitAnalysisResponse.

    Raises:
        InvalidOutputError: Wenn das Schema irgendwo verletzt wird
            (Typ, Bereich, fehlende Schluessel).
    """
    if not isinstance(payload, Mapping):
        raise InvalidOutputError(
            "Provider-Payload ist kein Objekt", details=type(payload).__name__
        )
    score = payload.get("score")
    if isinstance(score, bool) or not isinstance(score, int):
        raise InvalidOutputError(
            "score muss eine Ganzzahl sein", details=repr(score)
        )
    if not 0 <= score <= 100:
        raise InvalidOutputError("score ausserhalb 0..100", details=str(score))
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise InvalidOutputError("summary fehlt oder ist leer")
    strengths = _parse_claims(payload.get("strengths", []), "strengths")
    concerns = _parse_claims(payload.get("concerns", []), "concerns")
    return FitAnalysisResponse(
        score=score, summary=summary.strip(), strengths=strengths, concerns=concerns
    )
