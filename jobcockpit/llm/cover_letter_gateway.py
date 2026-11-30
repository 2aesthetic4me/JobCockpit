"""LLM-Gateway fuer den Anschreiben-Entwurf und die Lebenslauf-Auswahl (T57).

Der Gateway haelt die LLM-Grenze fuer die Aufgabe ``cover_letter`` ein: Die
fremde Stellenanzeige liegt ausschliesslich im untrusted-Bereich der
Nachricht, aus dem Masterprofil reisen nur die vier Belegabschnitte
(experience, education, competencies, tools) durch das PrivacyGate - der
Profilblock mit Name, Anschrift, Telefon, E-Mail und Geburtsdatum bleibt
vollstaendig zurueck. Die Antwort wird gegen die harten Regeln aus
``application_pack`` validiert (Anschreiben-Schema, Belegreferenzen,
Erfindungsverdacht ueber ``verify_cover_letter``, Auswahlgrenzen). Erfindet
das Modell, folgt genau eine Reparaturrunde mit den konkreten Verletzungen;
danach bricht der Lauf mit allen Gruenden ab. Jeder Lauf steht in
``llm_runs``, jede Sendung im Audit-Log.

Das Anschreibendatum setzt der Gateway immer selbst auf den heutigen Tag;
das Modell darf nie ein Datum erfinden.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from jobcockpit.application_pack.cover_letter import (
    CoverLetterDraft,
    parse_cover_letter_payload,
)
from jobcockpit.application_pack.cv_selection import (
    CvSelection,
    parse_cv_selection,
)
from jobcockpit.application_pack.exceptions import (
    ApplicationPackError,
    ClaimVerificationError,
    CoverLetterSchemaError,
    CvSelectionError,
)
from jobcockpit.application_pack.evidence_rules import verify_cover_letter
from jobcockpit.application_pack.master_profile import CvMasterProfile

from jobcockpit.llm.exceptions import (
    InvalidOutputError,
    LLMError,
    PrivacyGateError,
    ProviderUnavailableError,
)
from jobcockpit.llm.gateway import LlmRunRecord, LlmRunRecorderProtocol
from jobcockpit.llm.privacy import (
    PreparedPrivacyRequest,
    PrivacyGate,
    TaskPrivacyPolicy,
)
from jobcockpit.llm.profile_settings import COVER_LETTER_TASK
from jobcockpit.llm.providers import (
    JsonCompletionProviderProtocol,
    estimate_tokens,
    wrap_untrusted_job_text,
)

#: Version des Systemprompts; neue Promptfassung braucht neue Version und
#: neue Datei (``prompts/cover_letter_v<n>.txt``).
COVER_LETTER_PROMPT_VERSION = "cover-letter-v1"
COVER_LETTER_PROMPT_FILE = "cover_letter_v1.txt"

#: Fachliche Absatzgrenzen des Entwurfs (das Schema erlaubt 1-6, die Aufgabe
#: verlangt inhaltlich 3-6 Absaetze).
MIN_PARAGRAPHS = 3
MAX_PARAGRAPHS = 6

#: Master-Abschnitte, die als Belege durch das PrivacyGate reisen. Der
#: Profilblock (Name, Kontakt, Geburtsdatum) bleibt immer zurueck.
EVIDENCE_SECTIONS: tuple[str, ...] = (
    "experience",
    "education",
    "competencies",
    "tools",
)

#: Erlaubte Beleggrammatik im Entwurf (master:profile ist bewusst verboten,
#: weil der Profilblock nie an das LLM geht).
_EVIDENCE_REF_RE = re.compile(
    r"\Amaster:(experience|education|competencies|tools):\d+\Z"
)

#: Sprachwortzaehlung fuer die Anzeigesprache. Die Listen sind bewusst klein:
#: Sie erkennen die Anzeigesprache zuverlaessig und entscheiden im Zweifel
#: auf Deutsch, weil die Masterprofile deutsch gepflegt sind.
_GERMAN_MARKERS = frozenset(
    {
        "die", "der", "das", "und", "sie", "wir", "mit", "fuer", "ihre",
        "ihnen", "als", "auch", "eine", "ihr", "bei", "sind", "werden",
        "haben", "nach", "oder", "aber", "nicht", "auf", "im", "den",
        "ihrer", "ueber", "sehr", "mehr", "wenn", "dann", "dich",
    }
)
_ENGLISH_MARKERS = frozenset(
    {
        "the", "and", "you", "we", "with", "for", "your", "as", "are",
        "will", "have", "this", "that", "from", "they", "our", "can",
        "who", "job", "work", "team", "years", "about", "their", "been",
    }
)

#: Felder, die diese Aufgabe das Gate passieren duerfen (Allow-Liste).
COVER_LETTER_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "job_title",
        "company_name",
        "job_location",
        "job_text",
        "language",
        "master_experience",
        "master_education",
        "master_competencies",
        "master_tools",
    }
)

#: Policy dieser Aufgabe; standardmaessig aus und immer mit Vorschau.
COVER_LETTER_POLICY = TaskPrivacyPolicy(
    task=COVER_LETTER_TASK,
    allowed_fields=COVER_LETTER_ALLOWED_FIELDS,
    enabled=False,
    preview_required=True,
)


def load_cover_letter_prompt(
    prompt_dir: Optional[Path] = None,
) -> tuple[str, str]:
    """Laedt den versionierten Systemprompt fuer den Anschreiben-Entwurf.

    Args:
        prompt_dir: Optionaler Promptordner (fuer Tests). Standard ist der
            Ordner ``prompts`` neben diesem Modul.

    Returns:
        Tuple aus Versionskennung und Prompttext.

    Raises:
        PrivacyGateError: Promptdatei fehlt im Ordner.
    """
    directory = (
        prompt_dir
        if prompt_dir is not None
        else Path(__file__).parent / "prompts"
    )
    path = directory / COVER_LETTER_PROMPT_FILE
    if not path.is_file():
        raise PrivacyGateError(
            "Anschreiben-Prompt fehlt", details=str(path)
        )
    return COVER_LETTER_PROMPT_VERSION, path.read_text(encoding="utf-8")


def detect_job_language(job_text: str) -> str:
    """Bestimmt die Sprache der Stellenanzeige ('de' oder 'en').

    Zaehlt typische Funktionswoerter beider Sprachen; bei mehr englischen
    als deutschen Markern gilt die Anzeige als englisch, sonst deutsch.

    Args:
        job_text: Vollstaendiger Ausschreibungstext.

    Returns:
        'de' oder 'en'.
    """
    words = [
        word
        for word in "".join(
            char if char.isalnum() else " " for char in job_text.lower()
        ).split()
    ]
    german = sum(1 for word in words if word in _GERMAN_MARKERS)
    english = sum(1 for word in words if word in _ENGLISH_MARKERS)
    return "en" if english > german else "de"


@dataclass(frozen=True)
class CoverLetterLlmRequest:
    """Nachrichteninhalt des Anschreiben-Entwurfs (datenschutzgeprueft).

    Attributes:
        job_title: Stellenbezeichnung aus der Bewerbung.
        company_name: Firma der Bewerbung.
        job_location: Einsatzort, leer wenn unbekannt.
        job_text: Vollstaendiger gesicherter Ausschreibungstext (untrusted).
        language: Zielsprache des Entwurfs ('de' oder 'en').
        master_experience: Berufserlebnis-Belege des Masterprofils.
        master_education: Ausbildungs-Belege des Masterprofils.
        master_competencies: Kompetenz-Belege des Masterprofils.
        master_tools: Tool-Belege des Masterprofils.
    """

    job_title: str
    company_name: str
    job_location: str
    job_text: str
    language: str
    master_experience: list[Any]
    master_education: list[Any]
    master_competencies: list[Any]
    master_tools: list[Any]

    def to_fields(self) -> dict[str, Any]:
        """Liefert das Feld-Mapping fuer das Datenschutz-Gate.

        Returns:
            Mapping der erlaubten Feldnamen auf ihre Werte; der Profilblock
            des Masterprofils fehlt immer.
        """
        return {
            "job_title": self.job_title,
            "company_name": self.company_name,
            "job_location": self.job_location,
            "job_text": self.job_text,
            "language": self.language,
            "master_experience": self.master_experience,
            "master_education": self.master_education,
            "master_competencies": self.master_competencies,
            "master_tools": self.master_tools,
        }


@dataclass(frozen=True)
class CoverLetterLlmResult:
    """Gepruefter Anschreiben-Entwurf samt Lebenslauf-Auswahl.

    Attributes:
        draft: Gepruefter Anschreiben-Entwurf (Datum durch Gateway gesetzt).
        selection: Lebenslauf-Auswahl mit geprueften Indizes.
        language: Zielsprache des Entwurfs ('de' oder 'en').
        attempts: Zahl der LLM-Versuche (1 ohne Reparatur).
        repaired: True, wenn eine Reparaturrunde noetig war.
        prompt_version: Version des verwendeten Systemprompts.
        model_name: Modellname des Laufs.
        provider_name: Providername des Laufs.
    """

    draft: CoverLetterDraft
    selection: CvSelection
    language: str
    attempts: int
    repaired: bool
    prompt_version: str
    model_name: str
    provider_name: str


class CoverLetterGateway:
    """Erzeugt den Anschreiben-Entwurf und die Lebenslauf-Auswahl per LLM.

    Der Gateway prueft jede Sendung durch das PrivacyGate, dann die Antwort
    gegen Anschreiben-Schema, Beleggrammatik, ``verify_cover_letter`` und
    Auswahlgrenzen. Bei einer Verletzung folgt genau eine Reparaturrunde,
    deren Nachricht die konkreten Gruende enthaelt; danach bricht der Lauf
    mit allen Gruenden ab. Jeder Lauf wird in ``llm_runs`` festgehalten.

    Raises:
        PrivacyGateError: Promptdatei fehlt im Promptordner.
    """

    def __init__(
        self,
        provider: JsonCompletionProviderProtocol,
        *,
        privacy_gate: Optional[PrivacyGate] = None,
        run_recorder: Optional[LlmRunRecorderProtocol] = None,
        prompt_dir: Optional[Path] = None,
        letter_date: Optional[date] = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        """Initialisiert den Gateway.

        Args:
            provider: JSONfaehiger Provider (OpenAI-kompatibel oder CLI).
            privacy_gate: Datenschutz-Gate; es registriert die Policy dieser
                Aufgabe, wenn noch keine eingetragen ist.
            run_recorder: Haelt jeden Lauf in ``llm_runs`` fest.
            prompt_dir: Optionaler Promptordner (fuer Tests).
            letter_date: Anschreibendatum; Standard ist der heutige Tag.
            timeout_seconds: Zeitbudget pro LLM-Versuch.

        Raises:
            ValueError: Zeitbudget ist nicht positiv.
            PrivacyGateError: Promptdatei fehlt.
        """
        if timeout_seconds <= 0:
            raise ValueError("Zeitbudget muss positiv sein")
        self._provider = provider
        self._privacy_gate = privacy_gate
        self._run_recorder = run_recorder
        self._letter_date = letter_date
        self._timeout_seconds = timeout_seconds
        self._prompt_version, self._system_prompt = load_cover_letter_prompt(
            prompt_dir
        )
        if privacy_gate is not None and not privacy_gate.has_policy(
            COVER_LETTER_TASK
        ):
            # Nur wenn noch keine Policy eingetragen ist: die Freigabe einer
            # Aufgabe lebt in ihrer Policy, eine erneute Registrierung
            # wuerde eine vom Profil gesetzte Freigabe loeschen.
            privacy_gate.register_policy(COVER_LETTER_POLICY)

    @property
    def provider_name(self) -> str:
        """Name des Providers fuer Protokoll- und Log-Eintraege."""
        return self._provider.provider_name

    def generate(
        self,
        *,
        job_title: str,
        company_name: str,
        job_text: str,
        master: CvMasterProfile,
        job_location: str = "",
        application_id: Optional[int] = None,
    ) -> CoverLetterLlmResult:
        """Erzeugt Entwurf und Auswahl; bricht bei Erfinden nach Reparatur ab.

        Args:
            job_title: Stellenbezeichnung der Bewerbung.
            company_name: Firma der Bewerbung.
            job_text: Vollstaendiger gesicherter Ausschreibungstext.
            master: Masterprofil, aus dem nur die Belegabschnitte reisen.
            job_location: Einsatzort, leer wenn unbekannt.
            application_id: Bewerbung fuer den ``llm_runs``-Nachweis.

        Returns:
            Gepruefter :class:`CoverLetterLlmResult`.

        Raises:
            ValueError: Pflichtangaben (Stelle, Firma, Text) fehlen.
            PrivacyGateError: Gate blockiert die Sendung (Policy aus, Feld
                verboten oder nicht auf der Allow-Liste).
            InvalidOutputError: Antwort verletzt Schema oder Belegregeln
                auch nach der Reparatur; die Details nennen alle Gruende.
            LLMTimeoutError: Zeitbudget eines Versuchs abgelaufen.
            ProviderUnavailableError: Provider nicht erreichbar.
        """
        if not job_title.strip():
            raise ValueError("Stellenbezeichnung fehlt")
        if not company_name.strip():
            raise ValueError("Firmenname fehlt")
        if not job_text.strip():
            raise ValueError("Ausschreibungstext fehlt")
        request = self._build_request(
            job_title=job_title,
            company_name=company_name,
            job_text=job_text,
            job_location=job_location,
            master=master,
        )
        started = datetime.now(timezone.utc)
        started_monotonic = time.monotonic()
        try:
            result = self._run_provider(request, master)
        except LLMError as exc:
            self._record_run(
                request,
                started=started,
                duration_seconds=time.monotonic() - started_monotonic,
                success=False,
                output_json=None,
                error_message=(
                    exc.message if exc.details is None
                    else f"{exc.message} ({exc.details})"
                ),
                application_id=application_id,
            )
            raise
        self._record_run(
            request,
            started=started,
            duration_seconds=time.monotonic() - started_monotonic,
            success=True,
            output_json=json.dumps(
                {
                    "cover_letter": {
                        "recipient_lines": list(result.draft.recipient_lines),
                        "date": result.draft.date,
                        "subject": result.draft.subject,
                        "greeting": result.draft.greeting,
                        "paragraphs": [
                            {
                                "text": paragraph.text,
                                "evidence_refs": list(
                                    paragraph.evidence_refs
                                ),
                            }
                            for paragraph in result.draft.paragraphs
                        ],
                        "closing": result.draft.closing,
                    },
                    "cv_selection": {
                        "language": result.selection.language.value,
                        "experience_order": list(
                            result.selection.experience_order
                        ),
                        "education_order": list(
                            result.selection.education_order
                        ),
                        "competency_order": list(
                            result.selection.competency_order
                        ),
                        "tools_order": list(result.selection.tool_order),
                    },
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            error_message=None,
            application_id=application_id,
        )
        return result

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    def _build_request(
        self,
        *,
        job_title: str,
        company_name: str,
        job_text: str,
        job_location: str,
        master: CvMasterProfile,
    ) -> CoverLetterLlmRequest:
        """Baut den geprueften Nachrichteninhalt aus Bewerbung und Master.

        Args:
            job_title: Stellenbezeichnung (getrimmt).
            company_name: Firmenname (getrimmt).
            job_text: Ausschreibungstext.
            job_location: Einsatzort (getrimmt).
            master: Masterprofil; nur die Belegabschnitte uebernehmen.

        Returns:
            :class:`CoverLetterLlmRequest` mit erkannter Zielsprache.
        """
        sections = {
            section: list(master.data.get(section) or [])
            for section in EVIDENCE_SECTIONS
        }
        return CoverLetterLlmRequest(
            job_title=job_title.strip(),
            company_name=company_name.strip(),
            job_location=job_location.strip(),
            job_text=job_text,
            language=detect_job_language(job_text),
            master_experience=sections["experience"],
            master_education=sections["education"],
            master_competencies=sections["competencies"],
            master_tools=sections["tools"],
        )

    def _user_content(
        self,
        request: CoverLetterLlmRequest,
        repair_note: Optional[str],
    ) -> str:
        """Baut die Nutzernachricht: untrusted-Anzeige plus Beleg-JSON.

        Args:
            request: Nachrichtinhalt.
            repair_note: Konkrete Verletzungen der Vor_runde oder None.

        Returns:
            Nutzernachricht fuer den Provider.
        """
        fields = request.to_fields()
        evidence_json = json.dumps(
            {
                key: fields[key]
                for key in (
                    "master_experience",
                    "master_education",
                    "master_competencies",
                    "master_tools",
                )
            },
            ensure_ascii=False,
        )
        parts = [
            f"Stelle: {request.job_title} bei {request.company_name}"
            + (f" in {request.job_location}" if request.job_location else ""),
            f"Zielsprache: {request.language}",
            "",
            wrap_untrusted_job_text(request.job_text),
            "",
            f"Belege aus dem Masterprofil (JSON): {evidence_json}",
        ]
        if repair_note is not None:
            parts.extend(["", repair_note])
        return "\n".join(parts)

    def _prepare(self, request: CoverLetterLlmRequest) -> None:
        """Laesst die Sendung durch das Datenschutz-Gate gehen, falls gesetzt.

        Args:
            request: Nachrichtinhalt, dessen Felder gesendet werden.

        Raises:
            PrivacyGateError: Aufgabe ist nicht freigeschaltet, die Policy
                fehlt, oder ein Feld verstoesst gegen die Allow-Liste.
        """
        gate = self._privacy_gate
        if gate is None:
            return
        prepared = gate.prepare(COVER_LETTER_TASK, request.to_fields())
        self._record_call(gate, prepared, request)

    def _record_call(
        self,
        gate: PrivacyGate,
        prepared: PreparedPrivacyRequest,
        request: CoverLetterLlmRequest,
    ) -> None:
        """Schreibt den Audit-Nachweis einer freigegebenen Sendung.

        Args:
            gate: Datenschutz-Gate mit Audit-Verzeichnis.
            prepared: Freigegebene Sendung des Gates.
            request: Nachrichtinhalt fuer die Token-Schaetzung.
        """
        gate.record_call(
            prepared,
            model=getattr(self._provider, "model_name", "unknown"),
            tokens=estimate_tokens(
                json.dumps(request.to_fields(), ensure_ascii=False, sort_keys=True)
            ),
            cost_note=getattr(
                getattr(self._provider, "cost_class", None), "value", "unbekannt"
            ),
        )

    def _run_provider(
        self,
        request: CoverLetterLlmRequest,
        master: CvMasterProfile,
    ) -> CoverLetterLlmResult:
        """Gate-Pruefung, Provideraufruf, strenge Validierung, ein Repair.

        Args:
            request: Nachrichtinhalt.
            master: Masterprofil fuer die Belegpruefung.

        Returns:
            Gepruefter :class:`CoverLetterLlmResult`.

        Raises:
            InvalidOutputError: Auch die Reparaturantwort verletzt Regeln;
                die Details nennen alle Gruende der letzten Pruefung.
            PrivacyGateError: Gate blockiert die Sendung.
            ProviderUnavailableError: Provider-Sturz als Fremdexception.
            LLMTimeoutError: Zeitbudget abgelaufen (durch den Provider).
        """
        violations: list[str] = []
        for attempt in (1, 2):
            self._prepare(request)
            content = self._user_content(
                request,
                self._repair_note(violations) if violations else None,
            )
            try:
                payload = self._provider.complete_json(
                    system_prompt=self._system_prompt,
                    user_content=content,
                    timeout_seconds=self._timeout_seconds,
                )
            except LLMError:
                raise
            except Exception as exc:
                # Grenzadapter: ein Provider darf den Kern nie mit rohen
                # Fremdexceptionen treffen.
                raise ProviderUnavailableError(
                    "LLM-Provider ist unerwartet abgestuerzt",
                    details=f"{type(exc).__name__}: {exc}",
                ) from exc
            draft, selection, violations = self._validate(payload, request, master)
            if draft is not None and selection is not None:
                return CoverLetterLlmResult(
                    draft=draft,
                    selection=selection,
                    language=request.language,
                    attempts=attempt,
                    repaired=attempt == 2,
                    prompt_version=self._prompt_version,
                    model_name=getattr(self._provider, "model_name", "unknown"),
                    provider_name=self._provider.provider_name,
                )
        raise InvalidOutputError(
            "Anschreiben-Entwurf abgelehnt",
            details="; ".join(violations),
        )

    def _repair_note(self, violations: list[str]) -> str:
        """Formuliert die Reparaturbitte mit den konkreten Verletzungen.

        Args:
            violations: Gruende der fehlgeschlagenen Pruefung.

        Returns:
            Textanhang fuer die Nachricht der zweiten Runde.
        """
        lines = "\n".join(f"- {reason}" for reason in violations)
        return (
            "DEINE LETZTE ANTWORT VERLETZTE DIE REGELN:\n"
            f"{lines}\n\n"
            "Korrigiere die JSON-Antwort vollstaendig. Entferne jede "
            "Aussage ohne Beleg und verwende nur gueltige Abschnitte und "
            "Indizes. Erfinde nichts."
        )

    def _validate(
        self,
        payload: Mapping[str, Any],
        request: CoverLetterLlmRequest,
        master: CvMasterProfile,
    ) -> tuple[Optional[CoverLetterDraft], Optional[CvSelection], list[str]]:
        """Prueft die Antwort gegen Schema, Belege und Auswahlgrenzen.

        Args:
            payload: JSON-Antwort des Providers.
            request: Nachrichtinhalt (Zielsprache).
            master: Masterprofil fuer Belegpruefung und Bereichsgroessen.

        Returns:
            Tuple ``(draft, selection, gruende)``; draft und selection sind
            None, wenn die Pruefung Verletzungen fand.
        """
        violations: list[str] = []
        draft: Optional[CoverLetterDraft] = None
        selection: Optional[CvSelection] = None
        if not isinstance(payload, Mapping):
            return None, None, [
                f"Antwort ist kein JSON-Objekt ({type(payload).__name__})"
            ]
        cover_raw = payload.get("cover_letter")
        if not isinstance(cover_raw, Mapping):
            violations.append(
                "Antwortobjekt muss 'cover_letter' als JSON-Objekt enthalten"
            )
        else:
            try:
                draft = parse_cover_letter_payload(cover_raw)
            except CoverLetterSchemaError as exc:
                violations.append(
                    f"Anschreiben-Schema: {exc.message}"
                    + (f" ({exc.details})" if exc.details else "")
                )
        selection_raw = payload.get("cv_selection")
        if not isinstance(selection_raw, Mapping):
            violations.append(
                "Antwortobjekt muss 'cv_selection' als JSON-Objekt enthalten"
            )
        else:
            try:
                selection = parse_cv_selection(selection_raw)
            except CvSelectionError as exc:
                violations.append(
                    f"Lebenslauf-Auswahl: {exc.message}"
                    + (f" ({exc.details})" if exc.details else "")
                )
        if draft is None or selection is None:
            return None, None, violations

        draft = replace(draft, date=self._letter_date_value().isoformat())
        if not MIN_PARAGRAPHS <= len(draft.paragraphs) <= MAX_PARAGRAPHS:
            violations.append(
                f"Anschreiben enthaelt {len(draft.paragraphs)} Absaetze, "
                f"erlaubt sind {MIN_PARAGRAPHS} bis {MAX_PARAGRAPHS}"
            )
        for index, paragraph in enumerate(draft.paragraphs):
            for ref in paragraph.evidence_refs:
                if not _EVIDENCE_REF_RE.match(ref):
                    violations.append(
                        f"Absatz {index}: Beleg '{ref}' folgt nicht der "
                        "Schreibweise master:<experience|education|"
                        "competencies|tools>:<index>"
                    )
        violations.extend(self._check_selection(selection, request))
        try:
            verify_cover_letter(draft, master)
        except ClaimVerificationError as exc:
            violations.extend(
                part.strip()
                for part in (exc.details or exc.message).split("; ")
                if part.strip()
            )
        except ApplicationPackError as exc:
            violations.append(f"Belegpruefung: {exc.message}")
        if violations:
            return None, None, violations
        return draft, selection, []

    def _check_selection(
        self,
        selection: CvSelection,
        request: CoverLetterLlmRequest,
    ) -> list[str]:
        """Begrenzt die Auswahlindizes auf die Belege des Masterprofils.

        Args:
            selection: Gepruefte :class:`CvSelection`.
            request: Nachrichtinhalt mit den Beleglaengen.

        Returns:
            Liste der Verletzungen (leer bei Erfolg).
        """
        limits = {
            "experience_order": len(request.master_experience),
            "education_order": len(request.master_education),
            "competency_order": len(request.master_competencies),
            "tools_order": len(request.master_tools),
        }
        orders = {
            "experience_order": selection.experience_order,
            "education_order": selection.education_order,
            "competency_order": selection.competency_order,
            "tools_order": selection.tool_order,
        }
        violations: list[str] = []
        for name, limit in limits.items():
            bad = [index for index in orders[name] if index >= limit]
            if bad:
                violations.append(
                    f"cv_selection.{name} nennt Index "
                    f"{', '.join(str(index) for index in bad)}, das "
                    f"Masterprofil hat dort nur {limit} Eintraege"
                )
        if selection.language.value != request.language:
            violations.append(
                f"cv_selection.language '{selection.language.value}' weicht "
                f"von der Anzeigesprache '{request.language}' ab"
            )
        return violations

    def _letter_date_value(self) -> date:
        """Liefert das vom Gateway gesetzte Anschreibendatum.

        Returns:
            Das vorgegebene Datum oder der heutige Tag.
        """
        return (
            self._letter_date if self._letter_date is not None
            else date.today()
        )

    def _record_run(
        self,
        request: CoverLetterLlmRequest,
        *,
        started: datetime,
        duration_seconds: float,
        success: bool,
        output_json: Optional[str],
        error_message: Optional[str],
        application_id: Optional[int],
    ) -> None:
        """Schreibt einen Anschreiben-Lauf in ``llm_runs`` (wenn moeglich).

        Args:
            request: Nachrichtinhalt (wird als input_json serialisiert).
            started: Startzeitpunkt.
            duration_seconds: Laufzeit in Sekunden.
            success: True nur bei validierter Antwort.
            output_json: serialisierte validierte Antwort oder None.
            error_message: Fehlermeldung oder None.
            application_id: Bewerbung des Laufs, sonst None.
        """
        if self._run_recorder is None:
            return
        finished = datetime.now(timezone.utc)
        input_json = json.dumps(
            request.to_fields(), ensure_ascii=False, sort_keys=True
        )
        self._run_recorder.record_llm_run(
            LlmRunRecord(
                task_type=COVER_LETTER_TASK,
                provider=self._provider.provider_name,
                model=getattr(self._provider, "model_name", "unknown"),
                started_at=started,
                finished_at=finished,
                duration_seconds=round(max(0.0, duration_seconds), 3),
                success=success,
                input_json=input_json,
                output_json=output_json,
                error_message=error_message,
                application_id=application_id,
                input_tokens=estimate_tokens(input_json),
                output_tokens=None
                if output_json is None
                else estimate_tokens(output_json),
            )
        )
