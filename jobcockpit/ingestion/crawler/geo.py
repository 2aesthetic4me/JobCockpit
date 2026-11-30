"""Lokalisierung von Stellenanzeigen: Laendercode aus Ortsangaben.

Die Jobboersen fuehren den Einsatzort sehr unterschiedlich: die
Arbeitsagentur liefert ein strukturiertes ``land``-Feld ("DEUTSCHLAND"),
SuccessFactors-RSS haengt den Ort als freie Klammergruppe an den Titel an
("(Munich, BY, DE, 80809)", "(Jinan City 2, CN)") und SmartRecruiters nutzt
einen kleinen Laendercode ("de"). T34 verlangt, dass bei voreingestelltem
Laenderfilter DE nur Stellen mit Deutschlandbezug in die Pipeline gelangen
und auslaendische zaehlbar verworfen werden.

Dieses Modul bildet die gemeinsame, getrennt testbare Grenze:

- :func:`normalize_country` macht aus Laendernamen, ISO-Codes (2/3) und
  deutschen Schreibweisen einen stabilen Grossbuchstaben-ISO2-Code.
- :func:`country_from_location` liest den Laendercode aus einer freien
  Ortsangabe und ist bewusst zurueckhaltend: ohne eindeutigen Treffer wird
  ``None`` zurueckgegeben, damit nichts unnoetig verschwindet.
"""

from __future__ import annotations

import re
from typing import Final

#: Europaweite Suche inklusive UK, Schweiz und EWR; unbekannte Laender
#: bleiben gemaess is_within_countries als pruefbeduerftig zugelassen.
EUROPEAN_COUNTRIES: Final[tuple[str, ...]] = (
    "AL", "AT", "BA", "BE", "BG", "CH", "CY", "CZ", "DE", "DK", "EE",
    "ES", "FI", "FR", "GB", "GR", "HR", "HU", "IE", "IS", "IT", "LI",
    "LT", "LU", "LV", "MD", "ME", "MK", "MT", "NL", "NO", "PL", "PT",
    "RO", "RS", "SE", "SI", "SK", "UA", "XK",
)

#: Deutsche Laenderbezeichnungen, die als Deutschland gelten.
_GERMAN_NAMES: Final[frozenset[str]] = frozenset(
    {
        "de",
        "deu",
        "germany",
        "deutschland",
        "german",
    }
)

#: Haeufige Laender der DACH-nahe besetzten Technikprofile, als ISO2.
_KNOWN_COUNTRIES: Final[frozenset[str]] = frozenset(
    {
        "AT",
        "AL", "BA", "CY", "EE", "GR", "IS", "LI", "LU", "LV", "MD", "ME", "MK", "MT", "NO", "RS", "UA", "XK",
        "AU",
        "BE",
        "BG",
        "CH",
        "CN",
        "CZ",
        "DE",
        "DK",
        "ES",
        "FI",
        "FR",
        "GB",
        "HR",
        "HU",
        "IE",
        "IN",
        "IT",
        "JP",
        "KR",
        "LT",
        "MX",
        "NL",
        "PL",
        "PT",
        "RO",
        "SE",
        "SI",
        "SK",
        "US",
    }
)

#: Laendernamen (englisch/deutsch) -> ISO2. Klein und pflegbar, weil nur die
#: in den Jobquellen tatsaechlich auftretenden Namen noetig sind. Kurzformen
#: wie "de", "us" oder "uk" gehoeren nicht hierher: zweistellige Tokens werden
#: erst ueber ``_KNOWN_COUNTRIES`` akzeptiert, damit Bundeslaender ("BY", "BW")
#: nicht als Laender fehlgedeutet werden.
_COUNTRY_NAMES: Final[dict[str, str]] = {
    "austria": "AT",
    "österreich": "AT",
    "oesterreich": "AT",
    "austria (remote)": "AT",
    "switzerland": "CH",
    "schweiz": "CH",
    "norway": "NO",
    "niederlande": "NL",
    "polen": "PL",
    "belgien": "BE",
    "united states of america": "US",
    "deutschland": "DE",
    "germany": "DE",
    "china": "CN",
    "denmark": "DK",
    "spain": "ES",
    "finland": "FI",
    "france": "FR",
    "united kingdom": "GB",
    "great britain": "GB",
    "uk": "GB",
    "croatia": "HR",
    "hungary": "HU",
    "ireland": "IE",
    "india": "IN",
    "italy": "IT",
    "japan": "JP",
    "south korea": "KR",
    "korea": "KR",
    "lithuania": "LT",
    "mexico": "MX",
    "netherlands": "NL",
    "holland": "NL",
    "poland": "PL",
    "portugal": "PT",
    "romania": "RO",
    "sweden": "SE",
    "slovenia": "SI",
    "slovakia": "SK",
    "switzerland": "CH",
    "usa": "US",
    "united states": "US",
    "belgium": "BE",
    "bulgaria": "BG",
    "czech republic": "CZ",
    "czechia": "CZ",
    "australia": "AU",
}

