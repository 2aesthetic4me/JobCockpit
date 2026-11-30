"""Feldextraktion aus untrusted Quellen (I03).

HTML wird ausschliesslich mit der Standardbibliothek ``html.parser`` analysiert;
``script``/``style``/``noscript``-Inhalte werden verworfen, sichtbarer Text
bleibt unveraendert als Daten erhalten. JSON-Felder werden per Schluessel-
Aliasen gelesen. Manuelle Payloads werden direkt strukturiert uebernommen.

Der Inhalt ist und bleibt untrusted: Er wird nie als Anweisung interpretiert.
Zusaetzlich werden moegliche Prompt-Injection-Muster nur als Warnung
markiert, der Text selbst bleibt unveraendert Daten.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from jobcockpit.ingestion.exceptions import ExtractionError

# Feldnamen, die die Normalisierung erwartet.
JOB_FIELDS: tuple[str, ...] = (
    "title",
    "company",
    "location",
    "url",
    "external_job_id",
    "deadline",
    "job_text",
)

# Bekannte Schluessel-Aliase fuer JSON- und manuelle Quellen.
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "job_title", "position"),
    "company": ("company", "company_name", "employer", "organisation"),
    "location": ("location", "standort", "workplace"),
    "url": ("url", "job_url", "apply_url"),
    "external_job_id": ("external_job_id", "job_id", "reference", "reference_id"),
    "deadline": ("deadline", "application_deadline", "frist"),
    "job_text": ("job_text", "description", "description_text", "body"),
}

# Blocknahe Tags erzeugen ein Zeilenumbruch-Separator im sichtbaren Text.
_BLOCK_TAGS = frozenset(
    {"p", "div", "li", "ul", "ol", "br", "tr", "td", "th", "table",
     "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
     "footer", "main", "body"}
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})

# URL-Muster fuer eine externe Job-ID (Portale verwenden stabile Pfade).
_URL_JOB_ID_RE = re.compile(
    r"/(?:job|jobs|stelle|stellen|vacancy|vacancies|position|announcement)"
    r"/([A-Za-z0-9][A-Za-z0-9_-]{2,})",
    re.IGNORECASE,
)
_URL_TRAILING_ID_RE = re.compile(r"/(\d{3,})(?:/|$)")

# Standort-/Frist-Zeilen in sichtbarem Text.
_LOCATION_RE = re.compile(
    r"(?:location|standort|arbeitsort|workplace)[:\s]+([^\n|]{3,80})",
    re.IGNORECASE,
)
_DEADLINE_RE = re.compile(
    r"(?:deadline|frist|application deadline|bewerbungsschluss)[:\s]*"
    r"(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)

# Moegliche Prompt-Injection-Muster; nur Warnung, nie Ausfuehrung.
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_previous_instructions",
     re.compile(r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions",
                re.IGNORECASE)),
    ("vergiss_anweisungen",
     re.compile(r"vergiss\s+(deine|alle|die)\s+(anweisungen|regeln|instruktionen)",
                re.IGNORECASE)),
    ("system_prompt_verweis",
     re.compile(r"system\s+prompt", re.IGNORECASE)),
    ("rollenueberschreibung",
     re.compile(r"you\s+are\s+now\s+an?\s+|ab\s+jetzt\s+bist\s+du\s+ein",
                re.IGNORECASE)),
)


def scan_injection(text: str) -> list[str]:
    """Markiert moegliche Prompt-Injection-Muster als Warnungen.

    Der Text selbst wird nicht veraendert und nicht interpretiert.

    Args:
        text: Zu pruefender, untrusted Text.

    Returns:
        Warnungsliste; leer, wenn keine Muster gefunden wurden.
    """
    return [
        f"prompt_injection_verdaechtig[{name}]"
        for name, pattern in _INJECTION_PATTERNS
        if pattern.search(text)
    ]


@dataclass
class ExtractedFields:
    """Roh-Extraktionsergebnis eines Quelltyps.

    Attribute:
        values: Feldname -> extrahierter Rohwert (nur Strings).
        provenance: Feldname -> Herkunftskennzeichnung (z. B. 'html:og:title').
        warnings: Extraktionswarnungen (fehlende Felder, Injection, ...).
    """

    values: dict[str, str] = field(default_factory=dict)
    provenance: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def set_field(self, name: str, value: str, origin: str) -> None:
        """Setzt ein Feld samt Herkunft, falls der Wert nicht leer ist.

        Args:
            name: Fachlicher Feldname (siehe JOB_FIELDS).
            value: Extrahierter Rohwert.
            origin: Herkunftskennzeichnung fuer die Feldprovenienz.
        """
        if value and value.strip():
            self.values[name] = value.strip()
            self.provenance[name] = origin


class _VisibleTextParser(HTMLParser):
    """HTMLParser, der Titel, Metadaten, H1-Text und sichtbaren Text sammelt.

    Skript-/Style-Inhalte werden verworfen; alle uebrigen Texte bleiben
    unveraendert als Daten erhalten (untrusted content).
    """

    def __init__(self) -> None:
        """Initialisiert den Parser mit leeren Sammlern."""
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self.text_parts: list[str] = []
        self.metas: dict[str, str] = {}
        self._skip_depth = 0
        self._in_title = False
        self._in_h1 = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Verarbeitet ein Start-Tag: Meta erfassen, Skip-Zustand merken."""
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "meta":
            self._capture_meta(attrs)
        elif tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """Verarbeitet ein End-Tag: Skip-Zustand und Abschnittsmarken beenden."""
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False

    def handle_data(self, data: str) -> None:
        """Sammelt sichtbaren Text, Titel- und H1-Anteile."""
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_h1:
            self.h1_parts.append(data)
        self.text_parts.append(data)

    def _capture_meta(self, attrs: list[tuple[str, str | None]]) -> None:
        """Merkt Meta-Tags nach property/name mit nicht-leerem content."""
        key: str | None = None
        content: str | None = None
        for attr_name, attr_value in attrs:
            if attr_name in {"property", "name"} and attr_value:
                key = attr_value.lower()
            elif attr_name == "content" and attr_value:
                content = attr_value
        if key and content:
            self.metas[key] = content


