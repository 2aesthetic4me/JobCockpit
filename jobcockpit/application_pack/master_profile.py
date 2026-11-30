"""Master-JSON des Lebenslaufs als einzige Quelle fuer Kandidatenaussagen (T11).

Das Master-JSON (``CV_Masterprofil_DE_v4.json`` bzw. ``..._EN_v1.json``) ist
die verbindliche, vom Kandidaten gepflegte Faktenbasis. Der Anschreiben- und
CV-Wrapper prueft alle Behauptungen ausschliesslich gegen dieses JSON und
gegen den Evidence Ledger; erfundene Werkzeuge, Zahlen oder Taetigkeiten
werden abgelehnt.

Personenbezogene Werte werden hier nur strukturell verarbeitet: noetig sind
die Schluessel und ein normalisierter Textkorpus fuer die Deckungspruefung.
Dieses Modul liest niemals PDFs, Bilder oder die echten Vorlagendateien;
getestet wird mit synthetischen Mini-Master-JSONs in Temp-Ordnern.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from jobcockpit.application_pack.cv_selection import CvLanguage
from jobcockpit.application_pack.exceptions import ApplicationPackError

#: Pflichtschluessel des Master-JSON (Struktur der CV-Renderer).
MASTER_REQUIRED_KEYS: tuple[str, ...] = (
    "profile",
    "experience",
    "education",
    "competencies",
    "tools",
)

#: Erlaubte Master-Bereiche fuer Beleg-Referenzen ``master:<bereich>:<index>``.
_MASTER_REF_SECTIONS: tuple[str, ...] = (
    "experience",
    "education",
    "competencies",
    "tools",
)

# Zahlen im normalisierten Text: Ziffernfolgen, optional mit Dezimaltrenner.
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")

# Referenzgrammatik: master:profile, master:experience:2, master:tools:0.
_MASTER_REF_RE = re.compile(r"^master:(profile|experience|education|competencies|tools)(?::(\d+))?$")


# Explizite deutsche Umlautfaltung vor dem ASCII-Entfallen, damit "ae"/"ä"
# dieselbe Normalform bekommen (NFKD allein wuerde Akzente nur entfernen).
_TRANSLITERATION = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
        "ß": "ss",
    }
)


def normalize_text(value: str) -> str:
    """Normalisiert Text fuer die deterministische Deckungspruefung.

    Kleinbuchstaben, Umlautfaltung (ae/oe/ue/ss) und zusammengefasste
    Leerzeichen, damit ``Fertigung`` und ``fertigung `` gleich behandelt
    werden. Rechtschreibung wird bewusst nicht korrigiert.

    Args:
        value: Beliebiger Text.

    Returns:
        Normalisierte Form des Textes.
    """
    folded = unicodedata.normalize("NFKD", value.translate(_TRANSLITERATION))
    ascii_text = folded.encode("ascii", "ignore").decode("ascii")
    return " ".join(ascii_text.lower().split())


def extract_numbers(value: str) -> frozenset[str]:
    """Extrahiert normalisierte Zahlen aus Text.

    Dezimaltrenner werden auf ``.`` genormt, damit ``3,5`` und ``3.5``
    dieselbe Zahl ergeben. Jahreszahlen und Mengen erscheinen als ihre
    Ziffernfolge.

    Args:
        value: Beliebiger Text.

    Returns:
        Menge der normalisierten Zahlen als Strings.
    """
    numbers: set[str] = set()
    for match in _NUMBER_RE.finditer(value):
        numbers.add(match.group(0).replace(",", "."))
    return frozenset(numbers)


@dataclass(frozen=True)
class CvMasterProfile:
    """Unveraenderliches Master-JSON plus normalisierten Deckungsvorrat.

    Attribute:
        language: Sprache des Masterprofils (DE oder EN).
        data: Vollstaendige Master-Daten (Originalwerte, unveraendert).
        corpus_text: Normalisierter Gesamttext aller Masterwerte fuer die
            Werkzeug-/Taetigkeitspruefung.
        corpus_numbers: Alle im Master-JSON vorkommenden Zahlen.
    """

    language: CvLanguage
    data: Mapping[str, Any]
    corpus_text: str
    corpus_numbers: frozenset[str]

    def section_length(self, section: str) -> int:
        """Liefert die Anzahl Eintraege eines Master-Bereichs.

        Args:
            section: Bereichsname (experience, education, competencies,
                tools).

        Returns:
            Anzahl der Listeneintraege.

        Raises:
            ApplicationPackError: Unbekannter Bereich oder Liste fehlt.
        """
        if section not in _MASTER_REF_SECTIONS:
            raise ApplicationPackError(
                "unbekannter Master-Bereich", details=section
            )
        entries = self.data.get(section)
        if not isinstance(entries, list):
            raise ApplicationPackError(
                "Master-Bereich ist keine Liste", details=section
            )
        return len(entries)

    def resolve_ref(self, ref: str) -> bool:
        """True, wenn ``ref`` auf einen existierenden Master-Eintrag zeigt.

        Erlaubt sind ``master:profile`` sowie ``master:<bereich>:<index>``
        mit gueltigem Index. Andere Referenzformen (Ledger-IDs) werden mit
        False beantwortet; die zustaendige Stelle prueft dann den Ledger.

        Args:
            ref: Referenzzeichenkette aus einem Absatz.

        Returns:
            True nur bei bekanntem Master-Eintrag.
        """
        match = _MASTER_REF_RE.match(ref.strip())
        if match is None:
            return False
        section, index_text = match.group(1), match.group(2)
        if section == "profile":
            return index_text is None
        if index_text is None:
            return False
        try:
            index = int(index_text)
        except ValueError:
            return False
        return 0 <= index < self.section_length(section)


def _iter_strings(value: Any) -> list[str]:
    """Sammelt alle Strings in einer verschachtelten JSON-Struktur.

    Args:
        value: Beliebiger JSON-Wert.

    Returns:
        Liste aller gefundenen Strings (Reihenfolge folgen der Struktur).
    """
    found: list[str] = []
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            found.extend(_iter_strings(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_iter_strings(item))
    return found


def parse_master_profile(payload: Mapping[str, Any], language: CvLanguage) -> CvMasterProfile:
    """Validiert ein Master-JSON und baut den Deckungsvorrat auf.

    Args:
        payload: Geladener Master-JSON-Inhalt.
        language: Sprache des Profils.

    Returns:
        Validierte ``CvMasterProfile``.

    Raises:
        ApplicationPackError: Pflichtschluessel fehlen oder haben falsche
            Typen (profile: str, uebrige: Listen).
    """
    if not isinstance(payload, Mapping):
        raise ApplicationPackError(
            "Master-Profil ist kein JSON-Objekt",
            details=type(payload).__name__,
        )
    missing = [key for key in MASTER_REQUIRED_KEYS if key not in payload]
    if missing:
        raise ApplicationPackError(
            "Master-Profil fehlen Pflichtschluessel", details=", ".join(missing)
        )
    if not isinstance(payload["profile"], str) or not payload["profile"].strip():
        raise ApplicationPackError(
            "Master-Profil 'profile' muss ein nicht leerer Text sein"
        )
    for key in ("experience", "education", "competencies", "tools"):
        if not isinstance(payload[key], list):
            raise ApplicationPackError(
                f"Master-Profil '{key}' muss eine Liste sein"
            )
    strings = _iter_strings(payload)
    corpus_text = " ".join(normalize_text(s) for s in strings)
    corpus_numbers: set[str] = set()
    for s in strings:
        corpus_numbers |= extract_numbers(s)
    return CvMasterProfile(
        language=language,
        data=dict(payload),
        corpus_text=corpus_text,
        corpus_numbers=frozenset(corpus_numbers),
    )


def load_master_profile(path: Path, language: CvLanguage) -> CvMasterProfile:
    """Liest ein Master-JSON von der Festplatte und validiert es.

    Args:
        path: Pfad zur Master-JSON-Datei.
        language: Sprache des Profils (DE oder EN).

    Returns:
        Validierte ``CvMasterProfile``.

    Raises:
        ApplicationPackError: Datei fehlt, ist kein JSON oder verletzt die
            Struktur (Details in parse_master_profile).
    """
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApplicationPackError(
            "Master-Profil konnte nicht gelesen werden", details=str(path)
        ) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApplicationPackError(
            "Master-Profil ist kein gueltiges JSON", details=f"{path}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ApplicationPackError(
            "Master-Profil ist kein JSON-Objekt", details=str(path)
        )
    return parse_master_profile(payload, language)
