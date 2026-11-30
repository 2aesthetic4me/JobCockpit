"""Datei-Grenze fuer das lokale Kandidatenprofil (T06).

Das Profil ist eine lokale, nicht versionierte Konfiguration
(tasks/PHASE2.md: ``data/profile.json``, in ``.gitignore``). Diese Grenze
laedt und speichert die Datei mit praezisen, handlungsfaehigen Fehlermeldungen
und ermoeglicht so den spaeteren UI-Editor (T07), ohne dass fachliche Regeln
in der Datei-Lade-Schicht landen.

Es findet kein Netzwerkzugriff statt. Die Datei enthaelt personenbezogene
Daten und wird bewusst nicht eingecheckt.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jobcockpit.domain.candidate_profile import CandidateProfile

#: Standardpfad des Profils relativ zum Projekt-root (PHASE2.md).
DEFAULT_PROFILE_PATH = Path("data") / "profile.json"

#: Erlaubte Top-Level-Schluessel; unbekannte Schluessel sind Tippfehler und
#: werden abgelehnt, statt still ignoriert zu werden.
KNOWN_PROFILE_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "degrees",
        "credentials",
        "tools",
        "skills",
        "target_roles",
        "regions",
        "excluded_employers",
        "experience_years",
        "notes",
    }
)


class ProfileConfigError(Exception):
    """Fehler beim Lesen oder Schreiben der Profil-Konfiguration.

    Attribute:
        message: Menschlich lesbare Fehlerbeschreibung.
        details: Zusatzangabe (Dateipfad, unbekannte Schluessel, ...).
    """

    def __init__(self, message: str, details: str | None = None) -> None:
        """Initialisiert den Fehler mit Meldung und optionalen Details.

        Args:
            message: Fehlerbeschreibung fuer den Nutzer.
            details: Ergaenzende Angabe oder None.
        """
        super().__init__(message if details is None else f"{message}: {details}")
        self.message = message
        self.details = details


def _reject_unknown_keys(payload: dict[str, Any], path: Path) -> None:
    """Lehnt unbekannte Top-Level-Schluessel der Profildatei ab.

    Args:
        payload: Gelesenes JSON-Objekt.
        path: Dateipfad fuer die Fehlermeldung.

    Raises:
        ProfileConfigError: Bei mindestens einem unbekannten Schluessel.
    """
    unknown = sorted(set(payload) - KNOWN_PROFILE_KEYS)
    if unknown:
        raise ProfileConfigError(
            "Profildatei enthaelt unbekannte Schluessel",
            details=f"{path} -> {', '.join(unknown)}",
        )


def load_candidate_profile(path: Path | None = None) -> CandidateProfile:
    """Liest das Kandidatenprofil aus einer JSON-Datei.

    Args:
        path: Profildatei; Standard ist ``data/profile.json``.

    Returns:
        Das validierte Kandidatenprofil.

    Raises:
        ProfileConfigError: Wenn die Datei fehlt, nicht lesbar ist, kein
            JSON-Objekt enthaelt, unbekannte Schluessel enthaelt oder ein
            Feld fachlich ungueltig ist.
    """
    target = DEFAULT_PROFILE_PATH if path is None else path
    if not target.exists():
        raise ProfileConfigError(
            "Kandidatenprofil fehlt",
            details=(
                f"{target}; bitte anlegen (Vorlage: Schluessel "
                f"{', '.join(sorted(KNOWN_PROFILE_KEYS))})"
            ),
        )
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileConfigError(
            "Kandidatenprofil konnte nicht gelesen werden",
            details=f"{target} ({exc.strerror or exc})",
        ) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProfileConfigError(
            "Kandidatenprofil ist kein gueltiges JSON",
            details=f"{target} Zeile {exc.lineno}, Spalte {exc.colno}",
        ) from exc
    if not isinstance(payload, dict):
        raise ProfileConfigError(
            "Kandidatenprofil muss ein JSON-Objekt sein",
            details=f"{target}; gefunden {type(payload).__name__}",
        )
    _reject_unknown_keys(payload, target)
    try:
        return CandidateProfile.from_dict(payload)
    except (ValueError, TypeError) as exc:
        raise ProfileConfigError(
            "Kandidatenprofil ist fachlich ungueltig", details=str(exc)
        ) from exc


def save_candidate_profile(
    profile: CandidateProfile, path: Path | None = None
) -> Path:
    """Schreibt das Kandidatenprofil als JSON (UI-Editor, T07).

    Die Datei liegt ausschliesslich unter dem Profilpfad; Excel-Dateien des
    Nutzers werden von dieser Funktion nie beruehrt.

    Args:
        profile: Das zu speichernde Profil.
        path: Zieldatei; Standard ist ``data/profile.json``.

    Returns:
        Der Pfad der geschriebenen Datei.

    Raises:
        ProfileConfigError: Wenn das Ziel eine bestehende Excel-Datei ist oder
            die Datei nicht geschrieben werden kann.
    """
    target = DEFAULT_PROFILE_PATH if path is None else path
    if target.suffix.lower() in (".xlsx", ".xlsm", ".csv"):
        raise ProfileConfigError(
            "Kandidatenprofil darf nicht in eine Tabellen-Datei geschrieben "
            "werden",
            details=str(target),
        )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise ProfileConfigError(
            "Kandidatenprofil konnte nicht geschrieben werden",
            details=f"{target} ({exc.strerror or exc})",
        ) from exc
    return target