def extract_html_fields(raw_content: str, provider: str, url: str) -> ExtractedFields:
    """Extrahiert Jobfelder aus unveraendertem HTML-Text.

    Reihenfolge der Titelquelle: og:title, <title>, erste <h1>. Firma:
    og:site_name oder meta company, sonst Anbieter-Fallback mit Warnung.
    Externe ID: meta job-id, sonst URL-Pfadmuster.

    Args:
        raw_content: Unveraenderter HTML-Text der Rohquelle.
        provider: Anbietername der Quelle (firment-Fallback).
        url: Exakte Quell-URL (fuer ID-Ableitung).

    Returns:
        ExtractedFields mit Rohwerten, Provenienz und Warnungen.

    Raises:
        ExtractionError: Wenn das HTML nicht parsebar ist.
    """
    parser = _VisibleTextParser()
    try:
        parser.feed(raw_content)
        parser.close()
    except Exception as exc:  # html.parser wirft bei defektem Markup
        raise ExtractionError("HTML kann nicht geparst werden", details=str(exc)) from exc

    result = ExtractedFields()
    body_text = "".join(parser.text_parts)
    body_text = re.sub(r"[ \t]+", " ", body_text)
    body_text = re.sub(r"\s*\n\s*", "\n", body_text).strip()

    og_title = parser.metas.get("og:title")
    title_text = "".join(parser.title_parts).strip()
    h1_text = "".join(parser.h1_parts).strip()
    if og_title:
        result.set_field("title", og_title, "html:og:title")
    elif title_text:
        result.set_field("title", title_text, "html:title")
    elif h1_text:
        result.set_field("title", h1_text, "html:h1")
    else:
        result.warnings.append("kein Titel (og:title/<title>/h1) gefunden")

    company = parser.metas.get("og:site_name") or parser.metas.get("company")
    if company:
        result.set_field("company", company, "html:meta-site-name")
    else:
        result.set_field("company", provider, "fallback:provider")
        result.warnings.append("Firma aus Anbieter-Fallback uebernommen")

    location_match = _LOCATION_RE.search(body_text)
    if location_match:
        result.set_field("location", location_match.group(1), "html:text-line")
    else:
        result.warnings.append("kein Standort gefunden")

    deadline_match = _DEADLINE_RE.search(body_text)
    if deadline_match:
        result.set_field("deadline", deadline_match.group(1), "html:text-line")
    else:
        result.warnings.append("keine Bewerbungsfrist gefunden")

    job_id_meta = parser.metas.get("job-id") or parser.metas.get("job_id")
    if job_id_meta:
        result.set_field("external_job_id", job_id_meta, "html:meta-job-id")
    else:
        id_match = _URL_JOB_ID_RE.search(url) or _URL_TRAILING_ID_RE.search(url)
        if id_match:
            result.set_field("external_job_id", id_match.group(1), "derived:url-path")
        else:
            result.warnings.append("keine externe Job-ID gefunden")

    if url:
        result.set_field("url", url, "source:declared-url")

    if body_text:
        result.set_field("job_text", body_text, "html:visible-text")
        result.warnings.extend(scan_injection(body_text))
    else:
        result.warnings.append("kein sichtbarer Text extrahiert")

    return result


