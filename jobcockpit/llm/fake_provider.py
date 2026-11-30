"""Fake-Provider fuer Tests der LLM-Grenze (I04).

Der Fake-Provider fuehrt niemals Netzwerkzugriffe aus. Er gibt einen
gespeicherten Payload zurueck oder simuliert definierte Fehler, damit
Normal-, Timeout-, Verfuegbarkeits- und Manipulationsfaelle deterministisch
getestet werden koennen.
"""
from __future__ import annotations

from typing import Any, Mapping

from jobcockpit.llm.exceptions import LLMError
from jobcockpit.llm.models import FitAnalysisRequest


class FakeFitAnalysisProvider:
    """Deterministischer Test-Provider mit Speicher- oder Fehlerverhalten.

    Attribute:
        calls: Anzahl der Aufrufe (fuer Testbehauptungen).
        last_request: Letzte empfangene Anfrage.
    """

    def __init__(
        self,
        payload: Mapping[str, Any] | None = None,
        error: LLMError | None = None,
        name: str = "fake",
    ) -> None:
        """Initialisiert den Fake-Provider.

        Args:
            payload: Zurueckzugebender Rohpayload; None erzeugt eine
                Standardantwort, die die erste Evidence-ID des Requests
                referenziert.
            error: Optionaler Fehler, bei jedem Aufruf geworfen
                (z. B. LLMTimeoutError).
            name: Providername.
        """
        self._payload = payload
        self._error = error
        self._name = name
        self.calls = 0
        self.last_request: FitAnalysisRequest | None = None

    @property
    def provider_name(self) -> str:
        """Name des Fake-Providers."""
        return self._name

    def analyze_fit(
        self, request: FitAnalysisRequest, timeout_seconds: float
    ) -> Mapping[str, Any]:
        """Liefert den gespeicherten Payload oder wirft den konfigurierten Fehler.

        Args:
            request: Eignungsanfrage (wird fuer die Standardantwort genutzt).
            timeout_seconds: Wird ignoriert; Netzwerk findet nicht statt.

        Returns:
            JSON-artiger Payload.

        Raises:
            LLMError-Typ: Wie im Konstruktor konfiguriert.
        """
        self.calls += 1
        self.last_request = request
        if self._error is not None:
            raise self._error
        if self._payload is not None:
            return self._payload
        first_id = request.evidence[0].evidence_id if request.evidence else ""
        return {
            "score": 72,
            "summary": "Fake-Analyse ohne Netzwerkzugriff.",
            "strengths": [
                {"text": "Belegte Staerke", "evidence_ids": [first_id] if first_id else []}
            ],
            "concerns": [],
        }
