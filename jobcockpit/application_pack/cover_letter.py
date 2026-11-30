"""Schema fuer den variablen Anschreiben-Inhalt (T11).

Das LLM liefert ausschliesslich die variablen Textteile als JSON gemaess der
Vorlagenstruktur: ``recipient_lines`` (1 bis 4), ``date``, ``subject``,
``greeting``, ``paragraphs`` (1 bis 6, je mit ``evidence_refs``) und
``closing``. Der Wrapper prueft vor dem Rendern Anzahl- und Zeilenlimits,
damit Verstoesse klar gemeldet werden und nicht erst als Rendererabsturz.

Die Limits sind konservative Vorpruefungen aus der festen Typografie des
Masters (Anschreiben_BlueFade_Strength_First_Master_v2.py): Rumpfbreite
382 pt bei 8,95 pt Helvetica ergeben rund 85 Zeichen pro Zeile; der
gesperrte Block bis zur Unterschrift faesst hoechstens etwa 29
Umbruchzeilen. Der Renderer bleibt die letzte Instanz; seine Meldung wird
bei Verstossen weitergereicht.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from jobcockpit.application_pack.exceptions import CoverLetterSchemaError

#: Anzahllimits der Vorlage.
RECIPIENT_MIN_LINES = 1
RECIPIENT_MAX_LINES = 4
PARAGRAPH_MIN = 1
PARAGRAPH_MAX = 6

#: Konservative Zeichenlimits (Vorpruefung der festen Master-Typografie).
RECIPIENT_LINE_MAX_CHARS = 50
DATE_MAX_CHARS = 30
SUBJECT_MAX_CHARS = 130
GREETING_MAX_CHARS = 80
CLOSING_MAX_CHARS = 80
PARAGRAPH_MAX_CHARS = 600
TOTAL_BODY_MAX_CHARS = 2200

#: Pflichtschluessel des Anschreiben-JSONs.
_REQUIRED_KEYS: tuple[str, ...] = (
    "recipient_lines",
    "date",
    "subject",
    "greeting",
    "paragraphs",
    "closing",
)


@dataclass(frozen=True)
class CoverParagraph:
    """Ein Absatz mit seinen Beleg-Referenzen (Belegpflicht).

    Attribute:
        text: Der Absatztext (wird dem Renderer ohne Referenzen uebergeben).
        evidence_refs: Referenzen auf Master-Eintraege
            (``master:experience:0`` ...) oder auf freigegebene
            Evidence-Ledger-IDs. Mindestens eine Referenz pro Absatz.
    """

    text: str
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True)
class CoverLetterDraft:
    """Validierter variabler Anschreiben-Inhalt.

    Attribute:
        recipient_lines: 1 bis 4 Adresszeilen.
        date: Datumszeile.
        subject: Betreff (max. zwei Umbruchzeilen).
        greeting: Anrede (eine Zeile).
        paragraphs: 1 bis 6 Absaetze mit Belegen.
        closing: Grussformel (eine Zeile).
    """

    recipient_lines: tuple[str, ...]
    date: str
    subject: str
    greeting: str
    paragraphs: tuple[CoverParagraph, ...]
    closing: str

    def to_renderer_payload(self) -> dict[str, Any]:
        """Liefert das JSON fuer den Vorlagen-Renderer (ohne evidence_refs).

        Returns:
            Dict mit genau den sechs Schluesseln der Vorlage.
        """
        return {
            "recipient_lines": list(self.recipient_lines),
            "date": self.date,
            "subject": self.subject,
            "greeting": self.greeting,
            "paragraphs": [p.text for p in self.paragraphs],
            "closing": self.closing,
        }


def _require_text(value: Any, field: str) -> str:
    """Prueft einen Pflichttext und liefert ihn zurueck.

    Args:
        value: Zu pruefender Wert.
        field: Feldname fuer die Fehlermeldung.

    Returns:
        Der Text (getrimt am Rand).

    Raises:
        CoverLetterSchemaError: Kein Text oder leer.
    """
    if not isinstance(value, str) or not value.strip():
        raise CoverLetterSchemaError(
            f"Anschreiben-Feld '{field}' muss ein nicht leerer Text sein",
            details=type(value).__name__,
        )
    return value.strip()


def _require_max_chars(value: str, limit: int, field: str) -> str:
    """Prueft ein konservatives Zeichenlimit.

    Args:
        value: Gepruefter Text.
        limit: Erlaubte maximale Zeichenanzahl.
        field: Feldname fuer die Fehlermeldung.

    Returns:
        Der Text unveraendert.

    Raises:
        CoverLetterSchemaError: Limit ueberschritten.
    """
    if len(value) > limit:
        raise CoverLetterSchemaError(
            f"Anschreiben-Feld '{field}' ueberschreitet {limit} Zeichen",
            details=f"{len(value)} Zeichen",
        )
    return value


def draft_to_payload(draft: CoverLetterDraft) -> dict[str, Any]:
    """Kehrt einen validierten Entwurf in das Eingabe-Schema zurueck (T58).

    ``parse_cover_letter_payload`` verlangt pro Absatz die Belegreferenzen;
    ``to_renderer_payload`` liefert sie dem Renderer gerade nicht. Wer einen
    fertigen ``CoverLetterDraft`` erneut durch
    ``generate_application_documents`` schicken will, braucht diese Form.

    Args:
        draft: Validierter Anschreiben-Entwurf.

    Returns:
        JSON-Objekt mit den sechs Pflichtschluesseln, Absaetze wieder als
        Objekte mit ``text`` und ``evidence_refs``.
    """
    return {
        "recipient_lines": list(draft.recipient_lines),
        "date": draft.date,
        "subject": draft.subject,
        "greeting": draft.greeting,
        "paragraphs": [
            {"text": paragraph.text, "evidence_refs": list(paragraph.evidence_refs)}
            for paragraph in draft.paragraphs
        ],
        "closing": draft.closing,
    }


def parse_cover_letter_payload(payload: Mapping[str, Any]) -> CoverLetterDraft:
    """Validiert den Anschreiben-Inhalt streng gegen Schema und Limits.

    Args:
        payload: JSON-artiger Inhalt mit den sechs Pflichtschluesseln;
            ``paragraphs``-Eintraege sind Objekte mit ``text`` und
            ``evidence_refs`` (Liste nicht leerer Referenztexte).

    Returns:
        Validierte ``CoverLetterDraft``.

    Raises:
        CoverLetterSchemaError: Fehlende oder unbekannte Schluessel,
            falsche Typen, leere Texte, Anzahl- oder Zeichenlimits
            verletzt, Absatz ohne Belegreferenz.
    """
    if not isinstance(payload, Mapping):
        raise CoverLetterSchemaError(
            "Anschreiben-Inhalt ist kein JSON-Objekt",
            details=type(payload).__name__,
        )
    missing = [key for key in _REQUIRED_KEYS if key not in payload]
    if missing:
        raise CoverLetterSchemaError(
            "Anschreiben-Inhalt fehlen Pflichtschluessel",
            details=", ".join(missing),
        )
    unknown = sorted(set(payload.keys()) - set(_REQUIRED_KEYS))
    if unknown:
        raise CoverLetterSchemaError(
            "Anschreiben-Inhalt mit unbekannten Schluesseln",
            details=", ".join(unknown),
        )

    recipient_raw = payload["recipient_lines"]
    if not isinstance(recipient_raw, list):
        raise CoverLetterSchemaError(
            "'recipient_lines' muss eine Liste sein",
            details=type(recipient_raw).__name__,
        )
    if not (RECIPIENT_MIN_LINES <= len(recipient_raw) <= RECIPIENT_MAX_LINES):
        raise CoverLetterSchemaError(
            "'recipient_lines' braucht 1 bis 4 Zeilen",
            details=str(len(recipient_raw)),
        )
    recipient_lines = tuple(
        _require_max_chars(
            _require_text(line, f"recipient_lines[{i}]"),
            RECIPIENT_LINE_MAX_CHARS,
            f"recipient_lines[{i}]",
        )
        for i, line in enumerate(recipient_raw)
    )

    date = _require_max_chars(
        _require_text(payload["date"], "date"), DATE_MAX_CHARS, "date"
    )
    subject = _require_max_chars(
        _require_text(payload["subject"], "subject"),
        SUBJECT_MAX_CHARS,
        "subject",
    )
    greeting = _require_max_chars(
        _require_text(payload["greeting"], "greeting"),
        GREETING_MAX_CHARS,
        "greeting",
    )
    closing = _require_max_chars(
        _require_text(payload["closing"], "closing"),
        CLOSING_MAX_CHARS,
        "closing",
    )

    paragraphs_raw = payload["paragraphs"]
    if not isinstance(paragraphs_raw, list):
        raise CoverLetterSchemaError(
            "'paragraphs' muss eine Liste sein",
            details=type(paragraphs_raw).__name__,
        )
    if not (PARAGRAPH_MIN <= len(paragraphs_raw) <= PARAGRAPH_MAX):
        raise CoverLetterSchemaError(
            "'paragraphs' braucht 1 bis 6 Absaetze",
            details=str(len(paragraphs_raw)),
        )
    paragraphs: list[CoverParagraph] = []
    total_chars = 0
    for index, item in enumerate(paragraphs_raw):
        if not isinstance(item, Mapping):
            raise CoverLetterSchemaError(
                f"Absatz {index} ist kein Objekt mit 'text' und 'evidence_refs'",
                details=type(item).__name__,
            )
        text = _require_max_chars(
            _require_text(item.get("text"), f"paragraphs[{index}].text"),
            PARAGRAPH_MAX_CHARS,
            f"paragraphs[{index}].text",
        )
        refs_raw = item.get("evidence_refs")
        if not isinstance(refs_raw, list) or not refs_raw:
            raise CoverLetterSchemaError(
                f"Absatz {index} verletzt die Belegpflicht: 'evidence_refs' "
                "fehlt oder ist leer"
            )
        refs: list[str] = []
        for ref in refs_raw:
            if not isinstance(ref, str) or not ref.strip():
                raise CoverLetterSchemaError(
                    f"Absatz {index} hat eine leere oder falsche Belegreferenz",
                    details=repr(ref),
                )
            refs.append(ref.strip())
        if len(set(refs)) != len(refs):
            raise CoverLetterSchemaError(
                f"Absatz {index} hat doppelte Belegreferenzen"
            )
        total_chars += len(text)
        paragraphs.append(CoverParagraph(text=text, evidence_refs=tuple(refs)))
    if total_chars > TOTAL_BODY_MAX_CHARS:
        raise CoverLetterSchemaError(
            f"Absatzgesamtheit ueberschreitet {TOTAL_BODY_MAX_CHARS} Zeichen",
            details=f"{total_chars} Zeichen",
        )

    return CoverLetterDraft(
        recipient_lines=recipient_lines,
        date=date,
        subject=subject,
        greeting=greeting,
        paragraphs=tuple(paragraphs),
        closing=closing,
    )