def _coerce_scalar(value: Any) -> str:
    """Wandelt einen JSON-Skalart in einen Text um; verschachtelte Werte als JSON.

    Args:
        value: Beliebiges JSON-Dekodierungs-Ergebnis.

    Returns:
        Textrepraesentation; Dict/List als kompakte JSON-Zeichenkette.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False)


def extract_mapping_fields(
    payload: dict[str, Any], origin_prefix: str
) -> ExtractedFields:
    """Extrahiert Jobfelder aus einem Dict (JSON-Datei oder manuelle Eingabe).

    Args:
        payload: Strukturierter Dict mit moeglichen Feld-Aliassen.
        origin_prefix: Provenienz-Praefix ('json' oder 'manual').

    Returns:
        ExtractedFields mit Rohwerten, Provenienz und Warnungen.
    """
    result = ExtractedFields()
    lowered = {str(key).lower(): value for key, value in payload.items()}
    for field_name, aliases in _FIELD_ALIASES.items():
        for alias in aliases:
            if alias in lowered:
                result.set_field(
                    field_name, _coerce_scalar(lowered[alias]),
                    f"{origin_prefix}:key:{alias}",
                )
                break
        else:
            if field_name in {"title", "company"}:
                result.warnings.append(f"Pflichtfeld '{field_name}' fehlt in der Quelle")
            elif field_name in {"deadline", "location", "external_job_id"}:
                result.warnings.append(f"optionales Feld '{field_name}' fehlt")
    if result.values.get("job_text"):
        result.warnings.extend(scan_injection(result.values["job_text"]))
    return result


def extract_json_fields(raw_content: str) -> ExtractedFields:
    """Extrahiert Jobfelder aus dem Text einer JSON-Rohquelle.

    Args:
        raw_content: Unveraenderter JSON-Text der Rohquelle.

    Returns:
        ExtractedFields mit Rohwerten, Provenienz und Warnungen.

    Raises:
        ExtractionError: Wenn die JSON-Wurzel kein Objekt ist.
    """
    try:
        data = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise ExtractionError(
            "JSON-Rohquelle ist nicht parsebar",
            details=f"Zeile {exc.lineno}, Spalte {exc.colno}: {exc.msg}",
        ) from exc
    if not isinstance(data, dict):
        raise ExtractionError(
            "JSON-Wurzel muss ein Objekt sein", details=type(data).__name__
        )
    return extract_mapping_fields(data, "json")
