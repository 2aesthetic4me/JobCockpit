"""Bereinigung und Kuerzung von Mailtext vor dem Datenschutz-Gate.

Phase 3, Abschnitt 5: An das LLM darf nur ein gekuerzter, bereinigter Auszug
ohne Signaturen, Anhaenge und Zitate. Dieses Modul macht genau das und kennt
dafuer keine Datenbank und kein Netzwerk. Zusaetzlich koennen bekannte
persoenliche Angaben des Kandidaten geschwaerzt werden, damit sie den Rechner
nicht verlassen.
"""
from __future__ import annotations

import html
import re
from collections.abc import Sequence

#: Standardlaenge des Auszugs in Zeichen (Kuerzung vor dem Gate).
MAX_EXCERPT_CHARS = 900

#: Zeilen, die den Beginn einer Signatur oder eines Disclaimers markieren.
#: Ab dieser Zeile wird der Text verworfen. Die Liste prueft Zeilenanfaenge
#: (case-insensitiv) in beiden ueblichen Schreibweisen: Umlaute direkt und als
#: ASCII-Umschrift, weil Mailclients beides senden koennen.
_SIGNATURE_MARKERS: tuple[str, ...] = (
    "--",
    "gesendet:",
    "abgesendet:",
    "-----original",
    "-----urspruengliche",
    "original nachricht",
    "original message",
    "weitergeleitete nachricht",
    "forwarded message",
    "besten grussen",
    "besten grüße",
    "beste gruesse",
    "beste grüße",
    "beste grusse",
    "viele gruesse",
    "viele grüsse",
    "mit freundlichen grussen",
    "mit freundlichen gruessen",
    "mit freundlichen grüßen",
    "mit besten gruesse",
    "mit besten gruessen",
    "diese e-mail enthaelt",
    "this email contains",
    "disclaimer",
    "haftungsausschluss",
    "impressum",
    "datenschutzinformation",
    "datenschutzhinweis",
)

#: Muster, die den Beginn eines Zitats einleiten (neben '>' am Zeilenanfang).
_QUOTE_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)^am\s+\d{1,2}\.\d{1,2}\.\d{2,4}"),
    re.compile(r"(?i)^(urspruengliche nachricht|original message)\b"),
    re.compile(r"(?i)^(schrieb|writes):"),
)

_RE_SCRIPT_STYLE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_RE_BLOCK_END = re.compile(r"(?i)</(p|div|br|li|tr|h[1-6])\s*/?>")
_RE_ANY_TAG = re.compile(r"<[^>]{0,400}>")
_RE_MULTI_BLANK = re.compile(r"[ \t]{2,}")
_RE_AM_DATE_QUOTE = re.compile(
    r"(?i)^am\s+\d{1,2}\.\d{1,2}\.\d{2,4}.*?(schrieb|writes)", re.MULTILINE
)


def strip_html(text: str) -> str:
    """Wandelt HTML-Mailtext in lesbaren Fliesstext um.

    Args:
        text: moeglicherweise HTML-markierter Mailtext.

    Returns:
        Text ohne HTML-Tags, mit Zeilenumbruechen an Blockenden und ohne
        Skript-/Style-Inhalte.
    """
    if "<" not in text:
        return text
    cleaned = _RE_SCRIPT_STYLE.sub(" ", text)
    cleaned = _RE_BLOCK_END.sub("\n", cleaned)
    cleaned = _RE_ANY_TAG.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    return cleaned


def remove_quotes_and_signature(text: str) -> str:
    """Entfernt Zitate, Signatur- und Disclaimer-Blocke aus dem Text.

    Args:
        text: Fliesstext einer Mail.

    Returns:
        Text ohne zitierte Vorantworten, ohne Signatur und ohne Disclaimer.
    """
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower().replace("\u2013", "-").replace("\u2014", "-")
        if stripped.startswith(">"):
            break
        if any(lowered.startswith(marker) for marker in _SIGNATURE_MARKERS):
            break
        if any(pattern.match(stripped) for pattern in _QUOTE_LINE_PATTERNS):
            break
        kept.append(line)
    cleaned = "\n".join(kept)
    return _RE_AM_DATE_QUOTE.split(cleaned)[0]


def collapse_whitespace(text: str) -> str:
    """Normalisiert Leerraum: keine Leerzeilen, keine Mehrfach-Leerzeichen.

    Args:
        text: beliebiger Text.

    Returns:
        Text mit hoechstens einer Zeile pro Absatz und komprimierten
        Innen-Leerzeichen.
    """
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = _RE_MULTI_BLANK.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def truncate_text(text: str, max_chars: int = MAX_EXCERPT_CHARS) -> str:
    """Kuerzt Text an einer Wortgrenze und kennzeichnet die Kuerzung.

    Args:
        text: beliebiger Text.
        max_chars: maximale Zeichenanzahl; Werte < 1 ergeben einen leeren
            Text.

    Returns:
        gekuerzter Text mit angehaengtem ' [...]' wenn gekuerzt wurde.
    """
    if max_chars < 1:
        return ""
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    boundary = max(cut.rfind(" "), cut.rfind("\n"))
    if boundary > max_chars // 2:
        cut = cut[:boundary]
    return cut.rstrip() + " [...]"


def redact_known_personal(text: str, values: Sequence[str]) -> str:
    """Schwaerzt bekannte persoenliche Angaben aus einem Text.

    Der Datenschutz-Gate blockiert Feldnamen; dieser Schritt entfernt
    zusaetzlich bekannte Kandidatenangaben (Name, Anschrift, Telefon) aus dem
    freien Mailtext, damit sie das Gate erst gar nicht passieren.

    Args:
        text: freier Text, z. B. der bereinigte Auszug.
        values: bekannte persoenliche Angaben; kurze Werte (< 3 Zeichen)
            werden ignoriert, um Uberlappungen zu vermeiden.

    Returns:
        Text mit jedem Treffer (case-insensitiv, wortnah) durch
        '[geschwaerzt]' ersetzt.
    """
    result = text
    for value in values:
        token = value.strip()
        if len(token) < 3:
            continue
        pattern = re.compile(re.escape(token), re.IGNORECASE)
        result = pattern.sub("[geschwaerzt]", result)
    return result


def build_excerpt(
    body_text: str,
    max_chars: int = MAX_EXCERPT_CHARS,
    redact_values: Sequence[str] = (),
) -> str:
    """Erzeugt den bereinigten, gekuerzten Auszug einer Mail.

    Reihenfolge: HTML entfernen, Zitate/Signatur abschneiden, Leerraum
    normalisieren, persoenliche Angaben schwaerzen, an Wortgrenze kuerzen.

    Args:
        body_text: Rohtext der Mail (untrusted content, ohne Anhaenge).
        max_chars: maximale Auszugslaenge in Zeichen.
        redact_values: bekannte persoenliche Angaben, die entfernt werden.

    Returns:
        Auszug, der als einziges Mailfragment an das Datenschutz-Gate
        weitergegeben werden darf; leer, wenn nichts uebrig bleibt.
    """
    if not body_text.strip():
        return ""
    text = strip_html(body_text)
    text = remove_quotes_and_signature(text)
    text = collapse_whitespace(text)
    text = redact_known_personal(text, redact_values)
    return truncate_text(text, max_chars)
