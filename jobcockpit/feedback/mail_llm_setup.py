"""Profilbasierte LLM-Klassifikation fuer Mails (T38, seit T50 geteilt).

Die Mail-Klassifikation nutzt optional ein LLM. Der Gateway wird nur dann
gebaut, wenn beide Bedingungen erfuellt sind:

1. Das Profil beschreibt in ``settings.json`` einen OpenAI-kompatiblen
   Anbieter (Abschnitt ``llm`` mit ``enabled``, ``base_url``, ``model``).
2. Die Datenschutz-Freigabe fuer die Mail-Klassifikation ist im selben
   Abschnitt gesetzt (``mail_classification`` wahr).

Fehlt eines davon, liefert die Funktion ``None`` und der Kern klassifiziert
nach den lokalen Regeln. Das Lesen und Pruefen des ``llm``-Abschnitts ist
seit T50 in ``jobcockpit.llm.profile_settings`` gebuendelt; diese Funktion
nutzt dieselbe Fabrik wie die Eignungsanalyse. Seit T56 steht die
Mail-Klassifikation auf einem benannten Provider; steht die Aufgabe auf
``aus``, bleibt die Klassifikation lokal. Es werden keine Schluessel
gelesen; der Schluessel bleibt in der konfigurierten Umgebungsvariable.

Erwarteter ``llm``-Abschnitt in ``settings.json`` (neues Format)::

    "llm": {
      "enabled": true,
      "providers": {
        "strata": {
          "type": "openai_compatible",
          "base_url": "http://141.87.16.39:8080/v1",
          "model": "ein-modellname",
          "api_key_env": "OPTIONALE_UMGEBUNGSVARIABLE"
        }
      },
      "tasks": {"mail_classification": "strata"}
    }

Das alte Format (``mail_classification``-Schalter mit ``base_url`` und
``model`` im Abschnitt) wird unveraendert weiter gelesen.
"""
from __future__ import annotations

import logging
from pathlib import Path

from jobcockpit.feedback.classification import (
    MAIL_CLASSIFICATION_TASK,
    MailClassificationGateway,
)
from jobcockpit.feedback.llm_provider import OpenAiMailClassifier
from jobcockpit.llm.exceptions import LlmSettingsError
from jobcockpit.llm.privacy import PrivacyGate
from jobcockpit.llm.profile_settings import (
    MAIL_CLASSIFICATION_FLAG,
    SETTINGS_FILENAME,
    build_llm_provider,
    load_profile_llm_settings,
)

__all__ = [
    "AUDIT_DIRNAME",
    "MODE_LLM",
    "MODE_LOCAL",
    "SETTINGS_FILENAME",
    "build_profile_mail_classifier",
]

#: Unterordner des Profilprofils fuer das LLM-Audit-Log.
AUDIT_DIRNAME = "llm_audit"

#: Anzeigetext, wenn mit lokalen Regeln klassifiziert wird.
MODE_LOCAL = "Klassifikation: lokale Regeln"
#: Anzeigetext, wenn die LLM-Klassifikation aktiv ist.
MODE_LLM = "Klassifikation: LLM-Unterstuetzung aktiv"


def build_profile_mail_classifier(
    settings_path: Path | str,
) -> tuple[MailClassificationGateway | None, str]:
    """Baut den Mail-Klassifikator aus den Profileinstellungen.

    Args:
        settings_path: ``settings.json`` des aktiven Profils.

    Returns:
        Tuple ``(Gateway oder None, Anzeigetext der aktiven Art)``. Der
        Gateway ist nur vorhanden, wenn Anbieter konfiguriert ist UND die
        Mail-Datenschutzfreigabe im Profil gesetzt ist. Eine ungueltige
        Profilangabe fuehrt nachweisbar zur lokalen Klassifikation und wird
        protokolliert; sie laesst das Programm nicht scheitern.
    """
    path = Path(settings_path)
    try:
        settings = load_profile_llm_settings(path)
        if not settings.is_feature_enabled(MAIL_CLASSIFICATION_FLAG):
            return None, MODE_LOCAL
        provider = build_llm_provider(settings, MAIL_CLASSIFICATION_TASK)
    except LlmSettingsError as exc:
        # Grenzadapter: Eine ungueltige Profilangabe darf das Programm nicht
        # starten lassen; sie fuehrt nachweisbar zur lokalen Klassifikation.
        logging.getLogger(__name__).warning(
            "LLM-Profilkonfiguration ungueltig (%s); lokale Klassifikation aktiv",
            exc,
        )
        return None, MODE_LOCAL
    if provider is None:
        return None, MODE_LOCAL
    gate = PrivacyGate(audit_dir=path.parent / AUDIT_DIRNAME)
    classifier = OpenAiMailClassifier(provider)
    gateway = MailClassificationGateway(provider=classifier, privacy_gate=gate)
    gate.set_feature_enabled(MAIL_CLASSIFICATION_TASK, True)
    return gateway, MODE_LLM