#: Drei-Buchstaben-ISO-Codes -> ISO2 fuer die hier relevanten Laender.
_ISO3_TO_ISO2: Final[dict[str, str]] = {
    "aut": "AT",
    "deu": "DE",
    "che": "CH",
    "chn": "CN",
    "usa": "US",
    "pol": "PL",
    "ind": "IN",
    "mex": "MX",
    "fra": "FR",
    "gbr": "GB",
    "nld": "NL",
    "ita": "IT",
    "esp": "ES",
    "swe": "SE",
}

#: Bindestriche/Unterstriche, die in Laenderfeldern Steuercodes abtrennen
#: ("DE-BY", "CN-37", "US-SC").
_COUNTRY_CODE_SPLIT: Final[re.Pattern[str]] = re.compile(r"[-_/]")

#: Klammergruppen in Titeln/Orten: "(Munich, BY, DE, 80809)".
_PARENTHESISED: Final[re.Pattern[str]] = re.compile(r"\(([^()]*)\)")


def normalize_country(value: object) -> str | None:
    """Ueberfuehrt eine Laenderangabe auf einen ISO2-Grossbuchstaben-Code.

    Args:
        value: Rohe Angabe, z. B. ``"DE"``, ``"de"``, ``"DEU"``,
            ``"Deutschland"``, ``"Germany"``, ``"DE-BY"`` oder ``None``.

    Returns:
        Zweistelliger ISO-Code in Grossbuchstaben oder ``None``, wenn die
        Angabe fehlt oder keinem bekannten Land zugeordnet werden kann.
    """

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    # Steuercodes wie "DE-BY" oder "CN-37" vom Laendercode trennen.
    head = _COUNTRY_CODE_SPLIT.split(text, maxsplit=1)[0].strip()
    if not head:
        head = text
    lowered = head.lower()

    if len(head) == 2 and head.isalpha():
        # Nur bekannte Laenderkuerzel akzeptieren: zweistellige Tokens sind in
        # Jobquellen ebenso Bundeslaender ("BY", "BW") oder Regionscodes.
        return head.upper() if head.upper() in _KNOWN_COUNTRIES else None
    if lowered in _GERMAN_NAMES:
        return "DE"
    if len(head) == 3 and head.isalpha():
        mapped = _ISO3_TO_ISO2.get(lowered)
        if mapped is not None:
            return mapped
    mapped_name = _COUNTRY_NAMES.get(lowered)
    if mapped_name is not None:
        return mapped_name
    return None


def country_from_location(location: object) -> str | None:
    """Bestimmt den Laendercode aus einer freien Ortsangabe.

    Die Angabe wird kommagetrennt von hinten nach vorne durchsucht, weil
    Jobquellen das Land meist am Ende fuehren ("Renningen, BW, Germany",
    "Munich, BY, DE, 80809"). Einzelne Tokens, die wie ein ISO2-Code
    aussehen, werden nur akzeptiert, wenn sie in
    :data:`_KNOWN_COUNTRIES` stehen; sonst koennten Bundeslaender ("BY",
    "BW") oder Regionscodes als Laender fehlgedeutet werden.

    Args:
        location: Freie Ortsangabe, z. B. ``"Jinan City 2, CN"`` oder
            ``"Munich, BY, DE, 80809"``.

    Returns:
        ISO2-Code oder ``None`` bei mehrdeutiger bzw. laenderloser Angabe.
    """

    if location is None:
        return None
    text = str(location).strip()
    if not text:
        return None

    # Klammergruppen ("(Jinan City 2, CN)") werden als eigene Kandidaten
    # behandelt, damit das Land auch aus einem Titel heraus lesbar ist.
    candidates: list[str] = []
    groups = _PARENTHESISED.findall(text)
    if groups:
        candidates.extend(groups)
    candidates.append(text)

    for candidate in candidates:
        parts = [part.strip() for part in candidate.split(",")]
        parts = [part for part in parts if part]
        for part in reversed(parts):
            normalized = normalize_country(part)
            if normalized is not None:
                return normalized
            if len(part) == 2 and part.isalpha() and part.upper() in _KNOWN_COUNTRIES:
                return part.upper()
    return None


def is_within_countries(country: str | None, allowed: tuple[str, ...]) -> bool:
    """Prueft, ob eine Stelle in die erlaubten Laender faellt.

    Args:
        country: Ermittelter ISO2-Code oder ``None`` (unbekannt).
        allowed: Erlaubte ISO2-Codes, z. B. ``("DE",)``.

    Returns:
        ``True`` bei Treffer oder unbekanntem Land. Ein unbekanntes Land
        wird durchgelassen, weil eine fehlende Angabe kein Ausschlussgrund
        ist; die Quelle liefert sie schlicht nicht.
    """

    if not allowed:
        return True
    if country is None:
        return True
    return country in {code.strip().upper() for code in allowed if code.strip()}
