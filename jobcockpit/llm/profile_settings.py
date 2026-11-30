"""Provider-Fabrik aus den Profileinstellungen (T50, seit T56 mit Providerliste).

Jedes Profil beschreibt seine LLM-Nutzung im Abschnitt ``llm`` von
``settings.json``. Dieses Modul ist die einzige Stelle, die diesen Abschnitt
liest, prueft und zurueckschreibt; kein Aufrufer parse die JSON-Datei selbst.
Daraus entstehen die Provider der drei Aufgaben: Postfach-Vorfilter
(``mail_classification``), Eignungsanalyse (``fit_analysis``) und Anschreiben
(``cover_letter``).

Neues Format - benannte Provider und eine Zuordnung pro Aufgabe::

    "llm": {
      "enabled": true,
      "providers": {
        "strata": {
          "type": "openai_compatible",
          "base_url": "http://141.87.16.39:8080/v1",
          "model": "qwen3.8-flash-next-iq3_s",
          "api_key_env": "JOBCOCKPIT_STRATA_API_KEY",
          "cost_class": "kostenfrei"
        },
        "gpt": {
          "type": "opencode",
          "model": "openai/gpt-5",
          "cost_class": "kostenpflichtig"
        }
      },
      "tasks": {
        "mail_classification": "strata",
        "fit_analysis": "gpt",
        "cover_letter": "aus"
      },
      "monthly_token_budget": 200000
    }

Ein Provider ist ``openai_compatible`` (Basis-URL, Modell, Name der
Schluessel-Umgebungsvariable) oder ``opencode`` (OpenCode-CLI mit einem Modell
wie ``openai/gpt-5``). Jede Aufgabe steht auf einem Providernamen oder auf
``aus``.

Altes Format - ein Anbieter direkt im Abschnitt::

    "llm": {
      "enabled": true,
      "mail_classification": true,
      "fit_analysis": true,
      "base_url": "http://localhost:11434/v1",
      "model": "ein-modellname",
      "api_key_env": "OPTIONALE_UMGEBUNGSVARIABLE",
      "monthly_token_budget": 200000,
      "cost_class": "kostenfrei"
    }

Solche Profile werden unveraendert weiter gelesen: ``base_url``/``model``
werden zum Provider ``standard``, die alten Freigabeschalter bestimmen die
Aufgaben. Beim Zurueckschreiben entsteht immer das neue Format.

Regeln:

- Fehlende Datei, beschaedigtes JSON oder ein fehlender ``llm``-Abschnitt
  bedeuten 'kein LLM': alle Funktionen sind deaktiviert, nichts wirft.
- ``enabled`` ist der Hauptschalter. Jede einzelne Aufgabe braucht zusaetzlich
  ihre eigene Freigabe (Datenschutz), im neuen Format ist das die Zuordnung
  auf einen Provider statt ``aus``.
- Ist ``enabled`` wahr, aber eine Pflichtangabe ungueltig, wirft
  ``build_llm_provider`` einen ``LlmSettingsError``, der das betroffene Feld
  nennt. Ein stiller Rueckfall auf 'kein LLM' waere ein versteckter
  Konfigurationsfehler.
- Es wird kein API-Schluessel gelesen; der Schluessel bleibt in der
  konfigurierten Umgebungsvariable und erscheint in keiner Fehlermeldung.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping

from jobcockpit.llm.exceptions import LLMError, LlmSettingsError
from jobcockpit.llm.opencode_cli import OpenCodeCliProvider
from jobcockpit.llm.providers import (
    MODEL_LOOKUP_TIMEOUT_SECONDS,
    CostClass,
    OpenAICompatibleProvider,
    OpenAIProviderConfig,
    fetch_server_models,
)

#: Dateiname der Profilstandardeinstellungen.
SETTINGS_FILENAME = "settings.json"

#: Schluessel der Mail-Klassifikations-Freigabe im ``llm``-Abschnitt.
MAIL_CLASSIFICATION_FLAG = "mail_classification"

#: Schluessel der Eignungsanalyse-Freigabe im ``llm``-Abschnitt.
FIT_ANALYSIS_FLAG = "fit_analysis"

#: Die drei Aufgaben, fuer die ein Provider gewaehlt werden kann.
MAIL_CLASSIFICATION_TASK = "mail_classification"
FIT_ANALYSIS_TASK = "fit_analysis"
COVER_LETTER_TASK = "cover_letter"
KNOWN_TASKS: tuple[str, ...] = (
    MAIL_CLASSIFICATION_TASK,
    FIT_ANALYSIS_TASK,
    COVER_LETTER_TASK,
)

#: Beschriftungen der Aufgaben fuer die Oberflaeche.
TASK_LABELS: dict[str, str] = {
    MAIL_CLASSIFICATION_TASK: "Mail-Einordnung",
    FIT_ANALYSIS_TASK: "Eignungsanalyse",
    COVER_LETTER_TASK: "Anschreiben",
}

#: Aufgabe steht auf keinem Provider.
TASK_OFF = "aus"

#: Providername, den das alte Format (base_url/model im Abschnitt) bekommt.
LEGACY_PROVIDER_NAME = "standard"

#: Vorschlagsnamen beim ersten Oeffnen des Einstellungsbereichs.
STRATA_PROVIDER_NAME = "strata"
GPT_PROVIDER_NAME = "gpt"

#: Umgebungsvariablen, aus denen die Vorschlaege entstehen.
STRATA_BASE_URL_ENV = "JOBCOCKPIT_STRATA_BASE_URL"
STRATA_API_KEY_ENV = "JOBCOCKPIT_STRATA_API_KEY"
OLLAMA_BASE_URL_ENV = "JOBCOCKPIT_OLLAMA_BASE_URL"

#: Modell der OpenCode-Voreinstellung.
DEFAULT_OPENCODE_GPT_MODEL = "openai/gpt-5"

#: Bekannte Kostenklassen (Enum-Wert oder Enum-Name, case-insensitive).
_COST_CLASS_ALIASES: dict[str, CostClass] = {
    member.value.lower(): member for member in CostClass
} | {member.name.lower(): member for member in CostClass}

#: Erlaubter Providername: kurz, ohne Leerzeichen, ohne Pfadzeichen.
_PROVIDER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")

#: Erlaubter Name einer Umgebungsvariable.
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ProviderKind(str, Enum):
    """Art eines Providers: Chat-Completions-Server oder OpenCode-CLI."""

    OPENAI_COMPATIBLE = "openai_compatible"
    OPENCODE = "opencode"


@dataclass(frozen=True)
class ProviderEntry:
    """Ein benannter Provider aus dem Abschnitt ``llm.providers``.

    Attribute:
        name: Providername, wie ihn ``llm.tasks`` anspricht.
        kind: ``openai_compatible`` oder ``opencode``.
        base_url: Basis-URL des Servers (nur bei ``openai_compatible``).
        model: Modellname; beim OpenCode-Provider z. B. ``openai/gpt-5``.
        api_key_env: Name der Schluessel-Umgebungsvariable, leer wenn der
            Anbieter keinen Schluessel braucht.
        cost_class: Vom Nutzer gesetzte Kostenklasse.
    """

    name: str
    kind: ProviderKind
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    cost_class: CostClass = CostClass.UNKNOWN


@dataclass(frozen=True)
class ProfileLlmSettings:
    """Aus ``settings.json`` gelesene LLM-Konfiguration eines Profils.

    Attribute:
        enabled: Hauptschalter LLM; False ohne Abschnitt oder Datei.
        base_url: Basis-URL des alten Formats (Provider ``standard``).
        model: Modellname des alten Formats.
        api_key_env: Name der Schluessel-Umgebungsvariable im alten Format.
        mail_classification: alte Datenschutzfreigabe der Mail-Klassifikation.
        fit_analysis: alte Datenschutzfreigabe der Eignungsanalyse.
        monthly_token_budget: Hartgrenze an Tokens pro Monat; None ohne
            Begrenzung.
        cost_class: Kostenklasse des alten Formats.
        providers: benannte Provider des neuen Formats; leer beim alten Format.
        tasks: Zuordnung Aufgabe -> Providername oder ``aus``.
    """

    enabled: bool = False
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    mail_classification: bool = False
    fit_analysis: bool = False
    monthly_token_budget: int | None = None
    cost_class: CostClass = CostClass.UNKNOWN
    providers: Mapping[str, ProviderEntry] = field(default_factory=dict)
    tasks: Mapping[str, str] = field(default_factory=dict)

    def legacy_provider(self) -> ProviderEntry:
        """Der Provider ``standard`` aus den Feldern des alten Formats.

        Returns:
            Provider-Eintrag mit Basis-URL, Modell, Schluesselvariable und
            Kostenklasse des alten Formats.
        """
        return ProviderEntry(
            name=LEGACY_PROVIDER_NAME,
            kind=ProviderKind.OPENAI_COMPATIBLE,
            base_url=self.base_url,
            model=self.model,
            api_key_env=self.api_key_env,
            cost_class=self.cost_class,
        )

    def effective_providers(self) -> dict[str, ProviderEntry]:
        """Alle Provider des Profils, inklusive des abgeleiteten ``standard``.

        Returns:
            Kopie von ``providers``. Fehlt der Abschnitt und sind Basis-URL
            oder Modell gesetzt, wird der Provider ``standard`` aus dem alten
            Format ergaenzt.
        """
        entries = dict(self.providers)
        if not entries and (self.base_url or self.model):
            entries[LEGACY_PROVIDER_NAME] = self.legacy_provider()
        return entries

    def task_assignment(self, task: str) -> str:
        """Der Providername, den eine Aufgabe hat.

        Args:
            task: eine der Aufgaben aus ``KNOWN_TASKS``.

        Returns:
            Providername oder ``aus``. Beim alten Format wird die Zuordnung aus
            den alten Freigabeschaltern abgeleitet.
        """
        if task in self.tasks:
            return self.tasks[task]
        if not self.providers:
            if task == MAIL_CLASSIFICATION_TASK:
                return LEGACY_PROVIDER_NAME if self.mail_classification else TASK_OFF
            if task == FIT_ANALYSIS_TASK:
                return LEGACY_PROVIDER_NAME if self.fit_analysis else TASK_OFF
        return TASK_OFF

    def is_feature_enabled(self, flag: str) -> bool:
        """True, wenn das LLM an ist UND diese Aufgabe einem Provider steht.

        Args:
            flag: Freigabeschluessel, z. B. ``FIT_ANALYSIS_FLAG``.

        Returns:
            True nur bei aktiviertem Hauptschalter und einer Aufgabe, die nicht
            auf ``aus`` steht. Unbekannte Schluessel sind nie aktiv.
        """
        if not self.enabled:
            return False
        if flag not in KNOWN_TASKS:
            return False
        return self.task_assignment(flag) != TASK_OFF

    def provider_for_task(self, task: str) -> ProviderEntry | None:
        """Der Provider-Eintrag einer Aufgabe, None wenn sie auf ``aus`` steht.

        Args:
            task: eine der Aufgaben aus ``KNOWN_TASKS``.

        Returns:
            Der ``ProviderEntry`` der Aufgabe oder None.

        Raises:
            LlmSettingsError: die Aufgabe zeigt auf einen Provider, den es im
                Profil nicht gibt.
        """
        assignment = self.task_assignment(task)
        if assignment == TASK_OFF or not assignment:
            return None
        entries = self.effective_providers()
        entry = entries.get(assignment)
        if entry is None:
            allowed = ", ".join(sorted(entries)) or "kein Provider"
            raise LlmSettingsError(
                f"llm.tasks.{task}: Provider '{assignment}' gibt es nicht",
                details=f"erlaubt sind '{TASK_OFF}' und: {allowed}",
            )
        return entry


def read_llm_section(settings_path: Path | str) -> dict[str, Any] | None:
    """Liest den ``llm``-Abschnitt der Profileinstellungen.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.

    Returns:
        Das ``llm``-Objekt oder None, wenn Datei, JSON oder Abschnitt
        fehlen. Eine beschaedigte Datei wird wie kein LLM behandelt.
    """
    try:
        payload = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    section = payload.get("llm")
    return section if isinstance(section, dict) else None


def _as_bool(section: Mapping[str, Any], key: str) -> bool:
    """Liest einen Schalter als Bool, unbekannte Werte gelten als False.

    Args:
        section: der ``llm``-Abschnitt.
        key: Schluessel des Schalters.

    Returns:
        True nur bei einem wahren Wert; sonst False.
    """
    return bool(section.get(key))


def _as_budget(section: Mapping[str, Any]) -> int | None:
    """Liest das Monatsbudget aus dem Abschnitt.

    Args:
        section: der ``llm``-Abschnitt.

    Returns:
        Die Ganzzahl des Budgets oder None, wenn der Schluessel fehlt oder
        null ist.

    Raises:
        LlmSettingsError: Der Wert ist weder Ganzzahl noch null/leer.
    """
    raw = section.get("monthly_token_budget")
    if raw is None or raw == "":
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    raise LlmSettingsError(
        "llm.monthly_token_budget muss eine Ganzzahl sein",
        details=f"gefunden {type(raw).__name__}",
    )


def _as_cost_class(section: Mapping[str, Any]) -> CostClass:
    """Liest die Kostenklasse aus dem Abschnitt.

    Args:
        section: der ``llm``-Abschnitt.

    Returns:
        Die Kostenklasse; ohne Angabe ``CostClass.UNKNOWN``.

    Raises:
        LlmSettingsError: Der Wert ist keine bekannte Kostenklasse.
    """
    raw = section.get("cost_class")
    if raw is None or raw == "":
        return CostClass.UNKNOWN
    key = str(raw).strip().lower()
    member = _COST_CLASS_ALIASES.get(key)
    if member is None:
        known = ", ".join(sorted(_COST_CLASS_ALIASES))
        raise LlmSettingsError(
            "llm.cost_class ist unbekannt",
            details=f"{raw!r}; erlaubt sind: {known}",
        )
    return member


def _cost_class_of(entry: Mapping[str, Any], name: str) -> CostClass:
    """Liest die Kostenklasse eines Provider-Eintrags.

    Args:
        entry: der rohe Provider-Eintrag.
        name: Providername fuer die Fehlermeldung.

    Returns:
        Die Kostenklasse; ohne Angabe ``CostClass.UNKNOWN``.

    Raises:
        LlmSettingsError: unbekannte Klassenangabe.
    """
    try:
        return _as_cost_class(entry)
    except LlmSettingsError as exc:
        raise LlmSettingsError(
            f"llm.providers.{name}.cost_class ist unbekannt",
            details=exc.details,
        ) from exc


def _string_of(entry: Mapping[str, Any], key: str, field_name: str) -> str:
    """Liest ein Textfeld eines Provider-Eintrags.

    Args:
        entry: der rohe Provider-Eintrag.
        key: Schluessel des Feldes.
        field_name: Feldname fuer die Fehlermeldung.

    Returns:
        Der Text ohne Randlaeufe, leer wenn das Feld fehlt.

    Raises:
        LlmSettingsError: Das Feld ist weder Text noch null.
    """
    raw = entry.get(key)
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise LlmSettingsError(
            f"{field_name} muss Text sein", details=type(raw).__name__
        )
    return raw.strip()


def _provider_name_of(raw: Any) -> str:
    """Prueft einen Providernamen.

    Args:
        raw: roher Schluessel aus dem JSON-Objekt.

    Returns:
        Der Name.

    Raises:
        LlmSettingsError: Name leer, ungueltig oder er heiest wie das
            Abschalt-Wort ``aus``.
    """
    if not isinstance(raw, str):
        raise LlmSettingsError(
            "llm.providers: Providername muss Text sein",
            details=type(raw).__name__,
        )
    name = raw.strip()
    if not _PROVIDER_NAME_RE.fullmatch(name):
        raise LlmSettingsError(
            "llm.providers: Providername ist ungueltig",
            details=f"{raw!r}; erlaubt sind Buchstaben, Zahlen, '_' und '-'",
        )
    if name == TASK_OFF:
        raise LlmSettingsError(
            "llm.providers: 'aus' ist als Providername reserviert",
            details=SETTINGS_FILENAME,
        )
    return name


def _kind_of(entry: Mapping[str, Any], name: str) -> ProviderKind:
    """Liest den Typ eines Provider-Eintrags.

    Args:
        entry: der rohe Provider-Eintrag.
        name: Providername fuer die Fehlermeldung.

    Returns:
        Die Provider-Art.

    Raises:
        LlmSettingsError: Typ fehlt oder ist unbekannt.
    """
    field_name = f"llm.providers.{name}.type"
    allowed = ", ".join(kind.value for kind in ProviderKind)
    raw = entry.get("type")
    if raw is None:
        raise LlmSettingsError(
            f"{field_name} fehlt: ein Provider ist '{allowed}'", details=name
        )
    if not isinstance(raw, str):
        raise LlmSettingsError(f"{field_name} muss Text sein", details=repr(raw))
    try:
        return ProviderKind(raw.strip())
    except ValueError as exc:
        raise LlmSettingsError(
            f"{field_name} ist unbekannt", details=f"{raw!r}; erlaubt: {allowed}"
        ) from exc


def _check_provider_entry(entry: ProviderEntry) -> ProviderEntry:
    """Prueft einen Provider-Eintrag vollstaendig durch.

    Args:
        entry: der gelesene Eintrag.

    Returns:
        derselbe Eintrag.

    Raises:
        LlmSettingsError: Basis-URL oder Modell fehlen bzw. sind ungueltig.
    """
    if entry.kind is ProviderKind.OPENAI_COMPATIBLE:
        if not entry.base_url:
            raise LlmSettingsError(
                f"llm.providers.{entry.name}.base_url fehlt: ohne "
                "Anbieter-URL kann kein LLM angesprochen werden",
                details=SETTINGS_FILENAME,
            )
        if not entry.base_url.startswith(("http://", "https://")):
            raise LlmSettingsError(
                f"llm.providers.{entry.name}.base_url ist keine http(s)-URL",
                details=entry.base_url,
            )
    if not entry.model:
        hint = (
            "z. B. 'openai/gpt-5'"
            if entry.kind is ProviderKind.OPENCODE
            else "ohne Modellnamen kann kein LLM angesprochen werden"
        )
        raise LlmSettingsError(
            f"llm.providers.{entry.name}.model fehlt: {hint}",
            details=SETTINGS_FILENAME,
        )
    return entry


def _as_providers(section: Mapping[str, Any]) -> dict[str, ProviderEntry]:
    """Liest den Abschnitt ``llm.providers``.

    Args:
        section: der ``llm``-Abschnitt.

    Returns:
        Name -> Provider-Eintrag; leer wenn der Abschnitt fehlt (altes Format).

    Raises:
        LlmSettingsError: Form, Typ, URL oder Modell eines Providers ist
            ungueltig.
    """
    raw = section.get("providers")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise LlmSettingsError(
            "llm.providers muss ein Objekt aus Providername und Angabe sein",
            details=type(raw).__name__,
        )
    entries: dict[str, ProviderEntry] = {}
    for raw_name, raw_entry in raw.items():
        name = _provider_name_of(raw_name)
        if not isinstance(raw_entry, Mapping):
            raise LlmSettingsError(
                f"llm.providers.{name} muss ein Objekt sein",
                details=type(raw_entry).__name__,
            )
        api_key_env = _string_of(
            raw_entry,
            "api_key_env",
            f"llm.providers.{name}.api_key_env",
        )
        if api_key_env and not _ENV_NAME_RE.fullmatch(api_key_env):
            raise LlmSettingsError(
                f"llm.providers.{name}.api_key_env ist keine gueltige "
                "Umgebungsvariable",
                details=api_key_env,
            )
        entry = ProviderEntry(
            name=name,
            kind=_kind_of(raw_entry, name),
            base_url=_string_of(raw_entry, "base_url", f"llm.providers.{name}.base_url"),
            model=_string_of(raw_entry, "model", f"llm.providers.{name}.model"),
            api_key_env=api_key_env,
            cost_class=_cost_class_of(raw_entry, name),
        )
        entries[name] = _check_provider_entry(entry)
    return entries


def _as_tasks(
    section: Mapping[str, Any],
    providers: Mapping[str, ProviderEntry],
    *,
    mail_flag: bool,
    fit_flag: bool,
) -> dict[str, str]:
    """Liest den Abschnitt ``llm.tasks``.

    Args:
        section: der ``llm``-Abschnitt.
        providers: die zuvor gelesenen Provider ( fuer die Pruefung ).
        mail_flag: alte Freigabe der Mail-Klassifikation.
        fit_flag: alte Freigabe der Eignungsanalyse.

    Returns:
        Aufgabe -> Providername oder ``aus``. Fehlt der Abschnitt, entsteht die
        Zuordnung aus den alten Freigabeschaltern.

    Raises:
        LlmSettingsError: unbekannte Aufgabe, leerer Wert oder ein Provider,
            den es nicht gibt.
    """
    raw = section.get("tasks")
    if raw is None:
        return {
            MAIL_CLASSIFICATION_TASK: LEGACY_PROVIDER_NAME if mail_flag else TASK_OFF,
            FIT_ANALYSIS_TASK: LEGACY_PROVIDER_NAME if fit_flag else TASK_OFF,
            COVER_LETTER_TASK: TASK_OFF,
        }
    if not isinstance(raw, Mapping):
        raise LlmSettingsError(
            "llm.tasks muss ein Objekt aus Aufgabe und Providername sein",
            details=type(raw).__name__,
        )
    allowed = ", ".join(KNOWN_TASKS)
    tasks: dict[str, str] = {}
    for raw_task, raw_value in raw.items():
        task = str(raw_task)
        if task not in KNOWN_TASKS:
            raise LlmSettingsError(
                f"llm.tasks.{task} ist unbekannt", details=f"erlaubt: {allowed}"
            )
        if not isinstance(raw_value, str) or not raw_value.strip():
            raise LlmSettingsError(
                f"llm.tasks.{task} muss ein Providername oder '{TASK_OFF}' sein",
                details=repr(raw_value),
            )
        assignment = raw_value.strip()
        if assignment != TASK_OFF and assignment not in providers:
            raise LlmSettingsError(
                f"llm.tasks.{task}: Provider '{assignment}' gibt es nicht",
                details=(
                    "zuerst den Provider anlegen"
                    if providers
                    else "es ist kein Provider definiert"
                ),
            )
        tasks[task] = assignment
    for task in KNOWN_TASKS:
        tasks.setdefault(task, TASK_OFF)
    return tasks


def parse_llm_section(section: Mapping[str, Any]) -> ProfileLlmSettings:
    """Wandelt den rohen ``llm``-Abschnitt in gepruefte Einstellungen um.

    Args:
        section: der ``llm``-Abschnitt aus ``settings.json``.

    Returns:
        Die ``ProfileLlmSettings`` des Profils.

    Raises:
        LlmSettingsError: Budget, Kostenklasse, Provider oder Aufgabe ist
            ungueltig.
    """
    mail_flag = _as_bool(section, MAIL_CLASSIFICATION_FLAG)
    fit_flag = _as_bool(section, FIT_ANALYSIS_FLAG)
    providers = _as_providers(section)
    return ProfileLlmSettings(
        enabled=_as_bool(section, "enabled"),
        base_url=str(section.get("base_url") or "").strip(),
        model=str(section.get("model") or "").strip(),
        api_key_env=str(section.get("api_key_env") or "").strip(),
        mail_classification=mail_flag,
        fit_analysis=fit_flag,
        monthly_token_budget=_as_budget(section),
        cost_class=_as_cost_class(section),
        providers=providers,
        tasks=_as_tasks(
            section, providers, mail_flag=mail_flag, fit_flag=fit_flag
        ),
    )


def load_profile_llm_settings(settings_path: Path | str) -> ProfileLlmSettings:
    """Liest die LLM-Einstellungen eines Profils, fehlend heisst deaktiviert.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.

    Returns:
        Die Einstellungen; ohne Abschnitt durchgehend deaktiviert.

    Raises:
        LlmSettingsError: Der Abschnitt existiert, enthaelt aber ungueltige
            Angaben.
    """
    section = read_llm_section(settings_path)
    if section is None:
        return ProfileLlmSettings()
    return parse_llm_section(section)


def provider_to_dict(entry: ProviderEntry) -> dict[str, Any]:
    """Ein Provider als JSON-artiges Objekt fuer ``llm.providers``.

    Args:
        entry: der Provider-Eintrag.

    Returns:
        Objekt mit ``type``, ``model`` und Kostenklasse; Basis-URL und
        Schluesselvariable nur bei ``openai_compatible``.
    """
    payload: dict[str, Any] = {
        "type": entry.kind.value,
        "model": entry.model,
        "cost_class": entry.cost_class.value,
    }
    if entry.kind is ProviderKind.OPENAI_COMPATIBLE:
        payload["base_url"] = entry.base_url
        if entry.api_key_env:
            payload["api_key_env"] = entry.api_key_env
    return payload


def llm_section_to_dict(settings: ProfileLlmSettings) -> dict[str, Any]:
    """Die Einstellungen als neuer ``llm``-Abschnitt (Rundschreiben).

    Args:
        settings: die Einstellungen des Profils.

    Returns:
        Abschnitt im neuen Format mit ``providers`` und ``tasks``. Ein Profil im
        alten Format bekommt dabei den Provider ``standard``.
    """
    section: dict[str, Any] = {
        "enabled": settings.enabled,
        "providers": {
            name: provider_to_dict(entry)
            for name, entry in settings.effective_providers().items()
        },
        "tasks": {task: settings.task_assignment(task) for task in KNOWN_TASKS},
    }
    if settings.monthly_token_budget is not None:
        section["monthly_token_budget"] = settings.monthly_token_budget
    return section


def save_profile_llm_settings(
    settings_path: Path | str, settings: ProfileLlmSettings
) -> Path:
    """Schreibt den ``llm``-Abschnitt zurueck in ``settings.json``.

    Alle uebrigen Schluessel der Datei (Profilname, Anlagezeitpunkt, Gmail)
    bleiben unveraendert erhalten.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.
        settings: die Einstellungen des Profils.

    Returns:
        Der Pfad, in dem geschrieben wurde.

    Raises:
        LlmSettingsError: die bestehende Datei ist kein lesbares JSON-Objekt.
    """
    path = Path(settings_path)
    document: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise LlmSettingsError(
                f"{path.name} ist nicht lesbar", details=str(exc)
            ) from exc
        except json.JSONDecodeError as exc:
            raise LlmSettingsError(
                f"{path.name} ist keine gueltige JSON-Datei", details=str(exc)
            ) from exc
        if not isinstance(raw, dict):
            raise LlmSettingsError(
                f"{path.name} enthaelt kein JSON-Objekt", details=path.name
            )
        document = raw
    document["llm"] = llm_section_to_dict(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def lookup_server_models(base_url: str, api_key_env: str = "") -> tuple[str, ...]:
    """Fragt die Modellnamen eines Chat-Completions-Servers ab.

    Die eigentliche Nachfrage steht in ``providers.fetch_server_models``, weil
    nur dort Netzwerk sein darf; hier ist der Weg fuer die Einstellungen.

    Args:
        base_url: Basis-URL des Servers.
        api_key_env: Name der Schluessel-Umgebungsvariable oder leer.

    Returns:
        Modellnamen, die der Server nennt, in Serverreihenfolge; leer bei
        einem Fehler.
    """
    return fetch_server_models(
        base_url, api_key_env, timeout_seconds=MODEL_LOOKUP_TIMEOUT_SECONDS
    )


def lookup_server_model(base_url: str, api_key_env: str = "") -> str:
    """Fragt den ersten Modellnamen eines Chat-Completions-Servers ab.

    Args:
        base_url: Basis-URL des Servers.
        api_key_env: Name der Schluessel-Umgebungsvariable oder leer.

    Returns:
        Der erste Modellname, den der Server nennt, sonst leer.
    """
    models = lookup_server_models(base_url, api_key_env)
    return models[0] if models else ""


def default_provider_presets(
    model_lookup: Callable[[str, str], str] = lookup_server_model,
) -> dict[str, ProviderEntry]:
    """Die Provider-Vorschlaege fuer ein Profil ohne eigene Provider.

    Args:
        model_lookup: Funktion, die den Modellnamen eines Servers nachschaut;
            in Tests durchsichtig, damit kein Netzwerk im Spiel ist.

    Returns:
        Name -> Vorschlag. ``strata`` entsteht aus ``JOBCOCKPIT_STRATA_BASE_URL``
        (oder ``JOBCOCKPIT_OLLAMA_BASE_URL``) und ``gpt`` aus dem OpenCode-CLI.
    """
    presets: dict[str, ProviderEntry] = {}
    strata_url = os.environ.get(STRATA_BASE_URL_ENV, "").strip()
    if strata_url:
        presets[STRATA_PROVIDER_NAME] = ProviderEntry(
            name=STRATA_PROVIDER_NAME,
            kind=ProviderKind.OPENAI_COMPATIBLE,
            base_url=strata_url,
            model=model_lookup(strata_url, STRATA_API_KEY_ENV),
            api_key_env=STRATA_API_KEY_ENV,
            cost_class=CostClass.FREE,
        )
    else:
        ollama_url = os.environ.get(OLLAMA_BASE_URL_ENV, "").strip()
        if ollama_url:
            presets[STRATA_PROVIDER_NAME] = ProviderEntry(
                name=STRATA_PROVIDER_NAME,
                kind=ProviderKind.OPENAI_COMPATIBLE,
                base_url=ollama_url,
                model=model_lookup(ollama_url, ""),
                cost_class=CostClass.FREE,
            )
    presets[GPT_PROVIDER_NAME] = ProviderEntry(
        name=GPT_PROVIDER_NAME,
        kind=ProviderKind.OPENCODE,
        model=DEFAULT_OPENCODE_GPT_MODEL,
        cost_class=CostClass.PAID,
    )
    return presets


#: Provider, den eine Aufgabe bekommen kann; beide Provider des Programms
#: erfuellen die Grenze der Eignungsanalyse und die der freien JSON-Antwort.
TaskProvider = OpenAICompatibleProvider | OpenCodeCliProvider


def build_llm_provider(
    settings: ProfileLlmSettings, task: str
) -> TaskProvider | None:
    """Baut den Provider fuer eine einzelne Aufgabe (T56).

    Args:
        settings: die gelesenen ``ProfileLlmSettings``.
        task: eine der Aufgaben aus ``KNOWN_TASKS``.

    Returns:
        Der Provider der Aufgabe, oder None wenn das LLM aus ist bzw. die
        Aufgabe auf ``aus`` steht. Ein ``opencode``-Provider wird als
        ``OpenCodeCliProvider`` gebaut.

    Raises:
        LlmSettingsError: die Aufgabe zeigt auf einen fehlenden Provider, oder
            dem Provider fehlen Basis-URL bzw. Modell; die Meldung nennt das
            Feld.
    """
    if not settings.enabled:
        return None
    entry = settings.provider_for_task(task)
    if entry is None:
        return None
    if entry.kind is ProviderKind.OPENCODE:
        if not entry.model:
            raise LlmSettingsError(
                f"llm.providers.{entry.name}.model fehlt: ohne Modellnamen "
                "kann die OpenCode-CLI nicht angesprochen werden",
                details=SETTINGS_FILENAME,
            )
        return OpenCodeCliProvider(model=entry.model, cost_class=entry.cost_class)
    if not entry.base_url:
        raise LlmSettingsError(
            "llm.base_url fehlt: ohne Anbieter-URL kann kein LLM angesprochen "
            "werden"
            if entry.name == LEGACY_PROVIDER_NAME
            else f"llm.providers.{entry.name}.base_url fehlt: ohne Anbieter-URL "
            "kann kein LLM angesprochen werden",
            details=SETTINGS_FILENAME,
        )
    if not entry.model:
        raise LlmSettingsError(
            "llm.model fehlt: ohne Modellnamen kann kein LLM angesprochen "
            "werden"
            if entry.name == LEGACY_PROVIDER_NAME
            else f"llm.providers.{entry.name}.model fehlt: ohne Modellnamen "
            "kann kein LLM angesprochen werden",
            details=SETTINGS_FILENAME,
        )
    try:
        config = OpenAIProviderConfig(
            base_url=entry.base_url,
            model=entry.model,
            api_key_env=entry.api_key_env,
            monthly_token_budget=settings.monthly_token_budget,
            cost_class=entry.cost_class,
        )
        provider: TaskProvider = OpenAICompatibleProvider(config)
    except LLMError as exc:
        # Grenzadapter: die Provider-Pruefung nennt bereits das Feld. Der
        # Fehler wird als Einstellungsfehler weitergereicht, damit der
        # Aufrufer eine Profilbearbeitung vorschlagen kann.
        raise LlmSettingsError(
            f"llm-Konfiguration ungueltig: {exc.message}", details=exc.details
        ) from exc
    return provider


# --- KI-Webleser (T71) -------------------------------------------------------

#: Schluessel des Webleser-Abschnitts neben ``llm`` und ``gmail``.
WEB_READER_SECTION = "web_reader"

#: Der Webleser ist standardmaessig aus; kein Profil liest ohne Freigabe.
WEB_READER_DEFAULT_ENABLED = False

#: Standard-Zeitlimit eines Lesevorgangs in Sekunden.
WEB_READER_DEFAULT_TIMEOUT_SECONDS = 240.0

#: Standardmaessige Obergrenze gelesener Seiten pro Kalendertag.
WEB_READER_DEFAULT_DAILY_LIMIT = 15

#: Erlaubte Wertegrenzen des Tageslimits (einschliesslich).
WEB_READER_DAILY_LIMIT_MIN = 1
WEB_READER_DAILY_LIMIT_MAX = 100

#: Standardmaessige Obergrenze der KI-Portalsuchen pro Kalendertag (T73).
WEB_READER_DEFAULT_SEARCH_DAILY_LIMIT = 3

#: Erlaubte Wertegrenzen des Such-Tageslimits (einschliesslich, T73).
WEB_READER_SEARCH_DAILY_LIMIT_MIN = 1
WEB_READER_SEARCH_DAILY_LIMIT_MAX = 20


@dataclass(frozen=True)
class WebReaderSettings:
    """Aus ``settings.json`` gelesene Webleser-Konfiguration eines Profils.

    Attribute:
        enabled: Hauptschalter; ohne Abschnitt immer False.
        command: konfigurierter Codex-Pfad oder None (dann automatische Suche).
        timeout_s: Zeitlimit je Lesevorgang in Sekunden.
        daily_limit: obergrenze gelesener Seiten pro Kalendertag.
        search_daily_limit: obergrenze der KI-Portalsuchen pro Kalendertag
            (T73).
    """

    enabled: bool = WEB_READER_DEFAULT_ENABLED
    command: str | None = None
    timeout_s: float = WEB_READER_DEFAULT_TIMEOUT_SECONDS
    daily_limit: int = WEB_READER_DEFAULT_DAILY_LIMIT
    search_daily_limit: int = WEB_READER_DEFAULT_SEARCH_DAILY_LIMIT


def read_web_reader_section(settings_path: Path | str) -> dict[str, Any] | None:
    """Liest den ``web_reader``-Abschnitt der Profileinstellungen.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.

    Returns:
        Das ``web_reader``-Objekt oder None, wenn Datei, JSON oder Abschnitt
        fehlen. Ein Profil ohne Abschnitt hat den Webleser nie angefasst.
    """
    try:
        payload = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    section = payload.get(WEB_READER_SECTION)
    return section if isinstance(section, dict) else None


def _web_reader_command_of(section: Mapping[str, Any]) -> str | None:
    """Liest den konfigurierten Codex-Pfad des Weblesers.

    Args:
        section: der ``web_reader``-Abschnitt.

    Returns:
        Der Pfad ohne Randlaeufe oder None, wenn das Feld fehlt oder leer ist
        (dann sucht das Programm selbst).

    Raises:
        LlmSettingsError: Das Feld ist weder Text noch null.
    """
    raw = section.get("command")
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.command muss Text sein",
            details=type(raw).__name__,
        )
    stripped = raw.strip()
    return stripped or None


def _web_reader_timeout_of(section: Mapping[str, Any]) -> float:
    """Liest das Zeitlimit des Weblesers.

    Args:
        section: der ``web_reader``-Abschnitt.

    Returns:
        Das Zeitlimit in Sekunden; 240 ohne Angabe.

    Raises:
        LlmSettingsError: Der Wert ist keine positive Zahl.
    """
    raw = section.get("timeout_s")
    if raw is None or raw == "":
        return WEB_READER_DEFAULT_TIMEOUT_SECONDS
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.timeout_s muss eine Zahl sein",
            details=type(raw).__name__,
        )
    value = float(raw)
    if value <= 0:
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.timeout_s muss groesser als 0 sein",
            details=str(raw),
        )
    return value


def _web_reader_daily_limit_of(section: Mapping[str, Any]) -> int:
    """Liest das Tageslimit des Weblesers.

    Args:
        section: der ``web_reader``-Abschnitt.

    Returns:
        Die Obergrenze pro Kalendertag; 15 ohne Angabe.

    Raises:
        LlmSettingsError: Der Wert ist keine Ganzzahl im Bereich 1 bis 100.
    """
    raw = section.get("daily_limit")
    if raw is None or raw == "":
        return WEB_READER_DEFAULT_DAILY_LIMIT
    if not isinstance(raw, int) or isinstance(raw, bool):
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.daily_limit muss eine Ganzzahl sein",
            details=type(raw).__name__,
        )
    limit = int(raw)
    if not WEB_READER_DAILY_LIMIT_MIN <= limit <= WEB_READER_DAILY_LIMIT_MAX:
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.daily_limit ausserhalb des Erlaubten",
            details=(
                f"{limit}; erlaubt sind {WEB_READER_DAILY_LIMIT_MIN} bis "
                f"{WEB_READER_DAILY_LIMIT_MAX}"
            ),
        )
    return limit


def _web_reader_search_daily_limit_of(section: Mapping[str, Any]) -> int:
    """Liest das Tageslimit der KI-Portalsuchen (T73).

    Args:
        section: der ``web_reader``-Abschnitt.

    Returns:
        Die Obergrenze pro Kalendertag; 3 ohne Angabe.

    Raises:
        LlmSettingsError: Der Wert ist keine Ganzzahl im Bereich 1 bis 20.
    """
    raw = section.get("search_daily_limit")
    if raw is None or raw == "":
        return WEB_READER_DEFAULT_SEARCH_DAILY_LIMIT
    if not isinstance(raw, int) or isinstance(raw, bool):
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.search_daily_limit muss eine Ganzzahl sein",
            details=type(raw).__name__,
        )
    limit = int(raw)
    if not WEB_READER_SEARCH_DAILY_LIMIT_MIN <= limit <= WEB_READER_SEARCH_DAILY_LIMIT_MAX:
        raise LlmSettingsError(
            f"{WEB_READER_SECTION}.search_daily_limit ausserhalb des Erlaubten",
            details=(
                f"{limit}; erlaubt sind {WEB_READER_SEARCH_DAILY_LIMIT_MIN} bis "
                f"{WEB_READER_SEARCH_DAILY_LIMIT_MAX}"
            ),
        )
    return limit


def parse_web_reader_section(section: Mapping[str, Any]) -> WebReaderSettings:
    """Wandelt den rohen ``web_reader``-Abschnitt in gepruefte Einstellungen um.

    Args:
        section: der ``web_reader``-Abschnitt aus ``settings.json``.

    Returns:
        Die ``WebReaderSettings`` des Profils.

    Raises:
        LlmSettingsError: Pfad, Zeitlimit oder Tageslimit ist ungueltig; die
            Meldung nennt das betroffene Feld.
    """
    return WebReaderSettings(
        enabled=bool(section.get("enabled", WEB_READER_DEFAULT_ENABLED)),
        command=_web_reader_command_of(section),
        timeout_s=_web_reader_timeout_of(section),
        daily_limit=_web_reader_daily_limit_of(section),
        search_daily_limit=_web_reader_search_daily_limit_of(section),
    )


def load_profile_web_reader_settings(
    settings_path: Path | str,
) -> WebReaderSettings:
    """Liest die Webleser-Einstellungen; ein fehlender Abschnitt heisst aus.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.

    Returns:
        Die Einstellungen; ohne Abschnitt durchgehend deaktiviert. So bleiben
        alte Profile, die den Abschnitt nie hatten, unveraendert aus.

    Raises:
        LlmSettingsError: Der Abschnitt existiert, enthaelt aber ungueltige
            Angaben.
    """
    section = read_web_reader_section(settings_path)
    if section is None:
        return WebReaderSettings()
    return parse_web_reader_section(section)


def web_reader_section_to_dict(settings: WebReaderSettings) -> dict[str, Any]:
    """Die Webleser-Einstellungen als Abschnittsobjekt fuer die Datei.

    Args:
        settings: die Einstellungen des Profils.

    Returns:
        Objekt mit ``enabled``, ``command``, ``timeout_s``, ``daily_limit``
        und ``search_daily_limit``.
    """
    return {
        "enabled": settings.enabled,
        "command": settings.command,
        "timeout_s": settings.timeout_s,
        "daily_limit": settings.daily_limit,
        "search_daily_limit": settings.search_daily_limit,
    }


def save_profile_web_reader_settings(
    settings_path: Path | str, settings: WebReaderSettings
) -> Path:
    """Schreibt den ``web_reader``-Abschnitt zurueck in ``settings.json``.

    Alle uebrigen Schluessel der Datei (Profilname, ``llm``, ``gmail``) bleiben
    unveraendert erhalten. Der Abschnitt laeuft vor dem Schreiben noch einmal
    durch die Validierung; ein Tageslimit ausserhalb 1 bis 100 erreicht die
    Datei nicht.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.
        settings: die Einstellungen des Profils.

    Returns:
        Der Pfad, in dem geschrieben wurde.

    Raises:
        LlmSettingsError: eine Angabe ist ungueltig oder die bestehende Datei
            ist kein lesbares JSON-Objekt.
    """
    checked = parse_web_reader_section(web_reader_section_to_dict(settings))
    path = Path(settings_path)
    document: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise LlmSettingsError(
                f"{path.name} ist nicht lesbar", details=str(exc)
            ) from exc
        except json.JSONDecodeError as exc:
            raise LlmSettingsError(
                f"{path.name} ist keine gueltige JSON-Datei", details=str(exc)
            ) from exc
        if not isinstance(raw, dict):
            raise LlmSettingsError(
                f"{path.name} enthaelt kein JSON-Objekt", details=path.name
            )
        document = raw
    document[WEB_READER_SECTION] = web_reader_section_to_dict(checked)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def build_llm_provider_from_file(
    settings_path: Path | str, task: str
) -> tuple[ProfileLlmSettings, TaskProvider | None]:
    """Liest die Profileinstellungen und baut dazu den Provider der Aufgabe.

    Args:
        settings_path: Pfad zu ``settings.json`` des Profils.
        task: eine der Aufgaben aus ``KNOWN_TASKS``.

    Returns:
        Tuple ``(Einstellungen, Provider oder None)``. Der Provider ist nur
        vorhanden, wenn ``llm.enabled`` wahr ist und die Aufgabe einem Provider
        steht.

    Raises:
        LlmSettingsError: Der Abschnitt enthaelt ungueltige Angaben.
    """
    settings = load_profile_llm_settings(settings_path)
    return settings, build_llm_provider(settings, task)
