"""Lokale Personalkonfiguration fuer ``felder.json`` (T12).

Das Bewerbungsordner-Set enthaelt ``felder.json`` mit den Angaben, die der
Nutzer in Bewerbungsformularen manuell einträgt: Name, Anschrift, Kontakt,
fruehester Eintritt, Gehaltsvorstellung, Links und Anrede. Diese Werte sind
personenbezogen und liegen deshalb bewusst **nicht** in der Datenbank und
**nicht** im Kandidatenprofil des LLM-Layers, sondern in einer eigenen, lokal
nicht versionierten Datei (``data/form_fields.json``).

Das Modul prueft Schluessel und Werte streng, damit Tippfehler sichtbar
werden, statt dass ein Formular halbe Angaben bekommt. Es findet kein
Netzwerkzugriff statt; es wird nichts abgeschickt und kein Formular ausgefuellt.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from jobcockpit.application_pack.exceptions import FormFieldsError

#: Standardpfad der Personalkonfiguration relativ zum Projekt-root.
DEFAULT_FORM_FIELDS_PATH = Path("data") / "form_fields.json"

#: Reihenfolge und Lesbar-Labels der Felder fuer UI und ``felder.json``.
FORM_FIELD_LABELS: tuple[tuple[str, str], ...] = (
    ("name", "Name"),
    ("anrede", "Anrede"),
    ("strasse", "Strasse"),
    ("plz_ort", "PLZ und Ort"),
    ("telefon", "Telefon"),
    ("email", "E-Mail"),
    ("fruehester_eintritt", "Fruehester Eintritt"),
    ("gehaltsvorstellung", "Gehaltsvorstellung"),
    ("linkedin", "LinkedIn"),
    ("github", "GitHub"),
    ("website", "Website"),
)

#: Erlaubte Schluessel; unbekannte Schluessel sind Tippfehler.
KNOWN_FORM_FIELD_KEYS: frozenset[str] = frozenset(
    key for key, _ in FORM_FIELD_LABELS
)

#: Label zu einem Schluessel.
_LABEL_BY_KEY: dict[str, str] = dict(FORM_FIELD_LABELS)


@dataclass(frozen=True)
class FormFields:
    """Ausfuellbare Personalfelder mit stabilen Schluesseln und Labels.

    Args:
        values: Schluessel -> Wert; fehlende Schluesselzaehlen als leer.
        source_path: Pfad, aus dem die Werte gelesen wurden (leer vor dem
            ersten Speichern oder bei einem Template).
    """

    values: dict[str, str] = field(default_factory=dict)
    source_path: str = ""

    def label_for(self, key: str) -> str:
        """Liefert das lesbare Label eines Schluessels.

        Args:
            key: Feldschluessel, z. B. ``gehaltsvorstellung``.

        Returns:
            Label; bei unbekannten Schluesseln der Schluessel selbst.
        """
        return _LABEL_BY_KEY.get(key, key)

    def ordered_items(self) -> tuple[tuple[str, str, str], ...]:
        """Liefert (Schluessel, Label, Wert) in Anzeigereihenfolge.

        Returns:
            Tuple aller bekannten Felder, unbekannte am Ende.
        """
        known = [
            (key, _LABEL_BY_KEY[key], self.values.get(key, ""))
            for key, _ in FORM_FIELD_LABELS
        ]
        extra = sorted(set(self.values) - KNOWN_FORM_FIELD_KEYS)
        known.extend((key, key, self.values[key]) for key in extra)
        return tuple(known)

    def missing_labels(self) -> tuple[str, ...]:
        """Liefert die Labels der noch leeren Felder.

        Returns:
            Labels in Anzeigereihenfolge; leer, wenn alles gefuellt ist.
        """
        return tuple(
            label
            for key, label, value in self.ordered_items()
            if key in KNOWN_FORM_FIELD_KEYS and not value.strip()
        )

    def to_dict(self) -> dict[str, str]:
        """Serialisiert die Werte als reines Text-dict."""
        return dict(self.values)


def template_form_fields() -> FormFields:
    """Erzeugt eine vollstaendig leere Feldvorlage in fester Reihenfolge.

    Returns:
        ``FormFields`` mit jedem bekannten Schluessel als leeren Wert.
    """
    return FormFields(values={key: "" for key, _ in FORM_FIELD_LABELS})


def parse_form_fields(
    payload: Mapping[str, Any], *, source_path: str = ""
) -> FormFields:
    """Validiert ein gelesenes JSON-Objekt zu ``FormFields``.

    Args:
        payload: gelesenes Objekt mit den Feldschluesseln.
        source_path: Pfad der Quelle fuer spaetere Fehlermeldungen.

    Returns:
        Die validierten Felder; unbekannte Schluessel werden abgelehnt.

    Raises:
        FormFieldsError: Bei unbekannten Schluesseln oder Nicht-Text-Werten.
    """
    unknown = sorted({str(key) for key in payload} - KNOWN_FORM_FIELD_KEYS)
    if unknown:
        raise FormFieldsError(
            "Personalkonfiguration enthaelt unbekannte Felder",
            details=f"{source_path or DEFAULT_FORM_FIELDS_PATH} -> "
            f"{', '.join(unknown)}",
        )
    values: dict[str, str] = {}
    for key, _ in FORM_FIELD_LABELS:
        raw = payload.get(key, "")
        if raw is None:
            values[key] = ""
            continue
        if not isinstance(raw, str):
            raise FormFieldsError(
                f"Feld '{key}' muss ein Text sein",
                details=f"{source_path or DEFAULT_FORM_FIELDS_PATH}: "
                f"{type(raw).__name__}",
            )
        values[key] = raw.strip()
    return FormFields(values=values, source_path=source_path)


def load_form_fields(path: Path | None = None) -> FormFields:
    """Liest die Personalkonfiguration aus einer JSON-Datei.

    Args:
        path: Konfigurationsdatei; Standard ist ``data/form_fields.json``.

    Returns:
        Die validierten Felder.

    Raises:
        FormFieldsError: Wenn die Datei fehlt, nicht lesbar ist, kein
            JSON-Objekt enthaelt oder ein Feld ungueltig ist.
    """
    target = DEFAULT_FORM_FIELDS_PATH if path is None else path
    if not target.exists():
        raise FormFieldsError(
            "Personalkonfiguration fehlt",
            details=(
                f"{target}; bitte anlegen (Felder: "
                f"{', '.join(key for key, _ in FORM_FIELD_LABELS)})"
            ),
        )
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise FormFieldsError(
            "Personalkonfiguration konnte nicht gelesen werden",
            details=f"{target} ({exc.strerror or exc})",
        ) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FormFieldsError(
            "Personalkonfiguration ist kein gueltiges JSON",
            details=f"{target} Zeile {exc.lineno}, Spalte {exc.colno}",
        ) from exc
    if not isinstance(payload, dict):
        raise FormFieldsError(
            "Personalkonfiguration muss ein JSON-Objekt sein",
            details=f"{target}; gefunden {type(payload).__name__}",
        )
    return parse_form_fields(payload, source_path=str(target))


def save_form_fields(fields: FormFields, path: Path | None = None) -> Path:
    """Schreibt die Personalkonfiguration als JSON.

    Args:
        fields: die zu speichernden Felder.
        path: Zieldatei; Standard ist ``data/form_fields.json``.

    Returns:
        Der Pfad der geschriebenen Datei.

    Raises:
        FormFieldsError: Wenn das Ziel eine Tabellen-Datei ist oder die Datei
            nicht geschrieben werden kann.
    """
    target = DEFAULT_FORM_FIELDS_PATH if path is None else path
    if target.suffix.lower() in (".xlsx", ".xlsm", ".csv"):
        raise FormFieldsError(
            "Personalkonfiguration darf nicht in eine Tabellen-Datei "
            "geschrieben werden",
            details=str(target),
        )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(fields.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise FormFieldsError(
            "Personalkonfiguration konnte nicht geschrieben werden",
            details=f"{target} ({exc.strerror or exc})",
        ) from exc
    return target


def fields_json_text(
    fields: FormFields | None,
    *,
    route: str = "",
    url: str = "",
    deadline: str = "",
) -> str:
    """Erzeugt den Inhalt von ``felder.json`` fuer einen Bewerbungsordner.

    Die Datei ist eine Ausfuellhilfe: sie wird nur lokal gespeichert, versendet
    nichts und fuellt keine Formular aus. Unbekannte Werte bleiben leer und
    werden zusaetzlich in ``fehlend`` ausgewiesen, statt erfunden zu werden.

    Args:
        fields: Personalkonfiguration oder None (dann alles leer).
        route: erkannte Bewerbungsroute, z. B. ``E-Mail``.
        url: exakte Anzeige-URL der Stelle.
        deadline: Bewerbungsfrist als ISO-Datum, leer wenn unbekannt.

    Returns:
        JSON-Text mit sortierten Schluesseln.
    """
    active = fields if fields is not None else template_form_fields()
    payload: dict[str, Any] = {
        "felder": {
            key: {
                "label": active.label_for(key),
                "wert": active.values.get(key, ""),
            }
            for key, _ in FORM_FIELD_LABELS
        },
        "bewerbungsweg": route,
        "anzeigen_url": url,
        "frist": deadline,
        "fehlend": list(active.missing_labels()),
        "hinweis": (
            "Ausfuellhilfe: JobCockpit verschickt nichts und fuellt keine "
            "Formulare aus. Bitte Werte pruefen und selbst eintragen."
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
