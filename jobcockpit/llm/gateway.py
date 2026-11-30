"""Austauschbare, streng validierte LLM-Grenze (I04).

Der Gateway definiert das Provider-Protocol, validiert Anfragen vor dem Aufruf
und Antworten nach dem Aufruf. Antworten mit erfundenen Evidence-Referenzen
werden als manipulierte Ausgabe abgelehnt. In dieser Stufe gibt es bewusst
keine reale Netzwerkanbindung: Provider sind lokal (Fake) oder spater
austauschbar angebunden.

Zusaetzlich kann ein LlmRunRecorder angehaengt werden (R07-Finding M2): jeder
Analyseaufruf wird dann als Nachweislauf protokolliert, damit die geforderte
LLM-Nachvollziehbarkeit (Provider, Modell, Zeit, Erfolg) persistent wird.
Das Protokoll haelt das llm-Paket speicherfrei; ein Adapter liegt in
jobcockpit.storage.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

from jobcockpit.llm.exceptions import (
    InvalidOutputError,
    LLMError,
    ProviderUnavailableError,
)
from jobcockpit.llm.models import (
    FitAnalysisRequest,
    FitAnalysisResponse,
    parse_fit_analysis_payload,
)
from jobcockpit.llm.privacy import (
    PreparedPrivacyRequest,
    PrivacyGate,
    TaskPrivacyPolicy,
)
from jobcockpit.llm.providers import estimate_tokens

#: Aufgabenname der Eignungsanalyse im Datenschutz-Gate (T50).
FIT_ANALYSIS_TASK = "fit_analysis"

#: Felder, die diese Aufgabe das Gate passieren dürfen (Allow-Liste).
FIT_ANALYSIS_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {"job_title", "company_name", "job_text", "job_warnings", "evidence"}
)

#: Policy dieser Aufgabe; standardmaessig aus und immer mit Vorschau.
FIT_ANALYSIS_POLICY = TaskPrivacyPolicy(
    task=FIT_ANALYSIS_TASK,
    allowed_fields=FIT_ANALYSIS_ALLOWED_FIELDS,
    enabled=False,
    preview_required=True,
)


def fit_request_fields(request: FitAnalysisRequest) -> dict[str, Any]:
    """Liefert das Feld-Mapping der Eignungsanfrage fuer das Datenschutz-Gate.

    Args:
        request: Eignungsanfrage.

    Returns:
        Mapping der erlaubten Feldnamen auf ihre Werte; die Evidenz wird als
        Liste von `evidence_id`, `statement` und `source_label` uebergeben,
        damit das Gate grundsaetzlich verbotene Feldnamen pruefen kann.
    """
    return {
        "job_title": request.job_title,
        "company_name": request.company_name,
        "job_text": request.job_text,
        "job_warnings": list(request.job_warnings),
        "evidence": [
            {
                "evidence_id": item.evidence_id,
                "statement": item.statement,
                "source_label": item.source_label,
            }
            for item in request.evidence
        ],
    }


class LLMProviderProtocol(Protocol):
    """Vertrag fuer jeden austauschbaren LLM-Provider.

    Implementierungen liefern einen rohen, JSON-artigen Payload; die strenge
    Validierung liegt ausschliesslich im Gateway, damit ein defekter Provider
    niemals unvalidierte Daten in den Kern bringt.
    """

    @property
    def provider_name(self) -> str:
        """Name des Providers fuer Protokoll- und Log-Eintraege."""
        ...

    def analyze_fit(
        self, request: FitAnalysisRequest, timeout_seconds: float
    ) -> Mapping[str, Any]:
        """Fuehrt eine Eignungsanalyse aus und liefert den Rohpayload.

        Args:
            request: Validierte Eignungsanfrage.
            timeout_seconds: Zeitlimit des Aufrufs.

        Returns:
            JSON-artiger Payload gemass Response-Schema.

        Raises:
            ProviderUnavailableError: Provider nicht nutzbar.
            LLMTimeoutError: Antwort ueber dem Zeitlimit.
        """
        ...


@dataclass(frozen=True)
class LlmRunRecord:
    """Nachweis eines einzelnen LLM-Analyseaufrufs (Tabelle llm_runs).

    Attribute:
        task_type: Fachliche Aufgabe, z. B. 'fit_analysis'.
        provider: Providername ('none' ohne konfigurierten Provider).
        model: Modellname des Providers oder 'unknown'.
        started_at: Startzeitpunkt des Aufrufs (UTC).
        finished_at: Endzeitpunkt des Aufrufs (UTC).
        duration_seconds: Laufzeit in Sekunden.
        success: True nur bei validierter Antwort.
        input_json: Serialisierte Anfrage (enthaelt nur freigegebene Evidenz).
        output_json: Serialisierte validierte Antwort; None bei Fehler.
        error_message: Fehlermeldung bei misslungenem Lauf; sonst None.
        application_id: Optionaler Bezug zur Bewerbung fuer die
            llm_runs-Nachweisspalte application_id.
        input_tokens: Geschaetzte Token der Anfrage; None ohne Zaehlung.
        output_tokens: Geschaetzte Token der Antwort; None ohne Zaehlung.
    """

    task_type: str
    provider: str
    model: str
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    success: bool
    input_json: str | None = None
    output_json: str | None = None
    error_message: str | None = None
    application_id: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class LlmRunRecorderProtocol(Protocol):
    """Grenze fuer das Protokollieren von LLM-Laeufen (speicherunabhaengig).

    Wirft der Recorder einen Fehler, wandelt ihn der Gateway in einen
    ProviderUnavailableError um, damit der Aufrufer definiert degradieren und
    den Nachweisverlust sichtbar melden kann.
    """

    def record_llm_run(self, run: LlmRunRecord) -> None:
        """Protokolliert einen abgeschlossenen oder fehlgeschlagenen Lauf.

        Args:
            run: Abgeschlossener Lauf als Nachweiseintrag.
        """
        ...


class FitAnalysisGateway:
    """Zentrale Grenze zwischen Kern und austauschbarem LLM-Provider.

    Der Kern funktioniert ohne Provider: ist kein Provider gesetzt, scheitert
    ein Analyseaufruf definiert mit ProviderUnavailableError, und alle anderen
    Kernfunktionen bleiben voll nutzbar.

    Ist zusaetzlich ein ``PrivacyGate`` gesetzt (T50), muss jede Sendung die
    Allow-Liste der Aufgabe passieren und wird im Audit-Log des Gates
    nachgewiesen, bevor der Provider angesprochen wird. Ohne Gate bleibt das
    bisherige Verhalten erhalten; die Freigabe entscheidet dann der Aufrufer.
    """

    def __init__(
        self,
        provider: LLMProviderProtocol | None = None,
        run_recorder: LlmRunRecorderProtocol | None = None,
        max_repair_attempts: int = 1,
        privacy_gate: PrivacyGate | None = None,
    ) -> None:
        """Initialisiert den Gateway, optional mit Provider und Lauf-Recorder.

        Args:
            provider: Austauschbarer Provider; None bedeutet 'kein LLM'.
            run_recorder: Optionaler Recorder fuer llm_runs-Nachweise; None
                protokolliert nicht.
            max_repair_attempts: Wiederholungen nach einer ungueltigen
                Antwort (Phase 3: hoechstens 1, dann definierter Abbruch).
            privacy_gate: optionales Datenschutz-Gate; es registriert die
                Policy der Eignungsanalyse und prueft vor jedem Aufruf die
                Allow-Liste. None laesst die Gate-Pruefung entfallen.
        """
        self._provider = provider
        self._run_recorder = run_recorder
        self._max_repair_attempts = max(0, max_repair_attempts)
        self._privacy_gate = privacy_gate
        if privacy_gate is not None and not privacy_gate.has_policy(
            FIT_ANALYSIS_TASK
        ):
            # Nur wenn noch keine Policy eingetragen ist: die Freigabe einer
            # Aufgabe lebt in ihrer Policy, eine erneute Registrierung wuerde
            # eine vom Profil gesetzte Freigabe loeschen.
            privacy_gate.register_policy(FIT_ANALYSIS_POLICY)

    @property
    def is_available(self) -> bool:
        """True, wenn ein Provider konfiguriert ist."""
        return self._provider is not None

    @property
    def provider_name(self) -> str:
        """Name des Providers oder 'none' ohne Provider."""
        return self._provider.provider_name if self._provider else "none"

    def analyze_fit(
        self, request: FitAnalysisRequest, timeout_seconds: float = 30.0
    ) -> FitAnalysisResponse:
        """Validiert Anfrage und Provider-Antwort streng und gibt die Analyse zurueck.

        Jeder Versuch (auch ein fehlgeschlagener) wird als LlmRunRecord
        protokolliert, sofern ein Recorder gesetzt ist; ein Fehler des
        Recorders wird als ProviderUnavailableError gemeldet.

        Args:
            request: Eignungsanfrage mit belegter Kandidatenevidenz.
            timeout_seconds: Zeitlimit fuer den Provider-Aufruf.

        Returns:
            Validierte FitAnalysisResponse ohne erfundene Belege.

        Raises:
            InvalidRequestError: Wenn das Request-Schema verletzt ist.
            ProviderUnavailableError: Kein Provider oder Provider ausgefallen.
            LLMTimeoutError: Provider-Antwort ueber dem Zeitlimit.
            InvalidOutputError: Payload-schemafehler oder erfundene
                Evidence-Referenzen (manipulierte Ausgabe).
        """
        started = datetime.now(timezone.utc)
        started_monotonic = time.monotonic()
        try:
            response = self._run_provider(request, timeout_seconds)
        except LLMError as exc:
            self._record_run(
                request,
                started=started,
                duration_seconds=time.monotonic() - started_monotonic,
                success=False,
                output_json=None,
                error_message=exc.message if exc.details is None
                else f"{exc.message} ({exc.details})",
            )
            raise
        self._record_run(
            request,
            started=started,
            duration_seconds=time.monotonic() - started_monotonic,
            success=True,
            output_json=json.dumps(response.to_dict(), ensure_ascii=False,
                                  sort_keys=True),
            error_message=None,
        )
        return response

    def _run_provider(
        self, request: FitAnalysisRequest, timeout_seconds: float
    ) -> FitAnalysisResponse:
        """Fuehrt Anfrage, Provideraufruf und strenge Validierung aus.

        Bei einer ungueltigen Antwort (Schemafehler, erfundene Belege) wird
        der Provider hoechstens `max_repair_attempts`-mal erneut mit einer
        Rueckmeldung im Feld job_warnings angesprochen; danach bricht der
        Aufruf definiert mit InvalidOutputError ab.

        Args:
            request: Eignungsanfrage.
            timeout_seconds: Zeitlimit fuer den Provider-Aufruf.

        Returns:
            Validierte Antwort.

        Raises:
            LLMError-Typen: Wie in analyze_fit beschrieben.
        """
        request.validate()
        if self._provider is None:
            raise ProviderUnavailableError(
                "kein LLM-Provider konfiguriert; Kern laeuft ohne Eignungsanalyse"
            )
        current = request
        attempt = 0
        while True:
            self._prepare(current)
            try:
                payload = self._provider.analyze_fit(current, timeout_seconds)
            except LLMError:
                raise
            except Exception as exc:
                # Grenzadapter: ein Provider darf den Kern nie mit rohen
                # Fremdexceptionen treffen; Ursache bleibt als details erhalten.
                raise ProviderUnavailableError(
                    "Provider ist unerwartet abgestuerzt",
                    details=f"{type(exc).__name__}: {exc}",
                ) from exc
            try:
                response = parse_fit_analysis_payload(payload)
                self._reject_fabricated_references(request, response)
                return response
            except InvalidOutputError as exc:
                if attempt >= self._max_repair_attempts:
                    raise
                attempt += 1
                current = replace(
                    request,
                    job_warnings=request.job_warnings
                    + (
                        f"Vorherige Antwort ungueltig: {exc.message}; "
                        "antworte nur mit einem gueltigen JSON-Objekt "
                        "nach Schema",
                    ),
                )

    def _prepare(self, request: FitAnalysisRequest) -> None:
        """Laesst die Sendung durch das Datenschutz-Gate gehen, falls gesetzt.

        Args:
            request: Anfrage, deren Felder gesendet werden.

        Raises:
            PrivacyGateError: Aufgabe ist nicht freigeschaltet, die Policy
                fehlt, oder ein Feld verstoesst gegen die Allow-Liste.
        """
        gate = self._privacy_gate
        if gate is None:
            return
        prepared = gate.prepare(FIT_ANALYSIS_TASK, fit_request_fields(request))
        gate.record_call(
            prepared,
            model=getattr(self._provider, "model_name", "unknown"),
            tokens=estimate_tokens(json.dumps(
                fit_request_fields(request), ensure_ascii=False, sort_keys=True
            )),
            cost_note=getattr(
                getattr(self._provider, "cost_class", None), "value", "unbekannt"
            ),
        )

    def _record_run(
        self,
        request: FitAnalysisRequest,
        started: datetime,
        duration_seconds: float,
        success: bool,
        output_json: str | None,
        error_message: str | None,
    ) -> None:
        """Gibt einen Lauf an den Recorder weiter; Recorderfehler melden einen LLMError.

        Args:
            request: Urspruengliche Anfrage (wird als input_json serialisiert).
            started: Startzeitpunkt des Versuchs.
            duration_seconds: Vergangene Laufzeit in Sekunden.
            success: True nur bei validierter Antwort.
            output_json: Serialisierte Antwort oder None bei Fehler.
            error_message: Fehlermeldung oder None.
        """
        if self._run_recorder is None:
            return
        input_json = json.dumps(
            {
                "job_title": request.job_title,
                "company_name": request.company_name,
                "evidence_ids": [e.evidence_id for e in request.evidence],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        record = LlmRunRecord(
            task_type=FIT_ANALYSIS_TASK,
            provider=self.provider_name,
            model=getattr(self._provider, "model_name", "unknown"),
            started_at=started,
            finished_at=datetime.now(timezone.utc),
            duration_seconds=duration_seconds,
            success=success,
            input_json=input_json,
            output_json=output_json,
            error_message=error_message,
            # T50: Tokenzaehlung. Lokale Server liefern oft kein usage-Feld,
            # deshalb die gleiche Schaetzung wie im Monatsbudget.
            input_tokens=estimate_tokens(input_json),
            output_tokens=None if output_json is None else estimate_tokens(output_json),
        )
        try:
            self._run_recorder.record_llm_run(record)
        except Exception as exc:
            # Grenzadapter: ein defekter Recorder darf die fachliche Ursache
            # einer Analyse nicht ueberschreiben; als LLMError gemeldet kann
            # der Presenter den Nachweisverlust sichtbar als Warnung tragen.
            raise ProviderUnavailableError(
                "LLM-Nachweis konnte nicht protokolliert werden",
                details=f"{type(exc).__name__}: {exc}",
            ) from exc

    @staticmethod
    def _reject_fabricated_references(
        request: FitAnalysisRequest, response: FitAnalysisResponse
    ) -> None:
        """Lehnt Antworten ab, die unbekannte Evidence-IDs referenzieren.

        Args:
            request: Originalanfrage mit erlaubten Evidence-IDs.
            response: Validierte Providerantwort.

        Raises:
            InvalidOutputError: Bei erfundenen Referenzen.
        """
        allowed = {item.evidence_id for item in request.evidence}
        fabricated = sorted(
            {
                evidence_id
                for claim in (*response.strengths, *response.concerns)
                for evidence_id in claim.evidence_ids
                if evidence_id not in allowed
            }
        )
        if fabricated:
            raise InvalidOutputError(
                "Provider referenziert unbekannte Evidence-IDs",
                details=", ".join(fabricated),
            )
