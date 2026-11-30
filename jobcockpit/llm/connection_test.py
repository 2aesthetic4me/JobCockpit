"""Verbindungstest fuer einen konfigurierten LLM-Provider (T56).

Der Einstellungsbereich will dem Nutzer zeigen, ob ein Provider wirklich
erreichbar ist, bevor er eine Aufgabe daran haengt. Dieses Modul prueft einen
``ProviderEntry`` ohne jede Profileingabe:

- ``openai_compatible``: Konfiguration validieren, Schluesselvorhandensein pruefen,
  Modelliste des Servers lesen und (standardmaessig) einen winzigen
  JSON-Durchlauf ueber denselben Transport machen, den spaeter die Analysen nutzen.
- ``opencode``: die CLI nach Version und Modellliste fragen. Die CLI wird dabei
  nicht mit einem fachlichen Prompt belastet, das Abo wird nicht angefasst.

Netzwerk und Prozess laufen ausschliesslich ueber austauschbare Grenzen
(``model_lookup``, ``transport``, ``runner``), damit Tests ohne Netz pruefbar
sind. Der Rueckgabewert ist immer ein ``ConnectionTestResult``; ein Fehler des
Providers wird nie an die Oberflaeche durchgereicht.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Callable

from jobcockpit.llm.exceptions import LLMError
from jobcockpit.llm.opencode_cli import (
    OpenCodeCliProvider,
    SubprocessRunnerProtocol,
)
from jobcockpit.llm.profile_settings import (
    ProviderEntry,
    ProviderKind,
    lookup_server_models,
)
from jobcockpit.llm.providers import (
    HttpTransportProtocol,
    OpenAICompatibleProvider,
    OpenAIProviderConfig,
)

#: Zeitlimit des kleinen JSON-Durchlaufs beim Verbindungstest.
PING_TIMEOUT_SECONDS = 30.0

#: Systemvorgabe des JSON-Durchlaufs; nennt kein Fachschema, kostet fast nichts.
PING_SYSTEM_PROMPT = (
    "Das ist ein Verbindungstest. Antworte ausschliesslich mit dem JSON-Objekt "
    '{"ok": true} und ohne jeden weiteren Text.'
)

#: Nutzeranteil des JSON-Durchlaufs.
PING_USER_CONTENT = "Verbindungstest: antworte mit dem vorgegebenen JSON-Objekt."


@dataclass(frozen=True)
class ConnectionTestResult:
    """Ergebnis eines Verbindungstests fuer einen Provider.

    Attribute:
        ok: True nur wenn der Provider die Aufgabe nachweislich bedienen kann.
        duration_seconds: gemessene Laufzeit des Tests in Sekunden.
        message: Kurztext fuer die Oberflaeche; nennt bei Fehlern das Feld.
        models: Modellnamen, die der Anbieter nennt (leer ohne Auskunft).
    """

    ok: bool
    duration_seconds: float
    message: str
    models: tuple[str, ...] = ()

    def as_display_text(self) -> str:
        """Einzeilige Anzeige fuer die Oberflaeche inklusive Laufzeit.

        Returns:
            Text der Form 'erfolgreich in 1,2 s: ...' bzw.
            'fehlgeschlagen in 0,4 s: ...'.
        """
        status = "erfolgreich" if self.ok else "fehlgeschlagen"
        return f"{status} in {self.duration_seconds:.1f} s: {self.message}"


def _models_contain(models: tuple[str, ...], model: str) -> bool:
    """True, wenn ein Modellname in der Liste steht (exakt, ignorante Groesse).

    Args:
        models: Modellnamen des Anbieters.
        model: konfigurierter Modellname.

    Returns:
        True bei Treffer.
    """
    wanted = model.strip().lower()
    return any(name.strip().lower() == wanted for name in models)


def _key_is_present(api_key_env: str) -> bool:
    """True, wenn die genannte Umgebungsvariable einen Wert enthaelt.

    Args:
        api_key_env: Name der Umgebungsvariable oder leer.

    Returns:
        True bei gesetzter Variable mit nicht leerem Wert.
    """
    if not api_key_env:
        return False
    return bool(os.environ.get(api_key_env, "").strip())


def test_openai_compatible_provider(
    entry: ProviderEntry,
    *,
    model_lookup: Callable[[str, str], tuple[str, ...]] = lookup_server_models,
    transport: HttpTransportProtocol | None = None,
    ping: bool = True,
) -> ConnectionTestResult:
    """Prueft einen OpenAI-kompatiblen Provider (Strata, Ollama, OpenAI).

    Ohne Modellnamen (die Vorschlaege der Oberflaeche kommen ohne Modell daher)
    bleibt der Test bei der Modellabfrage stehen und nennt die Modelle des
    Servers als Vorschlag, statt an der Konfigurationspruefung zu scheitern.

    Args:
        entry: Provider-Eintrag mit Basis-URL, Modell und Schluesselvariable.
        model_lookup: Funktion, die die Modellnamen des Servers nennt; in Tests
            durchsichtig, damit kein Netz im Spiel ist.
        transport: HTTP-Transport fuer den JSON-Durchlauf; None nutzt urllib.
        ping: True zusaetzlich fuer den kleinen JSON-Durchlauf ueber den
            Chat-Endpunkt.

    Returns:
        ``ConnectionTestResult``; ein Providerfehler wird als ``ok=False`` mit
        Meldung zurueckgegeben, nie als Ausnahme.
    """
    started = time.monotonic()
    if not entry.model.strip():
        models = model_lookup(entry.base_url, entry.api_key_env)
        if models:
            angebot = ", ".join(models[:5])
            return ConnectionTestResult(
                ok=False,
                duration_seconds=time.monotonic() - started,
                message=(
                    "Modell ist noch nicht eingetragen; bitte eines aus dieser "
                    f"Liste eintragen: {angebot}"
                ),
                models=models,
            )
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=(
                f"Server {entry.base_url} nennt keine Modelle; erreichbar? "
                "Modellnamen notfalls von Hand eintragen"
            ),
        )
    try:
        config = OpenAIProviderConfig(
            base_url=entry.base_url,
            model=entry.model,
            api_key_env=entry.api_key_env,
            cost_class=entry.cost_class,
        )
        provider = OpenAICompatibleProvider(config, transport)
    except LLMError as exc:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Konfiguration ungueltig: {exc.message}",
        )
    if not provider.is_local and not _key_is_present(entry.api_key_env):
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=(
                f"Umgebungsvariable '{entry.api_key_env}' ist nicht gesetzt; "
                "der Anbieter ist nicht lokal und braucht einen Schluessel"
            ),
        )
    models = model_lookup(entry.base_url, entry.api_key_env)
    if not models:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=(
                f"Server {entry.base_url} nennt keine Modelle; erreichbar? "
                "Modellnamen notfalls von Hand eintragen"
            ),
        )
    if entry.model and not _models_contain(models, entry.model):
        angebot = ", ".join(models[:5])
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Modell '{entry.model}' fuehrt der Server nicht an: {angebot}",
            models=models,
        )
    if not ping:
        return ConnectionTestResult(
            ok=True,
            duration_seconds=time.monotonic() - started,
            message=f"{len(models)} Modelle abgefragt, '{entry.model}' vorhanden",
            models=models,
        )
    try:
        provider.complete_json(
            system_prompt=PING_SYSTEM_PROMPT,
            user_content=PING_USER_CONTENT,
            timeout_seconds=PING_TIMEOUT_SECONDS,
        )
    except LLMError as exc:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Chat-Endpunkt antwortet nicht: {exc.message}",
            models=models,
        )
    return ConnectionTestResult(
        ok=True,
        duration_seconds=time.monotonic() - started,
        message=f"Antwort erhalten, Modell '{entry.model}' nutzbar",
        models=models,
    )


def test_opencode_provider(
    entry: ProviderEntry,
    *,
    runner: SubprocessRunnerProtocol | None = None,
) -> ConnectionTestResult:
    """Prueft den OpenCode-Provider, ohne das Abo mit einem Prompt zu belasten.

    Args:
        entry: Provider-Eintrag mit OpenCode-Modell (z. B. ``openai/gpt-5``).
        runner: austauschbarer Prozess-Runner; None nutzt subprocess.

    Returns:
        ``ConnectionTestResult``; CLI-Fehler werden als ``ok=False`` gemeldet.
    """
    started = time.monotonic()
    try:
        provider = OpenCodeCliProvider(
            model=entry.model,
            cost_class=entry.cost_class,
            runner=runner,
        )
    except LLMError as exc:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Konfiguration ungueltig: {exc.message}",
        )
    try:
        version = provider.run_version().strip()
    except LLMError as exc:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=(
                f"OpenCode-CLI nicht startbar: {exc.message}. "
                "Vorhanden ist nur der Standardpfad der CLI "
                "(%APPDATA%\\npm\\opencode.cmd)"
            ),
        )
    try:
        models = provider.list_models()
    except LLMError as exc:
        return ConnectionTestResult(
            ok=True,
            duration_seconds=time.monotonic() - started,
            message=(
                f"CLI {version or 'ohne Versionsangabe'} startet, Modellliste "
                f"nicht lesbar ({exc.message})"
            ),
        )
    if models and not _models_contain(models, entry.model):
        angebot = ", ".join(models[:5])
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Modell '{entry.model}' ist nicht in der OpenCode-Liste: {angebot}",
            models=models,
        )
    return ConnectionTestResult(
        ok=True,
        duration_seconds=time.monotonic() - started,
        message=(
            f"CLI {version or 'ohne Versionsangabe'} startet, Modell "
            f"'{entry.model}' gelistet"
        ),
        models=models,
    )


def test_provider_entry(
    entry: ProviderEntry,
    *,
    model_lookup: Callable[[str, str], tuple[str, ...]] = lookup_server_models,
    transport: HttpTransportProtocol | None = None,
    runner: SubprocessRunnerProtocol | None = None,
    ping: bool = True,
) -> ConnectionTestResult:
    """Verbindungstest fuer einen Provider, abhaengig von seiner Art.

    Args:
        entry: Provider-Eintrag aus den Profileinstellungen.
        model_lookup: Modellabfrage fuer ``openai_compatible``.
        transport: HTTP-Transport fuer den JSON-Durchlauf.
        runner: Prozess-Runner fuer die OpenCode-CLI.
        ping: True fuer den zusaetzlichen JSON-Durchlauf bei
            ``openai_compatible``.

    Returns:
        ``ConnectionTestResult`` des passenden Zweigs.
    """
    if entry.kind is ProviderKind.OPENCODE:
        return test_opencode_provider(entry, runner=runner)
    return test_openai_compatible_provider(
        entry,
        model_lookup=model_lookup,
        transport=transport,
        ping=ping,
    )
