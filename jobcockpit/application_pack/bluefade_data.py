"""Datenbaum fuer den BlueFade-Lebenslauf (T75).

Die Vorlage ``templates\\CV_BlueFade_Industry_Master_v3.py`` zeichnet einen
einzigen A4-Block und wirft ``ValueError``, sobald Text mehr Zeilen braucht,
als ihre Textfelder vorsehen. Paginierung kennt sie nicht. Damit "Bewerben"
den Lebenslauf trotzdem aus dem Masterprofil fuellt, ohne zwei Seiten zu
berschreiten, baut dieses Modul den Datensaetz der Vorlage und schneidet
Inhalte in fester Reihenfolge zu.

Es gilt dieselbe Regel wie im Rest der Bewerbungsmappe: Es wird nichts
erfunden. Jede gedruckte Zeichenkette ist ein zusammenhaengendes Stueck des
Masterprofils, allenfalls mit ausgelassenem Schluss oder aus zwei Master-
feldern aneinandergesetzt.

Stufe 0 (``FIT_LEVELS[0]``) druckt zusaetzlich eine zweite Seite, weil die
Vorlage selbst nur einen A4-Block kennt: Was nicht vollstaendig in ein hartes
Textfeld der Vorlage passt, wird auf Stufe 0 nie mit ``...`` abgeschnitten,
sondern steht vollstaendig in ``continuation`` - den Zeilen der zweiten Seite -
oder entfaellt ganz und steht dann in ``dropped_jobs``. Die Stufen 1 bis 3
kurzen wie in T75 an, damit die Seitengrenze auch bei sehr grossen Master-
profilen haelt.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from reportlab.pdfbase.pdfmetrics import stringWidth

from jobcockpit.application_pack.exceptions import ApplicationPackError

# Geometrie der Vorlage, uebernommen, weil nur sie verraet, wie viel Text eine
# Zeile wirklich fasst und wie weit die Spalten reichen duerfen.
_SIDE_W = 171.0
_MAIN_X = 194.0
_RIGHT_X = 566.0
_PROFILE_WIDTH = _RIGHT_X - _MAIN_X
_BULLET_WIDTH = 348.0
_JOB_TITLE_WIDTH = 368.0
_DEGREE_WIDTH = 365.0
_CAPABILITY_WIDTH = 124.0
_TOOLS_WIDTH = 126.0
_HEADING_WIDTH = _SIDE_W - 44.0 - 8.0
_EDU_TITLE_WIDTH = 330.0

# Zeilen fuer die Org-Zeile einer Station: die Vorlage schreibt sie einzeilig
# ab MAIN_X und laesst nach rechts bis RIGHT_X freien Raum, den T76 nutzt.
_ORG_WIDTH = _RIGHT_X - _MAIN_X

_MAX_PROFILE_LINES = 5
_JOB_TITLE_LINES = 2
_MAX_JOB_BULLETS = 3
_BULLET_LINES = 2
_CAPABILITY_LINES = 2
_TOOLS_LINES = 3
_DEGREE_LINES = 2
_EDU_DETAIL_LINES = 2

_MIN_JOB_BLOCKS = 2
_MAX_JOB_BLOCKS = 3
_MIN_BULLETS_PER_JOB = 2
_EDU_BLOCKS = 2
_MIN_SIDE_GROUPS = 4
_MAX_SIDE_GROUPS = 5

#: Zeilen, die eine Seitenleistenueberschrift hochstens belegen darf. Der
#: Adapter-Canvas und ``_side_depth`` rechnen denselben Vorschub von 15.5 pt
#: je Ueberschriftzeile, damit kein Text auf der Ueberschrift liegt.
MAX_SIDEBAR_HEADING_LINES = 2

# Senkrechte Rechnung der Vorlage: Startpunkte, Schrittweiten, Grenzlinien.
_SIDE_START = 748.0
_SIDE_FLOOR = 150.0
_SIDE_HEAD_GAP = 15.5
_SIDE_CAP_STEP = 9.0
_SIDE_TOOLS_GAP = 1.5
_SIDE_TOOLS_STEP = 8.4
_SIDE_GROUP_TAIL = 14.5
_MAIN_PROFILE_START = 681.5
_MAIN_PROFILE_STEP = 10.8
_MAIN_PROFILE_TAIL = 9.0
_MAIN_RULE_GAP = 24.0
_MAIN_LABEL_GAP = 18.0
_MAIN_TITLE_STEP = 10.8
_MAIN_ORG_STEP = 14.5
_MAIN_BULLET_STEP = 9.7
_MAIN_BULLET_TAIL = 4.5
_MAIN_BLOCK_GAP = 4.0
_MAIN_EDU_LABEL_GAP = 17.0
_MAIN_EDU_TITLE_STEP = 11.0
_MAIN_EDU_DEGREE_STEP = 9.5
_MAIN_EDU_DETAIL_STEP = 8.8
_MAIN_EDU_TAIL = 7.0
_MAIN_FLOOR = 38.0

# Zusatz in der Seitenleistenluecke derselben Seite (T76): Foto und
# Werkzeugpanel duerfen nicht in das SPRACHEN-Feld der Vorlage reichen, das
# fest bei y=112 beginnt; 132 haelt deutlich Abstand darunter frei.
_SIDE_EXTRA_FLOOR = 132.0
_PHOTO_GAP = 18.0
_PHOTO_WIDTH = 112.0
_PHOTO_HEIGHT = 140.0
_PANEL_LABEL_STEP = 15.5
_PANEL_NAME_STEP = 9.5
_PANEL_VALUE_STEP = 8.4
_PANEL_GROUP_GAP = 4.0
_PANEL_NAME_WIDTH = 118.0
_PANEL_VALUE_WIDTH = 112.0

# Zweite Seite, die der Renderer-Adapter aus ``continuation`` malt. Die
# Zeilen stehen hier fertig umgebrochen, damit Umbruch und Zeichnung an genau
# einer Stelle entstehen.
_CONT_X = _MAIN_X
_CONT_RIGHT = _RIGHT_X
_CONT_WIDTH = _RIGHT_X - _MAIN_X
_CONT_BULLET_WIDTH = _CONT_WIDTH - 12.0
_CONT_TOP = 745.0
_CONT_FLOOR = 68.0
_CONT_HEAD_STEP = 15.5
_CONT_TITLE_STEP = 10.8
_CONT_META_STEP = 12.5
_CONT_BULLET_STEP = 9.7
_CONT_TEXT_STEP = 9.6
_CONT_BLOCK_GAP = 13.0
_CONT_HEAD_H = 12.0
_CONT_HEADING_STEP = 12.0
_CONT_RULE_H = 10.0
# Das Werkzeugpanel der zweiten Seite steht in der Seitenleiste: eigene
# Spalte im blauen Verlauf, dieselbe linke Kante (x=28) wie die Seitenleisten
# der ersten Seite.
_CONT_SIDE_PANEL_X = 28.0
_CONT_SIDE_PANEL_TOP = 720.0
_CONT_SIDE_FLOOR = 68.0
_SIDE_LANGUAGE_FLOOR = 70.0

# Aufteilung der Stufe 0 zwischen zwei Seiten: hoechstens fuenf
# Seitenleistengruppen je Seite, hoechstens drei Sprachzeilen auf Seite eins.
_MAX_SIDEBAR_GROUPS = 5
_LANGUAGE_LINES = 3
_SIDE_EXTRA_GAP = 18.0

# Kurzfassungen in der von der Aufgabe vorgegebenen Reihenfolge: erst die
# aelteren Eintraege auf eine Zeile, dann weniger Aufgabepunkte je Eintrag,
# dann dritte Stelle, Ausbildungsdetails und die letzte Seitenleiste.
FIT_LEVELS: tuple[int, ...] = (0, 1, 2, 3)
LEVEL_LABELS: dict[int, str] = {
    0: "vollstaendige Eintraege",
    1: "aeltere Eintraege auf eine Zeile gekuerzt",
    2: "zusaetzlich hochstens zwei Aufgabepunkte je Eintrag",
    3: "zusaetzlich dritte Stelle, Ausbildungsdetails und letzte Seitenleiste gestrichen",
}

# Sprachkenntnisse, weil kein Masterprofil Sprachfelder fuehrt: die beiden
# Vorlagen der Repository-Vorlage drucken sie fest, und zwar genau diese
# Zeilen (``templates\\CV_Masterprofil_DE_v4.py`` Zeilen 249-250 und
# ``templates\\CV_Masterprofil_EN_v1.py`` Zeilen 249-250). Sie sind uebernommen,
# nicht erfunden; ein Masterprofil mit eigenen Sprachfeldern ueberschreibt sie.
LANGUAGE_KNOWLEDGE: dict[str, tuple[str, ...]] = {
    "de": ("Deutsch - Muttersprache", "Englisch - sehr gut"),
    "en": ("German - native", "English - very good"),
}

_ICON_KEYS = ("icon", "icon_key", "symbol")
_HEADING_KEYS = ("title", "heading", "name", "area")
_CAPABILITY_KEYS = ("capabilities", "skills", "items", "highlights", "detail")
_SUMMARY_KEYS = ("summary", "description")
_TOOLS_KEYS = ("tools", "tooling", "stack")
_JOB_TITLE_KEYS = ("title", "role", "position")
_JOB_ORG_KEYS = ("org", "organization", "company", "employer")
_JOB_BULLET_KEYS = ("bullets", "highlights", "duties", "achievements")
_JOB_DATE_KEYS = ("date", "period", "date_range", "dates")
_EDU_TITLE_KEYS = ("title", "institution", "school", "university")
_EDU_DEGREE_KEYS = ("degree", "qualification")
_EDU_DETAIL_KEYS = ("detail", "summary", "description", "focus")
_EDU_DATE_KEYS = ("date", "period", "date_range", "dates")
_LANGUAGE_KEYS = ("languages", "language_skills")


class BlueFadeDataError(ApplicationPackError):
    """Der Master-Datensatz passt nicht in den Datenbaum der Vorlage.

    Attribute:
        message: Text fuer die Warnung in der Bewerbungsmappe.
        details: Zusaetzlicher technischer Kontext, hier meist ungenutzt.
    """


@dataclass(frozen=True)
class BlueFadeBuild:
    """Fertiger Datenbaum der Vorlage samt gewaehlter Kurzfassung.

    Args:
        payload: Datenbaum fuer ``render_cv``.
        fit_level: Stufe der Kurzfassung, siehe ``LEVEL_LABELS``.
        dropped_jobs: Titel der Berufserfahrungen und Kompetenzen, die nirgends
            gedruckt werden.
    """

    payload: dict[str, Any]
    fit_level: int
    dropped_jobs: tuple[str, ...]


def _text_of(value: Any) -> str:
    """Gibt ein Feld als Text oder leer zurueck.

    Args:
        value: Feldwert aus dem Masterprofil.

    Returns:
        Der Text, leer wenn das Feld keine Zeichenkette mit Inhalt ist.
    """
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _string_list(value: Any) -> list[str]:
    """Macht aus einem Listenfeld eine Liste von Eintragstexten.

    Args:
        value: Listenwert aus dem Masterprofil, auch ein einzelner Text.

    Returns:
        Liste von Texten, leer wenn das Feld nichts hergibt.
    """
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, Sequence):
        return []
    out: list[str] = []
    for item in value:
        text = _text_of(item)
        if text:
            out.append(text)
    return out


def _first_field(record: Mapping[str, Any], keys: Sequence[str]) -> Optional[Any]:
    """Gibt das erste der benannten Felder mit Inhalt zurueck.

    Args:
        record: Datensatz aus dem Masterprofil.
        keys: Moegliche Feldnamen in Reihenfolge der Bedeutung.

    Returns:
        Der Feldwert oder ``None``, wenn keines der Felder Inhalt hat.
    """
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, Sequence) and not isinstance(value, str) and value:
            return value
    return None


def _as_mapping(value: Any) -> dict[str, Any]:
    """Nimmt einen Eintrag als Feldsatz an.

    Args:
        value: Eintrag aus dem Masterprofil.

    Returns:
        Das Dictionary selbst, ein Feldsatz um den Text herum oder ein leerer
        Feldsatz, wenn der Eintrag unbrauchbar ist.
    """
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        return {"title": value.strip()}
    return {}


def _section_records(master: Mapping[str, Any], section: str) -> list[dict[str, Any]]:
    """Gibt die Eintraege eines Masterbereichs als Feldsaetze zurueck.

    Args:
        master: Masterprofil oder Druckdaten aus der Auswahl.
        section: Name des Bereichs.

    Returns:
        Liste von Feldsaetzen, leer wenn der Bereich fehlt.
    """
    raw = master.get(section)
    if isinstance(raw, Mapping):
        raw = raw.get("items", [])
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        return []
    return [record for record in (_as_mapping(entry) for entry in raw) if record]


def _wrap_lines(text: str, width: float, font: str, size: float) -> list[str]:
    """Bricht Text wortweise wie die Vorlage und liefert die fertigen Zeilen.

    Rechnet die Wortumrechnung der Vorlage nach, Wort fuer Wort. Der
    Renderer-Adapter uebernimmt diese Zeilen unveraendert, damit Umbruch und
    Zeichnung an genau einer Stelle entstehen.

    Args:
        text: Vorgesehener Text.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.

    Returns:
        Die Zeilen in Druckreihenfolge, leer bei leerem Text.

    Raises:
        BlueFadeDataError: Wenn ein einzelnes Wort breiter als das Feld ist.
    """
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if stringWidth(candidate, font, size) <= width:
            current = candidate
            continue
        if not current:
            raise BlueFadeDataError(
                f"Das Wort '{word}' ist breiter als das Feld des Lebenslaufs",
            )
        if stringWidth(word, font, size) > width:
            raise BlueFadeDataError(
                f"Das Wort '{word}' ist breiter als das Feld des Lebenslaufs",
            )
        lines.append(current)
        current = word
    lines.append(current)
    return lines


def _line_count(text: str, width: float, font: str, size: float) -> int:
    """Zaehlt die Zeilen, die die Umrechnung der Vorlage ergibt.

    Rechnet die Wortumrechnung der Vorlage nach, Wort fuer Wort, damit
    gekuerzt werden kann, bevor die Vorlage den Text ablehnt.

    Args:
        text: Vorgesehener Text.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.

    Returns:
        Anzahl Zeilen; leerer Text wie bei der Vorlage als null Zeilen.

    Raises:
        BlueFadeDataError: Wenn ein einzelnes Wort breiter als das Feld ist.
    """
    return len(_wrap_lines(text, width, font, size))


def _fits(text: str, width: float, font: str, size: float, max_lines: int) -> bool:
    """Prueft, ob Text in die Zeilenzahl eines Textfelds der Vorlage passt.

    Args:
        text: Vorgesehener Text.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.
        max_lines: Zeilen, die die Vorlage dafuer vorsieht.

    Returns:
        ``False`` wenn die Vorlage den Text ablehnen wuerde.
    """
    try:
        return _line_count(text, width, font, size) <= max_lines
    except BlueFadeDataError:
        return False


def _shorten(text: str, width: float, font: str, size: float, max_lines: int) -> str:
    """Kuerzt Text wortweise auf die Zeilenzahl eines Textfelds der Vorlage.

    Args:
        text: Urspruenglicher Text aus dem Masterprofil.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.
        max_lines: Zeilen, die die Vorlage dafuer vorsieht.

    Returns:
        Ein zusammenhaengendes Wortstueck des Textes, notfalls mit Auslassung.

    Raises:
        BlueFadeDataError: Wenn selbst das erste Wort nicht in das Feld passt.
    """
    original = text.strip()
    if not original or _fits(original, width, font, size, max_lines):
        return original
    words = original.split()
    for cut in range(len(words) - 1, 0, -1):
        candidate = " ".join(words[:cut]) + " ..."
        if _fits(candidate, width, font, size, max_lines):
            return candidate
    if _fits(words[0], width, font, size, max_lines):
        return words[0]
    raise BlueFadeDataError(
        f"'{words[0]}' passt in keine Zeile des Lebenslaufs",
    )


# Trennstellen, an denen ein Text in Teilsaetzen enden darf; eine Zeile, die
# dort abschliesst, ist ein vollstaendiger Sinnabschnitt und kein Bruchstueck.
_CLAUSE_BREAKS: tuple[str, ...] = (", ", "; ", " | ", " - ", " \u2013 ", "\n")


def _clause_prefix(text: str, width: float, font: str, size: float, max_lines: int) -> str:
    """Gibt die ersten Teilsaetze eines Textes, die in das Feld passen.

    Stufe 0 schneidet nie mit ``...`` ab: was nicht vollstaendig in ein hartes
    Feld der Vorlage passt, endet an einer Trennstelle (Komma, Gedankenstrich,
    Trennstrich) oder gar nicht. Der Resttext bleibt im Datensatz und kann auf
    der zweiten Seite stehen.

    Args:
        text: Text aus dem Masterprofil.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.
        max_lines: Zeilen, die die Vorlage dafuer vorsieht.

    Returns:
        Der langkste Teilsatzanfang, der in das Feld passt; leer, wenn schon
        der erste Teilsatz zu lang ist.
    """
    original = text.strip()
    if _fits(original, width, font, size, max_lines):
        return original
    best = ""
    for break_text in _CLAUSE_BREAKS:
        start = 0
        while True:
            position = original.find(break_text, start)
            if position < 0:
                break
            candidate = original[: position + len(break_text)].strip()
            start = position + len(break_text)
            if not candidate or candidate == original:
                continue
            if _fits(candidate, width, font, size, max_lines) and stringWidth(
                candidate, font, size
            ) >= stringWidth(best, font, size):
                best = candidate
    return best


def _list_clause(text: str, width: float, font: str, size: float, max_lines: int) -> str:
    """Teilsatzanfang fuer Aufzaehlungen, ohne abgendenden Beistrich.

    Listenpunkte der Seitenleiste hoeren nie mit ``,`` oder ``;`` auf: die
    ueberzaehlige Trennstelle wird uebernommen, das Trennzeichen danach
    abgezogen. So bleibt der Eintrag ein vollstaendiger Sinnabschnitt.

    Args:
        text: Text aus dem Masterprofil.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.
        max_lines: Zeilen, die die Vorlage dafuer vorsieht.

    Returns:
        Der langkste Teilsatzanfang, der in das Feld passt, ohne Trennzeichen
        am Ende; leer, wenn schon der erste Teilsatz zu lang ist.
    """
    head = _clause_prefix(text, width, font, size, max_lines)
    return head.rstrip(",;| \u2013-").rstrip() if head else ""


def _split_sentences(text: str) -> list[str]:
    """Zerlegt einen Text in ganze Saetze.

    Ein Punkt trennt nur, wenn ihm ein Leerzeichen und ein Grossbuchstabe
    folgen; Abkuerzungen wie ``B.Eng.`` oder ``z. B.`` bleiben zusammen.

    Args:
        text: Text aus dem Masterprofil.

    Returns:
        Saetze in Reihenfolge, leerer Text als leere Liste.
    """
    stripped = text.strip()
    if not stripped:
        return []
    sentences: list[str] = []
    current: list[str] = []
    tokens = stripped.split(" ")
    for index, token in enumerate(tokens):
        current.append(token)
        if not token.endswith((".", "!", "?")):
            continue
        if token in {"z.", "B.", "u.", "a.", "d.", "h.", "s.", "v.", "etc.", "ca.", "vsl."}:
            continue
        if len(token) == 2 and token[0].isalpha() and token[0].isupper():
            continue
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if following[:1].isupper() or following[:1].isdigit():
            sentences.append(" ".join(current))
            current = []
    if current:
        sentences.append(" ".join(current))
    return sentences


def _sentences_up_to(
    text: str, width: float, font: str, size: float, max_lines: int
) -> tuple[str, str]:
    """Nimmt ganze Saetze, bis das Feld voll ist, und gibt den Rest zurueck.

    Args:
        text: Text aus dem Masterprofil, etwa der Profilabsatz.
        width: Breite des Textfelds in pt.
        font: Schrift der Vorlage an dieser Stelle.
        size: Schriftgroesse in pt.
        max_lines: Zeilen, die das Feld faesst.

    Returns:
        Tuple aus gedrucktem Text (ganze Saetze) und nicht gedrucktem Rest;
        leerer erster Wert, wenn schon der erste Satz nicht passt.
    """
    sentences = _split_sentences(text)
    if not sentences:
        return "", ""
    printed = ""
    for index, sentence in enumerate(sentences):
        candidate = f"{printed} {sentence}".strip()
        if not _fits(candidate, width, font, size, max_lines):
            rest = " ".join(sentences[index:])
            return printed, rest
        printed = candidate
    return printed, ""


def _join(*parts: str) -> str:
    """Setzt Masterfelder mit Trennstrich aneinander.

    Args:
        parts: Textstuecke aus dem Masterprofil, leere werden uebergangen.

    Returns:
        Der zusammengefuegte Text.
    """
    return " | ".join(part for part in parts if part)


def _head_words(text: str, width: float, font: str, size: float) -> str:
    """Laengster Vorspann aus ganzen Woertern bis zur Feldbreite.

    Der Vorspann endet ohne Auslassungspunkte; er dient nur dort, wo die
    Vorlage zwingend einenzeilig druckt und der Text keine Teilsatzgrenze
    innerhalb der Zeile hat, etwa die Rolle im Kopf.

    Args:
        text: Vorgesehener Text.
        width: Breite des Felds in pt.
        font: Schrift an dieser Stelle.
        size: Schriftgroesse in pt.

    Returns:
        Woerter bis zur Grenze, leer wenn schon das erste Wort nicht passt.
    """
    printed = ""
    for word in text.split():
        candidate = f"{printed} {word}".strip()
        if stringWidth(candidate, font, size) > width:
            break
        printed = candidate
    return printed


def _identity(data: Mapping[str, Any], soft: bool = False) -> tuple[str, str]:
    """Liest Rolle und Kennwortzeile fuer den Kopf der Vorlage.

    Fehlen die Felder im Masterprofil, wird der Profiltext am Wortende
    zerlegt; es entsteht kein fremder Text. Mit ``soft`` (Stufe 0) endet der
    Kopf an einer Teilsatzgrenze statt mit ``...``, und die Kennwortzeile nimmt
    den naechsten passenden Teilsatz aus dem Profiltext.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        soft: ``True`` in Stufe 0, wo nichts mit ``...`` abgeschnitten wird.

    Returns:
        Rolle und Kennwortzeile; die Kennwortzeile bleibt leer, wenn das
        Masterprofil ausser der Rolle nichts Eigenes hergibt. Der Kopf druckt
        damit nie dieselbe Zeile zweimal.

    Raises:
        BlueFadeDataError: Wenn kein Rollenwort zu finden ist.
    """
    profile = _text_of(data.get("profile"))
    if not profile:
        raise BlueFadeDataError("Das Masterprofil hat keinen Profiltext fuer den Lebenslauf")
    role_source = _first_text_field(data, ("role_title", "role", "position")) or _sentence(profile)
    if soft:
        role = _clause_prefix(role_source, _RIGHT_X - _MAIN_X, "Helvetica", 12.2, 1)
        if not role:
            role = _head_words(role_source, _RIGHT_X - _MAIN_X, "Helvetica", 12.2)
        if not role:
            raise BlueFadeDataError(
                "Die Rolle des Lebenslaufs passt nicht in eine Kopfzeile der Vorlage",
            )
        tagline = _soft_tagline(data, profile, role_source, role)
    else:
        role = _shorten(role_source, _RIGHT_X - _MAIN_X, "Helvetica", 12.2, 1)
        tagline_source = _first_text_field(data, ("tagline", "subtitle")) or _after_sentence(
            profile, role_source
        )
        if tagline_source == role_source:
            tagline_source = ""
        tagline = _shorten(tagline_source, 300, "Helvetica-Bold", 8.7, 1) if tagline_source else ""
    if not role:
        raise BlueFadeDataError("Das Masterprofil nennt keine Rolle fuer den Lebenslauf")
    return role, tagline


def _soft_tagline(
    data: Mapping[str, Any], profile: str, role_source: str, role: str
) -> str:
    """Kennwortzeile des Kopfes ohne Auslassungspunkte (Stufe 0).

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        profile: Profiltext des Masterprofils.
        role_source: Satz, aus dem die Rolle genommen wurde.
        role: bereits gedruckte Rolle, wird nicht wiederholt.

    Returns:
        Die Kennwortzeile, leer wenn kein Teilsatz in eine Kopfzeile passt.
    """
    explicit = _first_text_field(data, ("tagline", "subtitle"))
    for source in (explicit, _rest_after(role_source, role), _next_sentence(profile, role_source)):
        candidate = _clause_prefix(source, 300, "Helvetica-Bold", 8.7, 1) if source else ""
        if candidate and candidate != role:
            return candidate
    return ""


def _rest_after(text: str, head: str) -> str:
    """Gibt den Teil eines Textes hinter einem bereits gedruckten Anfang.

    Args:
        text: Vollstaendiger Text aus dem Masterprofil.
        head: bereits gedruckter Anfang.

    Returns:
        Der Rest, leer wenn nichts uebrig bleibt.
    """
    stripped = text.strip()
    if not head or not stripped.startswith(head):
        return ""
    return stripped[len(head) :].strip(" ,;|-")


def _next_sentence(text: str, used: str) -> str:
    """Gibt den ersten Satz, der nicht schon in ``used`` steht.

    Args:
        text: Vollstaendiger Text aus dem Masterprofil.
        used: bereits gedruckter Text.

    Returns:
        Der Satz, leer wenn alle Saetze schon verwendet sind.
    """
    for sentence in _split_sentences(text):
        if sentence.strip() and sentence.strip() != used.strip():
            return sentence
    return ""


def _first_text_field(data: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Gibt das erste benannte Feld des Masterprofils als Text.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        keys: Moegliche Feldnamen in Reihenfolge der Bedeutung.

    Returns:
        Der Text oder leer, wenn keines der Felder Inhalt hat.
    """
    for key in keys:
        text = _text_of(data.get(key))
        if text:
            return text
    return ""


