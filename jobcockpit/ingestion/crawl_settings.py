"""Crawl-Einstellungen als lokale JSON-Datei (T35, T55).

Das Crawl-Verhalten enthaelt zwei Stellschrauben, die dem Nutzer wichtig
sind:

- sollen nur Stellen, die ein aktives Suchprofil treffen, als Bewerbungen
  in die Jobliste uebernommen werden ('Nur Treffer aktiver
  Suchprofile uebernehmen', Standard: an);
- welche Stellenarten gar nicht uebernommen werden ('Nicht
  uebernehmen: Praktikum, Ausbildung, Duales Studium', T55).

Die Einstellung gehoert zum Profil des Nutzers, nicht zur versionierten
Datenbank, und liegt deshalb als kleine JSON-Datei neben der Datenbank
(gleiche Konvention wie ``profile.json`` und ``form_fields.json``).

Diese Grenze ist die einzige Lese-/Schreibstelle fuer die Datei. Ein fehlender
Dateiinhalt bedeutet 'Standard'; eine beschadigte Datei ist ein expliziter
Fehler mit handlungsfaehigem Hinweis und wird nicht stillschweigend
ueberschrieben.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from jobcockpit.matching.job_type import (
    DEFAULT_EXCLUDED_JOB_TYPES,
    EXCLUDABLE_JOB_TYPES,
    JobType,
    job_type_from_name,
)

#: Dateiname der Einstellung; der Presenter legt sie neben der Datenbank an.
CRAWL_SETTINGS_FILENAME = "crawl_settings.json"

#: Schluessel der Einstellungen (versionsstabile Dateischluessel).
ADOPT_ONLY_MATCHED_KEY = "adopt_only_matched"
EXCLUDED_JOB_TYPES_KEY = "excluded_job_types"


class CrawlSettingsError(Exception):
    """Die Crawl-Einstellungsdatei kann nicht gelesen oder geschrieben werden.

    Attribute:
        message: Kurzbeschreibung fuer die UI-Meldung.
        details: Zusatzhinweis (Pfad, Fehlerursache) oder leer.
    """

    def __init__(self, message: str, details: str = "") -> None:
        """Initialisiert die Meldung mit optionalem Detailtext.

        Args:
            message: Kurzbeschreibung des Fehlers.
            details: handlungsfaehiger Zusatzhinweis oder leer.
        """
        super().__init__(message)
        self.message = message
        self.details = details


@dataclass(frozen=True)
class CrawlSettings:
    """Vom Nutzer beeinflussbares Crawl-Uebernahmeverhalten.

    Attribute:
        adopt_only_matched: True (Standard) uebernimmt nur Stellen, die ein
            aktives Suchprofil treffen; nicht passende Stellen werden nur
            im Laufbericht gezaehlt. False uebernimmt jede neu gefundene
            Stelle als Bewerbung mit Status 'Neu gefunden'.
        excluded_job_types: Namen der Stellenarten, die nicht uebernommen
            werden, z. B. ``("PRAKTIKUM", "AUSBILDUNG")``. Gueltige Namen
            sind die Mitglieder von
            :attr:`jobcockpit.matching.job_type.EXCLUDABLE_JOB_TYPES`;
            voreingestellt sind Praktika, Ausbildungsstellen und duale
            Studienplaetze ausgeschlossen.
    """

    adopt_only_matched: bool = True
    excluded_job_types: tuple[str, ...] = DEFAULT_EXCLUDED_JOB_TYPES

    def to_dict(self) -> dict[str, object]:
        """Liefert das JSON-Abbild der Einstellung (stabile Schluessel).

        Returns:
            Mapping mit allen Dateischluesseln.
        """
        return {
            ADOPT_ONLY_MATCHED_KEY: self.adopt_only_matched,
            EXCLUDED_JOB_TYPES_KEY: list(self.excluded_job_types),
        }

    def excluded_types(self) -> tuple[JobType, ...]:
        """Liefert die ausgeschlossenen Stellenarten als Aufzaehlung.

        Returns:
            Stellenarten in Pflege-Reihenfolge der Einstellungsliste.
        """
        wanted = {name for name in self.excluded_job_types}
        return tuple(job_type for job_type in EXCLUDABLE_JOB_TYPES if job_type.name in wanted)


def default_crawl_settings() -> CrawlSettings:
    """Liefert die Standard-Einstellung (nur Profil-Treffer uebernehmen).

    Returns:
        CrawlSettings mit ``adopt_only_matched=True`` und den
        voreingestellten ausgeschlossenen Stellenarten.
    """
    return CrawlSettings()


def _read_excluded_job_types(payload: dict[str, object], path: Path) -> tuple[str, ...]:
    """Liest und prueft den Schluessel ``excluded_job_types``.

    Args:
        payload: gelesenes JSON-Objekt.
        path: Dateipfad fuer die Fehlermeldung.

    Returns:
        Namen der ausgeschlossenen Stellenarten ohne Duplikate; fehlt der
        Schluessel, die Standardwerte.

    Raises:
        CrawlSettingsError: kein Feld aus Strings oder ein unbekannter
            Stellenarten-Name (auch 'REGULAER' ist kein Ausschluss).
    """
    value = payload.get(EXCLUDED_JOB_TYPES_KEY)
    if value is None:
        return DEFAULT_EXCLUDED_JOB_TYPES
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CrawlSettingsError(
            f"Wert '{EXCLUDED_JOB_TYPES_KEY}' muss eine Liste von Stellenarten sein",
            details=f"{path}; gefunden {value!r}.",
        )
    allowed = ", ".join(job_type.name for job_type in EXCLUDABLE_JOB_TYPES)
    names: list[str] = []
    for item in value:
        job_type = job_type_from_name(item)
        if job_type is None or job_type not in EXCLUDABLE_JOB_TYPES:
            raise CrawlSettingsError(
                f"Unbekannte Stellenart in '{EXCLUDED_JOB_TYPES_KEY}'",
                details=f"{path}; '{item}' ist nicht ausschliessbar "
                f"(erlaubt: {allowed}).",
            )
        if job_type.name not in names:
            names.append(job_type.name)
    return tuple(names)


def load_crawl_settings(path: Path) -> CrawlSettings:
    """Liest die Crawl-Einstellung aus einer JSON-Datei.

    Args:
        path: Dateipfad (z. B. ``data/crawl_settings.json``).

    Returns:
        Die gelesene Einstellung; fehlt die Datei, die Standardwerte.

    Raises:
        CrawlSettingsError: Datei nicht lesbar, kein JSON, kein Objekt,
            ein Schluesselwert ist keine Wahrheit oder ein
            Stellenarten-Name ist unbekannt. Die Datei wird dabei nicht
            veraendert.
    """
    if not path.exists():
        return default_crawl_settings()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CrawlSettingsError(
            "Crawl-Einstellungen konnten nicht gelesen werden",
            details=f"{path} ({exc.strerror or exc})",
        ) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CrawlSettingsError(
            "Crawl-Einstellungen sind kein gueltiges JSON",
            details=f"{path} Zeile {exc.lineno}, Spalte {exc.colno}; "
            "bitte Datei loeschen, dann gelten die Standardwerte.",
        ) from exc
    if not isinstance(payload, dict):
        raise CrawlSettingsError(
            "Crawl-Einstellungen müssen ein JSON-Objekt sein",
            details=f"{path}; gefunden {type(payload).__name__}.",
        )
    typed_payload: dict[str, object] = dict(payload)
    excluded = _read_excluded_job_types(typed_payload, path)
    value = typed_payload.get(ADOPT_ONLY_MATCHED_KEY)
    if value is None:
        return CrawlSettings(excluded_job_types=excluded)
    if not isinstance(value, bool):
        raise CrawlSettingsError(
            "Wert 'adopt_only_matched' muss wahr oder falsch sein",
            details=f"{path}; gefunden {value!r}.",
        )
    return CrawlSettings(adopt_only_matched=value, excluded_job_types=excluded)


def save_crawl_settings(settings: CrawlSettings, path: Path) -> None:
    """Schreibt die Crawl-Einstellung als JSON-Datei.

    Args:
        settings: die zu speichernde Einstellung.
        path: Zieldatei (wird bei Bedarf im Elternverzeichnis angelegt).

    Returns:
        None.

    Raises:
        CrawlSettingsError: Verzeichnis oder Datei nicht schreibbar.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(settings.to_dict(), ensure_ascii=False, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise CrawlSettingsError(
            "Crawl-Einstellungen konnten nicht gespeichert werden",
            details=f"{path} ({exc.strerror or exc})",
        ) from exc