def _sentence(text: str) -> str:
    """Gibt den ersten Satz eines Textes.

    Args:
        text: Text aus dem Masterprofil.

    Returns:
        Ein zusammenhaengendes Stueck des Textes, leer wenn keiner da ist.
    """
    stripped = text.strip()
    if not stripped:
        return ""
    for stop in (". ", "! ", "? ", ".\n"):
        if stop in stripped:
            head = stripped.split(stop, 1)[0].strip()
            if head:
                return head
    return stripped


def _after_sentence(text: str, head: str) -> str:
    """Gibt den ersten Satz hinter einem bereits verwendeten Anfang.

    Args:
        text: Vollstaendiger Text aus dem Masterprofil.
        head: Bereits benutzter Anfang.

    Returns:
        Der Rest als zusammenhaengendes Stueck, leer wenn nichts uebrig bleibt.
    """
    stripped = text.strip()
    tail = stripped[len(head) :].lstrip(" .!?\n") if head and stripped.startswith(head) else stripped
    return _sentence(tail)


def _build_jobs(
    data: Mapping[str, Any], fit_level: int
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Baut die Berufserfahrungen der Vorlage in der gewaehlten Kurzfassung.

    Die Vorlage verlangt zwei bis drei Blocke mit je zwei bis drei
    Aufgabepunkten. Eintraege ohne zwei Aufgabepunkte und die dritte Stelle
    auf Stufe 3 fallen weg. Stufe 0 kurzt nichts mit ``...``: ein Aufgabepunkt,
    der nicht vollstaendig in zwei Zeilen passt, und jede Station, die keinen
    Platz in der Vorlage findet, kommen in ``overflow`` fuer die zweite Seite.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        fit_level: Stufe der Kurzfassung.

    Returns:
        Blocke fuer den Schluessel ``experience``, die Titel der nirgends
        gedruckten Eintraege und die Eintraege fuer die zweite Seite.

    Raises:
        BlueFadeDataError: Wenn keine zwei brauchbaren Eintraege vorhanden sind.
    """
    records = _section_records(data, "experience")
    if not records:
        raise BlueFadeDataError("Das Masterprofil enthaelt keine Berufserfahrungen")
    if fit_level == 0:
        return _soft_jobs(records)
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    for record in records:
        title = _text_of(_first_field(record, _JOB_TITLE_KEYS))
        if not title:
            continue
        bullets = _string_list(_first_field(record, _JOB_BULLET_KEYS))
        if len(bullets) < _MIN_BULLETS_PER_JOB:
            dropped.append(title)
            continue
        kept.append(
            {
                "title": title,
                "org": _text_of(_first_field(record, _JOB_ORG_KEYS)),
                "date": _text_of(_first_field(record, _JOB_DATE_KEYS)),
                "bullets": bullets,
            }
        )
    limit = _MIN_JOB_BLOCKS if fit_level >= 3 else _MAX_JOB_BLOCKS
    dropped.extend(job["title"] for job in kept[limit:])
    kept = kept[:limit]
    if len(kept) < _MIN_JOB_BLOCKS:
        raise BlueFadeDataError(
            "Das Masterprofil hat zu wenig Berufserfahrungen mit zwei Aufgabepunkten",
        )
    blocks: list[dict[str, Any]] = []
    for index, job in enumerate(kept):
        bullet_limit = 2 if fit_level >= 2 else _MAX_JOB_BULLETS
        bullet_lines = 1 if fit_level >= 1 and index > 0 else _BULLET_LINES
        blocks.append(
            {
                "title": _shorten(
                    job["title"], _JOB_TITLE_WIDTH, "Helvetica-Bold", 9.15, _JOB_TITLE_LINES
                ),
                "org": _join(
                    _shorten(job["org"], 215, "Helvetica", 8.0, 1), job["date"]
                ),
                "bullets": [
                    _shorten(bullet, _BULLET_WIDTH, "Helvetica", 8.15, bullet_lines)
                    for bullet in job["bullets"][:bullet_limit]
                ],
            }
        )
    return blocks, dropped, []


def _soft_org(org: str, date: str) -> str:
    """Org-Zeile einer Station fuer eine Zeile der Vorlage ohne Auslassung.

    Args:
        org: Organisation der Station.
        date: Zeitraum der Station.

    Returns:
        Die gedruckte Org-Zeile, leer wenn kein Teilsatz in die Zeile passt.
    """
    joined = _join(org, date)
    if _fits(joined, _ORG_WIDTH, "Helvetica", 8.0, 1):
        return joined
    for source in (joined, org, date):
        head = _clause_prefix(source, _ORG_WIDTH, "Helvetica", 8.0, 1)
        if head:
            return head
    return ""


def _soft_jobs(
    records: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Berufserfahrungen der Stufe 0: alles ganz oder auf der zweiten Seite.

    Args:
        records: Berufserfahrungen aus dem Masterprofil in Druckreihenfolge.

    Returns:
        Blocke der ersten Seite (leere Titelliste, weil die zweite Seite alles
        nachdruckt) und die Eintraege fuer die zweite Seite.

    Raises:
        BlueFadeDataError: Wenn keine zwei Stationen zwei volle Aufgabepunkte
            in die Vorlage bringen.
    """
    blocks: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    for record in records:
        title = _text_of(_first_field(record, _JOB_TITLE_KEYS))
        if not title:
            continue
        bullets = _string_list(_first_field(record, _JOB_BULLET_KEYS))
        org = _text_of(_first_field(record, _JOB_ORG_KEYS))
        date = _text_of(_first_field(record, _JOB_DATE_KEYS))
        head = _clause_prefix(title, _JOB_TITLE_WIDTH, "Helvetica-Bold", 9.15, _JOB_TITLE_LINES)
        line = _soft_org(org, date)
        fitting = [
            bullet
            for bullet in bullets
            if _fits(bullet, _BULLET_WIDTH, "Helvetica", 8.15, _BULLET_LINES)
        ]
        enough = len(fitting) >= _MIN_BULLETS_PER_JOB
        if head and line and enough and len(blocks) < _MAX_JOB_BLOCKS:
            blocks.append({"title": head, "org": line, "bullets": fitting[:_MAX_JOB_BULLETS]})
            rest = fitting[_MAX_JOB_BULLETS:] + [
                bullet for bullet in bullets if bullet not in fitting
            ]
            if rest:
                overflow.append({"title": head, "org": "", "date": "", "bullets": rest})
            continue
        overflow.append({"title": title, "org": org, "date": date, "bullets": bullets})
    if len(blocks) < _MIN_JOB_BLOCKS:
        raise BlueFadeDataError(
            "Das Masterprofil hat zu wenig Berufserfahrungen mit zwei Aufgabepunkten",
        )
    return blocks, [], overflow


def _build_education(
    data: Mapping[str, Any], fit_level: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Baut die Ausbildungsblocke der Vorlage in der gewaehlten Kurzfassung.

    Stufe 0 druckt in die Vorlage nur, was vollstaendig passt; weitere
    Abschluesse und alle nicht gedruckten Ausbildungsdetails kommen in
    ``overflow`` fuer die zweite Seite.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        fit_level: Stufe der Kurzfassung.

    Returns:
        Blocke fuer den Schluessel ``education`` und die Eintraege fuer die
        zweite Seite.

    Raises:
        BlueFadeDataError: Wenn weniger als zwei Abschluesse vorhanden sind.
    """
    records = _section_records(data, "education")
    if len(records) < _EDU_BLOCKS:
        raise BlueFadeDataError("Der Lebenslauf braucht zwei Ausbildungsblocke aus dem Masterprofil")
    if fit_level == 0:
        return _soft_education(records)
    blocks: list[dict[str, Any]] = []
    for record in records[:_EDU_BLOCKS]:
        title = _text_of(_first_field(record, _EDU_TITLE_KEYS))
        degree = _text_of(_first_field(record, _EDU_DEGREE_KEYS))
        if not title or not degree:
            raise BlueFadeDataError("Ein Ausbildungsblock nennt keine Hochschule oder keinen Abschluss")
        detail = ""
        if fit_level < 3:
            detail_text = _first_field(record, _EDU_DETAIL_KEYS)
            detail = _shorten(
                " ".join(_string_list(detail_text)),
                _DEGREE_WIDTH,
                "Helvetica",
                7.55,
                _EDU_DETAIL_LINES,
            )
        blocks.append(
            {
                "title": _shorten(title, _EDU_TITLE_WIDTH, "Helvetica-Bold", 8.65, 1),
                "date": _text_of(_first_field(record, _EDU_DATE_KEYS)),
                "degree": _shorten(degree, _DEGREE_WIDTH, "Helvetica", 8.0, _DEGREE_LINES),
                "detail": detail,
            }
        )
    return blocks, []


def _soft_education(
    records: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Ausbildung der Stufe 0: volle Details, notfalls auf der zweiten Seite.

    Args:
        records: Ausbildungswege aus dem Masterprofil in Druckreihenfolge.

    Returns:
        Blocke der ersten Seite und die Eintraege fuer die zweite Seite; ein
        Eintrag mit ``detail_only`` druckt dort nur den fehlenden Text.

    Raises:
        BlueFadeDataError: Wenn ein Block weder Hochschule noch Abschluss nennt.
    """
    blocks: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    for record in records:
        title = _text_of(_first_field(record, _EDU_TITLE_KEYS))
        degree = _text_of(_first_field(record, _EDU_DEGREE_KEYS))
        if not title or not degree:
            raise BlueFadeDataError("Ein Ausbildungsblock nennt keine Hochschule oder keinen Abschluss")
        detail = " ".join(_string_list(_first_field(record, _EDU_DETAIL_KEYS)))
        date = _text_of(_first_field(record, _EDU_DATE_KEYS))
        head = _clause_prefix(title, _EDU_TITLE_WIDTH, "Helvetica-Bold", 8.65, 1)
        degree_head = _clause_prefix(degree, _DEGREE_WIDTH, "Helvetica", 8.0, _DEGREE_LINES)
        fits_detail = bool(detail) and _fits(detail, _DEGREE_WIDTH, "Helvetica", 7.55, _EDU_DETAIL_LINES)
        if blocks and len(blocks) >= _EDU_BLOCKS:
            overflow.append(
                {"title": title, "date": date, "degree": degree, "detail": detail, "detail_only": False}
            )
            continue
        if not head or not degree_head:
            overflow.append(
                {"title": title, "date": date, "degree": degree, "detail": detail, "detail_only": False}
            )
            continue
        blocks.append(
            {
                "title": head,
                "date": date,
                "degree": degree_head,
                "detail": detail if fits_detail else "",
            }
        )
        if detail and not fits_detail:
            overflow.append(
                {
                    "title": title,
                    "date": date,
                    "degree": "",
                    "detail": detail,
                    "detail_only": True,
                }
            )
    return blocks, overflow


def _build_sidebar(
    data: Mapping[str, Any], fit_level: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Baut die Seitenleistenfelder der Vorlage in der gewaehlten Kurzfassung.

    Stufe 0 kurzt nichts mit Auslassungspunkten: Kompetenzen, die nicht
    vollstaendig in die
    schmale Seitenleiste passen, gehen in ``overflow`` und werden auf der
    zweiten Seite vollstaendig gedruckt.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        fit_level: Stufe der Kurzfassung.

    Returns:
        Felder fuer den Schluessel ``sidebar_groups`` und die Kompetenzen fuer
        die zweite Seite.

    Raises:
        BlueFadeDataError: Wenn zu wenige Kompetenzen vorhanden sind.
    """
    records = _section_records(data, "competencies")
    if fit_level == 0:
        return _soft_sidebar(records)
    limit = _MAX_SIDE_GROUPS - 1 if fit_level >= 3 else _MAX_SIDE_GROUPS
    groups: list[dict[str, Any]] = []
    for record in records[:limit]:
        heading = _text_of(_first_field(record, _HEADING_KEYS))
        if not heading:
            continue
        capabilities = _string_list(_first_field(record, _CAPABILITY_KEYS))
        if not capabilities:
            summary = _text_of(_first_field(record, _SUMMARY_KEYS))
            capabilities = [summary] if summary else []
        if not capabilities:
            continue
        entry: dict[str, Any] = {
            "icon": _text_of(_first_field(record, _ICON_KEYS)) or "other",
            "heading": _shorten(heading.upper(), _HEADING_WIDTH, "Helvetica-Bold", 7.8, 1),
            "capabilities": [
                _shorten(capability, _CAPABILITY_WIDTH, "Helvetica", 7.25, _CAPABILITY_LINES)
                for capability in capabilities[:2]
            ],
        }
        tools = _first_field(record, _TOOLS_KEYS)
        tools_text = _join(*_string_list(tools)) if not isinstance(tools, str) else _text_of(tools)
        if fit_level < 2 and tools_text:
            entry["tools"] = _shorten(tools_text, _TOOLS_WIDTH, "Helvetica", 6.95, _TOOLS_LINES)
        groups.append(entry)
    if len(groups) < _MIN_SIDE_GROUPS:
        raise BlueFadeDataError(
            "Das Masterprofil nennt zu wenige benannte Kompetenzen fuer den Lebenslauf",
        )
    return groups, []


def _soft_sidebar(
    records: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Seitenleiste der Stufe 0 mit ganzen Teilsaetzen und Rest auf Seite zwei.

    Args:
        records: Kompetenzen aus dem Masterprofil in Druckreihenfolge.

    Returns:
        Seitenleistenfelder der ersten Seite und die Kompetenzen, die dort
        keinen Platz fanden.

    Raises:
        BlueFadeDataError: Wenn weniger als vier Gruppen uebrig bleiben.
    """
    groups: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    for record in records:
        heading = _text_of(_first_field(record, _HEADING_KEYS))
        if not heading:
            continue
        capabilities = _string_list(_first_field(record, _CAPABILITY_KEYS))
        if not capabilities:
            summary = _text_of(_first_field(record, _SUMMARY_KEYS))
            capabilities = [summary] if summary else []
        if not capabilities:
            continue
        heading_lines = _wrap_lines(heading.upper(), _HEADING_WIDTH, "Helvetica-Bold", 7.8)
        if len(heading_lines) > 2:
            overflow.append({"heading": heading, "details": capabilities})
            continue
        kept_caps: list[str] = []
        for capability in capabilities[:2]:
            if _fits(capability, _CAPABILITY_WIDTH, "Helvetica", 7.25, _CAPABILITY_LINES):
                kept_caps.append(capability)
                continue
            head = _list_clause(capability, _CAPABILITY_WIDTH, "Helvetica", 7.25, _CAPABILITY_LINES)
            if head:
                kept_caps.append(head)
        if not kept_caps:
            overflow.append({"heading": heading, "details": capabilities})
            continue
        if len(groups) >= _MAX_SIDE_GROUPS:
            overflow.append({"heading": heading, "details": capabilities})
            continue
        entry: dict[str, Any] = {
            "icon": _text_of(_first_field(record, _ICON_KEYS)) or "other",
            "heading": heading,
            "capabilities": kept_caps,
        }
        tools = _first_field(record, _TOOLS_KEYS)
        tools_text = _join(*_string_list(tools)) if not isinstance(tools, str) else _text_of(tools)
        if tools_text:
            if _fits(tools_text, _TOOLS_WIDTH, "Helvetica", 6.95, _TOOLS_LINES):
                entry["tools"] = tools_text
            else:
                head = _list_clause(tools_text, _TOOLS_WIDTH, "Helvetica", 6.95, _TOOLS_LINES)
                if head:
                    entry["tools"] = head
        if _side_depth(groups + [entry]) < _SIDE_FLOOR:
            overflow.append({"heading": heading, "details": capabilities})
            continue
        groups.append(entry)
    if len(groups) < _MIN_SIDE_GROUPS:
        raise BlueFadeDataError(
            "Das Masterprofil nennt zu wenige benannte Kompetenzen fuer den Lebenslauf",
        )
    return groups, overflow


def _build_languages(
    data: Mapping[str, Any], language: Optional[str] = None, soft: bool = False
) -> list[str]:
    """Liest Sprachkenntnisse des Masterprofils fuer die Vorlage.

    Kein Masterprofil fuehrt Sprachfelder; deshalb greift fuer den deutschen
    und englischen Lebenslauf die Ubernahme aus der jeweiligen Vorlage
    (``LANGUAGE_KNOWLEDGE``). Eigene Sprachfelder des Masterprofils haben immer
    Vorrang.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.
        language: ``"de"`` oder ``"en"``; ohne Angabe wird nichts uebernommen.
        soft: ``True`` in Stufe 0, wo nichts mit ``...`` abgeschnitten wird.

    Returns:
        Zeilentexte der Sprachkenntnisse, leer wenn keine eingetragen sind.
    """
    raw: Any = None
    for key in _LANGUAGE_KEYS:
        raw = data.get(key)
        if raw:
            break
    if not raw and language in LANGUAGE_KNOWLEDGE:
        raw = list(LANGUAGE_KNOWLEDGE[language])
    if isinstance(raw, Mapping):
        raw = raw.get("items", [])
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        return []
    lines: list[str] = []
    for entry in raw:
        if isinstance(entry, str):
            if entry.strip():
                lines.append(entry.strip())
            continue
        if not isinstance(entry, Mapping):
            continue
        name = _text_of(entry.get("name")) or _text_of(entry.get("language"))
        if not name:
            continue
        lines.append(_join(name, _text_of(entry.get("level"))))
    if soft:
        return [
            _clause_prefix(line, _SIDE_W - 32, "Helvetica", 7.2, 1) or line
            for line in lines
        ]
    return [_shorten(line, _SIDE_W - 32, "Helvetica", 7.2, 1) for line in lines]


def _tool_groups(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Werkzeuggruppen des Masterprofils, fertig umgebrochen fuer die Seite.

    Args:
        data: Masterprofil oder Druckdaten aus der Auswahl.

    Returns:
        Gruppen mit ``name`` (eine Zeile) und ``lines`` (wert Zeilen); leer,
        wenn das Masterprofil keine Werkzeuge nennt.
    """
    raw: Any = data.get("tools")
    if isinstance(raw, Mapping):
        raw = raw.get("items", [])
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        return []
    groups: list[dict[str, Any]] = []
    for entry in raw:
        name = ""
        value = ""
        if isinstance(entry, str):
            value = entry.strip()
        elif isinstance(entry, Mapping):
            name = _text_of(_first_field(entry, _HEADING_KEYS))
            value = _join(*_string_list(_first_field(entry, _TOOLS_KEYS)))
        elif isinstance(entry, Sequence):
            parts = [_text_of(part) for part in entry if _text_of(part)]
            if len(parts) >= 2:
                name, value = parts[0], " | ".join(parts[1:])
            elif parts:
                value = parts[0]
        if not value:
            continue
        head = (
            _clause_prefix(name, _PANEL_NAME_WIDTH, "Helvetica-Bold", 7.6, 1)
            if name
            else ""
        )
        try:
            value_lines = _wrap_lines(value, _PANEL_VALUE_WIDTH, "Helvetica", 6.95)
        except BlueFadeDataError:
            continue
        if head or value_lines:
            groups.append({"name": head, "lines": value_lines})
    return groups


def _panel_height(groups: Sequence[Mapping[str, Any]]) -> float:
    """Hoehe des Werkzeugpanels in der Seitenleiste.

    Args:
        groups: Gruppen aus ``_tool_groups``.

    Returns:
        Benotigter vertikaler Raum in pt, einschiesslich Beschriftung.
    """
    height = _PANEL_LABEL_STEP
    for group in groups:
        if group["name"]:
            height += _PANEL_NAME_STEP
        height += _PANEL_VALUE_STEP * len(group["lines"])
        height += _PANEL_GROUP_GAP
    return height


def _side_depth(groups: Sequence[Mapping[str, Any]]) -> float:
    """Tiefster Punkt, den die Seitenleiste der Vorlage erreicht.

    Args:
        groups: Seitenleistenfelder der Vorlage.

    Returns:
        Tiefster gezeichneter Punkt der Seitenleiste in pt.

    Raises:
        BlueFadeDataError: Wenn ein Feld zu breite Woerter enthaelt.
    """
    y = _SIDE_START
    for group in groups:
        heading = str(group["heading"]).upper()
        heading_lines = _line_count(heading, _HEADING_WIDTH, "Helvetica-Bold", 7.8)
        y -= _SIDE_HEAD_GAP * max(1, min(heading_lines, MAX_SIDEBAR_HEADING_LINES))
        for capability in group["capabilities"]:
            y -= _SIDE_CAP_STEP * _line_count(capability, _CAPABILITY_WIDTH, "Helvetica", 7.25)
        tools = group.get("tools")
        if tools:
            y -= _SIDE_TOOLS_GAP
            y -= _SIDE_TOOLS_STEP * _line_count(tools, _TOOLS_WIDTH, "Helvetica", 6.95)
        y -= _SIDE_GROUP_TAIL
    return y


def _main_depth(profile: str, jobs: Sequence[Mapping[str, Any]], education: Sequence[Mapping[str, Any]]) -> float:
    """Tiefster Punkt, den die Hauptspalte der Vorlage erreicht.

    Args:
        profile: Profiltext der Vorlage.
        jobs: Berufserfahrungen der Vorlage.
        education: Ausbildungsblocke der Vorlage.

    Returns:
        Tiefster gezeichneter Punkt der Hauptspalte in pt.

    Raises:
        BlueFadeDataError: Wenn ein Feld zu breite Woerter enthaelt.
    """
    ymain = _MAIN_PROFILE_START
    ymain -= _MAIN_PROFILE_STEP * _line_count(profile, _PROFILE_WIDTH, "Helvetica", 8.55)
    ymain -= _MAIN_PROFILE_TAIL
    ymain -= _MAIN_RULE_GAP
    ymain -= _MAIN_LABEL_GAP
    for index, job in enumerate(jobs):
        ymain -= _MAIN_TITLE_STEP * _line_count(job["title"], _JOB_TITLE_WIDTH, "Helvetica-Bold", 9.15)
        ymain -= _MAIN_ORG_STEP
        for bullet in job["bullets"]:
            ymain -= _MAIN_BULLET_STEP * _line_count(bullet, _BULLET_WIDTH, "Helvetica", 8.15)
            ymain -= _MAIN_BULLET_TAIL
        if index < len(jobs) - 1:
            ymain -= _MAIN_BLOCK_GAP
    ymain -= _MAIN_RULE_GAP
    ymain -= _MAIN_EDU_LABEL_GAP
    for block in education:
        ymain -= _MAIN_EDU_TITLE_STEP
        ymain -= _MAIN_EDU_DEGREE_STEP * _line_count(block["degree"], _DEGREE_WIDTH, "Helvetica", 8.0)
        if block["detail"]:
            ymain -= _MAIN_EDU_DETAIL_STEP * _line_count(block["detail"], _DEGREE_WIDTH, "Helvetica", 7.55)
        ymain -= _MAIN_EDU_TAIL
    return ymain


def _text_row(
    text: str,
    kind: str,
    width: float,
    font: str,
    size: float,
    step: float,
    gap: float = 0.0,
    date: str = "",
) -> dict[str, Any]:
    """Eine Zeilengruppe der zweiten Seite, fertig umgebrochen.

    Args:
        text: Vorgesehener Text.
        kind: ``label``, ``title``, ``meta``, ``bullet`` oder ``text``.
        width: Breite, bis der Text umgebrochen werden darf.
        font: Schrift an dieser Stelle.
        size: Schriftgroesse in pt.
        step: Abstand der Zeilen untereinander in pt.
        gap: Abstand zur naechsten Zeilengruppe in pt.
        date: optionaler rechtsbuendiger Zusatz (etwa der Zeitraum).

    Returns:
        Zeilengruppe fuer ``continuation``.
    """
    return {
        "kind": kind,
        "lines": _wrap_lines(text, width, font, size),
        "font": font,
        "size": size,
        "step": step,
        "gap": gap,
        "date": date,
    }


def _row_height(row: Mapping[str, Any]) -> float:
    """Vertikaler Raum, den eine Zeilengruppe der zweiten Seite braucht.

    Args:
        row: Zeilengruppe aus ``_text_row``.

    Returns:
        Hoehe in pt, einschiesslich des Abstandes danach.
    """
    return float(len(row["lines"]) * float(row["step"]) + float(row.get("gap", 0.0)))


def _job_rows(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Zeilengruppen einer Berufserfahrung auf der zweiten Seite.

    Args:
        entry: Eintrag aus dem Berufserfahrungs-Ueberlauf.

    Returns:
        Zeilengruppen in Druckreihenfolge, leer wenn nichts zu drucken bleibt.
    """
    rows: list[dict[str, Any]] = []
    if entry.get("title"):
        rows.append(
            _text_row(
                str(entry["title"]),
                "title",
                _CONT_WIDTH,
                "Helvetica-Bold",
                9.15,
                _CONT_TITLE_STEP,
                1.5 if entry.get("org") else 3.0,
            )
        )
    if entry.get("org"):
        rows.append(
            _text_row(
                _join(str(entry["org"]), str(entry.get("date", ""))),
                "meta",
                _CONT_WIDTH,
                "Helvetica",
                8.0,
                _CONT_META_STEP,
                2.5,
            )
        )
    for bullet in entry.get("bullets", []):
        rows.append(
            _text_row(bullet, "bullet", _CONT_BULLET_WIDTH, "Helvetica", 8.15, _CONT_BULLET_STEP, 2.5)
        )
    return rows


def _education_rows(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Zeilengruppen einer Ausbildung auf der zweiten Seite.

    Args:
        entry: Eintrag aus dem Ausbildungs-Ueberlauf. Bei ``detail_only``
            steht zusaetzlich die Hochschule ueber dem nachgeholten Detail,
            damit jeder Detailblock weiss, zu welchem Abschluss gehoert.

    Returns:
        Zeilengruppen in Druckreihenfolge.
    """
    rows: list[dict[str, Any]] = []
    if not entry.get("detail_only"):
        rows.append(
            _text_row(
                str(entry.get("title", "")),
                "title",
                _CONT_WIDTH - 90.0,
                "Helvetica-Bold",
                8.65,
                _CONT_TITLE_STEP,
                1.5,
                date=str(entry.get("date", "")),
            )
        )
        if entry.get("degree"):
            rows.append(
                _text_row(str(entry["degree"]), "text", _CONT_WIDTH, "Helvetica", 8.0, 9.5, 1.5)
            )
    elif entry.get("title"):
        rows.append(
            _text_row(
                str(entry["title"]),
                "meta",
                _CONT_WIDTH - 90.0,
                "Helvetica-Bold",
                8.0,
                _CONT_META_STEP - 2.5,
                1.0,
                date=str(entry.get("date", "")),
            )
        )
    if entry.get("detail"):
        rows.append(
            _text_row(str(entry["detail"]), "text", _CONT_WIDTH, "Helvetica", 7.55, 8.8, 0.0)
        )
    return rows


def _competency_rows(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Zeilengruppen einer Kompetenz, die in der Seitenleiste fehlte.

    Args:
        entry: Kompetenz aus dem Seitenleisten-Ueberlauf.

    Returns:
        Zeilengruppen in Druckreihenfolge.
    """
    rows: list[dict[str, Any]] = [
        _text_row(str(entry["heading"]), "title", _CONT_WIDTH, "Helvetica-Bold", 8.6, 11.0, 1.5)
    ]
    for detail in entry.get("details", []):
        rows.append(_text_row(detail, "text", _CONT_WIDTH, "Helvetica", 7.5, 9.0, 1.5))
    return rows


def _continuation_plan(
    jobs: Sequence[Mapping[str, Any]],
    education: Sequence[Mapping[str, Any]],
    profile_rest: str,
    competencies: Sequence[Mapping[str, Any]],
    labels: Mapping[str, str],
    photo_h: float = 0.0,
) -> tuple[dict[str, Any], list[str]]:
    """Plant die zweite Seite und meldet, was trotzdem nicht gedruckt wird.

    Pflichtbloecke haben Vorrang: reichten Berufserfahrung, Ausbildung und
    Profil nicht auf eine Seite, meldet das Modul die Stufe als unbrauchbar,
    damit die Bewerbungsmappe die naechste Kurzfassung versucht. Die uebrigen
    Profilsaetze eroeffnen die zweite Seite unter der schlichten Ueberschrift
    ``PROFIL``, weil der Seitenkopf bereits "Fortsetzung" heisst. Kompetenzen
    fuellen den Rest auf; was dort keinen Platz mehr findet, steht zurueck.

    Args:
        jobs: Ueberlauf der Berufserfahrungen.
        education: Ueberlauf der Ausbildung.
        profile_rest: Profilsaetze, die nicht auf der ersten Seite standen.
        competencies: Ueberlauf der Seitenleistenkompetenzen.
        labels: Beschriftungen aus dem Datenbaum.
        photo_h: hoehe eines Fotos auf der zweiten Seite, das den Textanfang
            nach unten schiebt; sonst 0.

    Returns:
        Plan fur den Schluessel ``continuation`` und die Titel der nirgends
        gedruckten Kompetenzen.

    Raises:
        BlueFadeDataError: Wenn die Pflichtbloecke nicht auf eine Seite passen.
    """
    blocks: list[dict[str, Any]] = []
    not_printed: list[str] = []
    y = _CONT_TOP - _CONT_HEAD_STEP - 14.0
    if photo_h > 0:
        y -= photo_h + _CONT_BLOCK_GAP
    if profile_rest:
        rows = [
            _text_row(profile_rest, "text", _CONT_WIDTH, "Helvetica", 8.55, _MAIN_PROFILE_STEP, 0.0)
        ]
        needed = _CONT_HEADING_STEP + sum(_row_height(row) for row in rows) + _CONT_BLOCK_GAP
        if y - needed < _CONT_FLOOR:
            raise BlueFadeDataError(
                "Der Fortsetzungsteil des Lebenslaufs passt nicht auf eine zweite Seite",
            )
        blocks.append({"heading": labels.get("profile", "Profil"), "rows": rows})
        y -= needed
    for heading_key, heading_default, entries, builder in (
        ("experience_continuation", "Berufserfahrung (Fortsetzung)", jobs, _job_rows),
        ("education_continuation", "Ausbildung im Detail", education, _education_rows),
    ):
        if not entries:
            continue
        rows = [row for entry in entries for row in builder(entry)]
        needed = _CONT_HEADING_STEP + sum(_row_height(row) for row in rows) + _CONT_BLOCK_GAP
        if y - needed < _CONT_FLOOR:
            raise BlueFadeDataError(
                "Der Fortsetzungsteil des Lebenslaufs passt nicht auf eine zweite Seite",
            )
        blocks.append({"heading": labels.get(heading_key, heading_default), "rows": rows})
        y -= needed
    if competencies:
        heading = labels.get("competencies", "Kompetenzen im Detail")
        filled: list[dict[str, Any]] = []
        used = 0.0
        for entry in competencies:
            entry_rows = _competency_rows(entry)
            needed = sum(_row_height(row) for row in entry_rows)
            if y - (_CONT_HEADING_STEP + used + needed) < _CONT_FLOOR:
                not_printed.append(str(entry["heading"]))
                continue
            filled.extend(entry_rows)
            used += needed
        if filled:
            blocks.append({"heading": heading, "rows": filled})
    return {"blocks": blocks}, not_printed


def _image_size(path: str) -> tuple[int, int]:
    """Liest Breite und Hoehe aus dem Kopf einer PNG- oder JPEG-Datei.

    Args:
        path: Pfad zur Bilddatei.

    Returns:
        Bildmasse in Pixeln.

    Raises:
        ValueError: Wenn kein bekanntes Bildformat erkannt wird.
        OSError: Wenn die Datei nicht lesbar ist.
    """
    with open(path, "rb") as handle:
        head = handle.read(24)
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if head.startswith(b"\xff\xd8"):
            handle.seek(2)
            while True:
                marker = handle.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    break
                kind = marker[1]
                if kind in (0xC0, 0xC1, 0xC2, 0xC3):
                    frame = handle.read(5)
                    return int.from_bytes(frame[3:5], "big"), int.from_bytes(frame[1:3], "big")
                if kind in (0xD8, 0x01) or 0xD0 <= kind <= 0xD9:
                    continue
                chunk = handle.read(2)
                if len(chunk) < 2:
                    break
                handle.seek(int.from_bytes(chunk, "big") - 2, os.SEEK_CUR)
    raise ValueError(f"Bildformat nicht erkannt: {path}")


def _default_photo_path() -> str:
    """Bewerbungsfoto des Vorlagenordners, wie es die anderen Adapter nutzen.

    Returns:
        Pfad zu ``Bewerbungsfoto_Anzug.png``, leer wenn es das Bild nicht gibt.
    """
    photo = Path(__file__).resolve().parents[2] / "templates" / "Bewerbungsfoto_Anzug.png"
    return str(photo) if photo.is_file() else ""


def _photo_block(path: str) -> dict[str, Any]:
    """Bildmasse des Bewerbungsfotos fuer den Adapter.

    Args:
        path: Pfad zum Bild.

    Returns:
        Bildpfad und Boxmasse, leer wenn der Pfad fehlt oder kein lesbares Bild
        ist.
    """
    if not path or not os.path.isfile(path):
        return {}
    try:
        width, height = _image_size(path)
    except (OSError, ValueError):
        return {}
    if width <= 0 or height <= 0:
        return {}
    ratio = height / width
    box_w = _PHOTO_WIDTH
    box_h = box_w * ratio
    if box_h > _PHOTO_HEIGHT:
        box_h = _PHOTO_HEIGHT
        box_w = box_h / ratio
    return {"path": path, "w": round(box_w, 2), "h": round(box_h, 2)}


def _panel_rows(
    groups: Sequence[Mapping[str, Any]], x: float, y_top: float, label: str
) -> list[dict[str, Any]]:
    """Positionierte Zeilen des Werkzeugpanels fuer den Adapter.

    Args:
        groups: Gruppen aus ``_tool_groups``.
        x: Linke Kante des Panels.
        y_top: oberster Rand, ab dem das Panel gezeichnet wird.
        label: Ueberschrift des Panels.

    Returns:
        Zeilen mit ``kind`` (``plabel``, ``pname``, ``pline``), Text, Position
        und Schrift; der Adapter malt sie unveraendert.
    """
    rows: list[dict[str, Any]] = [
        {
            "kind": "plabel",
            "text": label.upper(),
            "x": x,
            "y": y_top - _PANEL_LABEL_STEP,
            "size": 7.8,
        }
    ]
    y = y_top - _PANEL_LABEL_STEP
    for group in groups:
        if group["name"]:
            y -= _PANEL_NAME_STEP
            rows.append({"kind": "pname", "text": str(group["name"]), "x": x, "y": y, "size": 7.6})
        for line in group["lines"]:
            y -= _PANEL_VALUE_STEP
            rows.append({"kind": "pline", "text": str(line), "x": x, "y": y, "size": 6.95})
        y -= _PANEL_GROUP_GAP
    return rows


def _continuation_page(
    blocks: Sequence[Mapping[str, Any]],
    languages: Sequence[str],
    photo: Optional[Mapping[str, Any]],
    labels: Mapping[str, str],
) -> dict[str, Any]:
    """Fertigt den Bauplan der zweiten Seite aus den uebergeplanten Abschnitten.

    Args:
        blocks: Abschnitte des Fortsetzungsplans in Druckreihenfolge.
        languages: Sprachzeilen, die auf der ersten Seite keinen Platz fanden.
        photo: positionsloser Bildblock (Pfad, Masse, x, y) oder ``None``, wenn
            das Foto auf Seite eins steht.
        labels: Abschnittsueberschriften des Lebenslaufs.

    Returns:
        Plan mit Kopf, Kopfzeile, Reihen, Foto und tiefstem Punkt; ``rows`` ist
        leer, wenn nichts zu setzen ist.
    """
    rows: list[dict[str, Any]] = []
    used = _CONT_TOP - (float(photo["h"]) + _CONT_BLOCK_GAP if photo else 0.0)
    for index, block in enumerate(blocks):
        if index:
            rows.append({"kind": "rule", "y": used - 5})
            used -= _CONT_RULE_H
        rows.append(
            {
                "kind": "heading",
                "y": used - 7.5,
                "text": str(block["heading"]).upper(),
            }
        )
        used -= _CONT_HEAD_H
        for row in block["rows"]:
            rows.append({**row, "y": used - float(row["step"])})
            used -= _row_height(row)
    if languages:
        rows.append({"kind": "rule", "y": used - 5})
        used -= _CONT_RULE_H
        rows.append({"kind": "heading", "y": used - 7.5, "text": labels["languages"].upper()})
        used -= _CONT_HEAD_H
        for line in languages:
            row = _text_row(line, "text", _CONT_WIDTH, "Helvetica", 8.2, 10.0, 0.0)
            rows.append({**row, "y": used - float(row["step"])})
            used -= _row_height(row)
    return {
        "title": "Lebenslauf - Fortsetzung",
        "rule_y": _CONT_TOP - 8,
        "rows": rows,
        "photo": dict(photo) if photo else {},
        "bottom": used,
    }


def build_bluefade_payload(
    data: Mapping[str, Any],
    fit_level: int = 0,
    language: Optional[str] = None,
) -> BlueFadeBuild:
    """Baut den Datenbaum der Vorlage fuer eine Stufe der Kurzfassung.

    Auf Stufe 0 ergaenzt der Baum eine zweite Seite: Alles, was nicht vollstaendig
    auf die erste Seite passt, steht als fertige Zeilen im Schluessel
    ``continuation``, dazu Foto- und Werkzeugpanelplatz. Ab Stufe 1 kuerzt die
    Vorlage mit Auslassungspunkten und bleibt bei einer Seite.

    Args:
        data: Druckdaten aus ``build_cv_payload`` oder direktes Masterprofil.
        fit_level: Stufe der Kurzfassung, siehe ``LEVEL_LABELS``.
        language: ``"de"`` oder ``"en"``; ohne Angabe werden keine Sprachen aus
            der Vorlage uebernommen.

    Returns:
        Der fertige Datenbaum.

    Raises:
        BlueFadeDataError: Wenn das Material nicht in die Vorlage passt, weil
            Bereiche fehlen, ein Wort breiter als ihr Feld ist oder die zweite
            Seite nicht ausreicht.
    """
    if fit_level not in FIT_LEVELS:
        raise BlueFadeDataError(f"Unbekannte Stufe der Kurzfassung: {fit_level}")
    soft = fit_level == 0
    labels = {
        "technical_strengths": "Kernkompetenzen",
        "profile": "Profil",
        "experience": "Berufserfahrung",
        "education": "Ausbildung",
        "languages": "Sprachen",
    }
    role, tagline = _identity(data, soft)
    jobs, dropped, job_overflow = _build_jobs(data, fit_level)
    education, education_overflow = _build_education(data, fit_level)
    sidebar, competency_overflow = _build_sidebar(data, fit_level)
    profile_source = _text_of(data.get("profile"))
    profile_rest = ""
    if soft:
        profile, profile_rest = _sentences_up_to(
            profile_source, _PROFILE_WIDTH, "Helvetica", 8.55, _MAX_PROFILE_LINES
        )
        if not profile:
            profile = _shorten(profile_source, _PROFILE_WIDTH, "Helvetica", 8.55, _MAX_PROFILE_LINES)
    else:
        profile = _shorten(
            profile_source,
            _PROFILE_WIDTH,
            "Helvetica",
            8.55,
            _MAX_PROFILE_LINES - 1 if fit_level >= 3 else _MAX_PROFILE_LINES,
        )
    language_lines = _build_languages(data, language, soft)
    side_languages = language_lines[:_LANGUAGE_LINES]
    language_overflow = language_lines[_LANGUAGE_LINES:]
    panel = _tool_groups(data) if soft else []
    photo = _photo_block(_text_of(data.get("photo")) or _default_photo_path()) if soft else {}
    side_bottom = _side_depth(sidebar)
    side_room = side_bottom - _SIDE_EXTRA_FLOOR - _SIDE_EXTRA_GAP
    photo_h = float(photo.get("h", 0.0))
    photo_on_side = bool(photo) and side_room >= photo_h
    photo_cont = (
        {**photo, "x": _CONT_X, "y": _CONT_TOP - photo_h} if photo and not photo_on_side else None
    )
    tools_label = "Tools" if language == "en" else "Werkzeuge"
    if soft:
        plan, not_printed = _continuation_plan(
            job_overflow,
            education_overflow,
            profile_rest,
            competency_overflow,
            labels,
            photo_h if photo_cont else 0.0,
        )
    else:
        plan, not_printed = {"blocks": []}, []
    continuation = _continuation_page(
        plan["blocks"],
        language_overflow if soft else [],
        photo_cont,
        labels,
    )
    tools_panel: list[dict[str, Any]] = []
    if panel:
        on_second_page = bool(continuation["rows"] or continuation.get("photo"))
        panel_top = side_bottom - _SIDE_EXTRA_GAP
        if photo_on_side:
            panel_top -= photo_h + _SIDE_EXTRA_GAP
        if not on_second_page and panel_top - _panel_height(panel) >= _SIDE_EXTRA_FLOOR:
            tools_panel = _panel_rows(panel, _CONT_SIDE_PANEL_X, panel_top, tools_label)
        elif _CONT_SIDE_PANEL_TOP - _panel_height(panel) >= _CONT_SIDE_FLOOR:
            continuation["panel"] = _panel_rows(
                panel, _CONT_SIDE_PANEL_X, _CONT_SIDE_PANEL_TOP, tools_label
            )
        else:
            not_printed.append(tools_label)
    payload: dict[str, Any] = {
        "role_title": role,
        "tagline": tagline,
        "profile": profile,
        "experience": jobs,
        "education": education,
        "sidebar_groups": sidebar,
        "languages": side_languages,
        "labels": labels,
    }
    if soft:
        payload["profile_rest"] = profile_rest
        payload["photo"] = (
            {**photo, "x": (_SIDE_W - photo["w"]) / 2.0, "y": _SIDE_EXTRA_FLOOR}
            if photo_on_side
            else {}
        )
        payload["photo_page"] = "side" if photo_on_side else ("cont" if photo else "")
        payload["tools_panel"] = tools_panel
        payload["continuation"] = continuation
    if _side_depth(sidebar) < _SIDE_FLOOR:
        raise BlueFadeDataError(
            "Die Seitenleiste des Lebenslaufs reicht bis unter die Fusszeile",
        )
    if _main_depth(profile, jobs, education) < _MAIN_FLOOR:
        raise BlueFadeDataError(
            "Der Hauptteil des Lebenslaufs reicht bis unter die Fusszeile",
        )
    return BlueFadeBuild(
        payload=payload,
        fit_level=fit_level,
        dropped_jobs=tuple(dropped) + tuple(not_printed),
    )
