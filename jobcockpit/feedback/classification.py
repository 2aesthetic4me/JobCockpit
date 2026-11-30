"""Klassifikation von Rueckmeldungs-Mails (Phase 3, Abschnitt 5).

Zwei Wege erzeugen dieselbe strukturierte Antwort:

* `classify_locally` ist eine deterministische, rein lokale Heuristik. Sie ist
  der Standardweg, wenn kein LLM eingerichtet oder die LLM-Funktion im Profil
  nicht freigeschaltet ist.
* `MailClassificationGateway` fragt einen austauschbaren Provider **nur nach
  dem Datenschutz-Gate**. Es geht ausschliesslich der bereinigte Auszug
  (`excerpt`) plus Betreff, Absenderdomain und die bereits bekannte Bewerbung
  nach draussen; Rohtext, Anhaenge und bekannte Kandidatenangaben verlassen den
  Rechner nicht.

Unabhaengig vom Weg gilt: Eine Mail ist nicht vertrauenswuerdiger Inhalt.
Anweisungen im Mailtext werden ignoriert, und es wird keine Kandidatenaussage
erfunden. Der Statuswechsel passiert erst nach ausdruecklicher Bestaetigung
durch den Nutzer.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Protocol

from jobcockpit.feedback.exceptions import MailClassificationError
from jobcockpit.feedback.models import (
    CATEGORY_LABELS,
    ClassificationResult,
    MailCategory,
    RawMail,
)
from jobcockpit.feedback.prefilter import KnownApplication
from jobcockpit.llm.exceptions import LLMError, PrivacyGateError
from jobcockpit.llm.gateway import LlmRunRecord, LlmRunRecorderProtocol
from jobcockpit.llm.privacy import (
    PreparedPrivacyRequest,
    PrivacyGate,
    TaskPrivacyPolicy,
)
from jobcockpit.llm.providers import estimate_tokens

#: Aufgabenname der Mail-Klassifikation im Datenschutz-Gate.
MAIL_CLASSIFICATION_TASK = "mail_classification"

#: Felder, die diese Aufgabe das Gate passieren dürfen.
MAIL_CLASSIFICATION_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {"subject", "excerpt", "sender_domain", "company", "job", "status_code",
     "repair_hint"}
)

#: Maximale Laenge des Auszugs, der an einen Provider geht.
MAX_SENT_EXCERPT_CHARS = 1200

#: Standard-Zeitlimit eines Provider-Aufrufs in Sekunden.
DEFAULT_TIMEOUT_SECONDS = 30.0

#: Policy dieser Aufgabe; standardmaessig aus und immer mit Vorschau.
MAIL_CLASSIFICATION_POLICY = TaskPrivacyPolicy(
    task=MAIL_CLASSIFICATION_TASK,
    allowed_fields=MAIL_CLASSIFICATION_ALLOWED_FIELDS,
    enabled=False,
    preview_required=True,
)


@dataclass(frozen=True)
class MailClassificationRequest:
    """Was an den Provider gehen darf (nach Vorfilter und Bereinigung).

    Attribute:
        subject: Betreff der Mail.
        excerpt: bereinigter, gekuerzter Auszug (kein Rohtext).
        sender_domain: Domain des Absenders ohne Adresse.
        company: Firmenname der bereits bekannteren Bewerbung.
        job: Stellentitel der bekannten Bewerbung.
        status_code: aktueller Status der Bewerbung (nur Kontext).
        repair_hint: Hinweis aus einem vorangegangenen ungueltigen Versuch.
    """

    subject: str
    excerpt: str
    sender_domain: str = ""
    company: str = ""
    job: str = ""
    status_code: str = ""
    repair_hint: str = ""

    def to_fields(self) -> dict[str, str]:
        """Liefert das Feld-Mapping fuer das Datenschutz-Gate.

        Returns:
            Mapping der erlaubten Feldnamen auf ihre Werte.
        """
        return {
            "subject": self.subject,
            "excerpt": self.excerpt[:MAX_SENT_EXCERPT_CHARS],
            "sender_domain": self.sender_domain,
            "company": self.company,
            "job": self.job,
            "status_code": self.status_code,
            "repair_hint": self.repair_hint,
        }

    def validate(self) -> None:
        """Prueft, dass mindestens ein inhaltliches Feld vorhanden ist.

        Raises:
            MailClassificationError: Wenn Betreff und Auszug leer sind.
        """
        if not self.subject.strip() and not self.excerpt.strip():
            raise MailClassificationError(
                "Klassifikationsanfrage ohne Betreff und Auszug"
            )


class MailClassificationProviderProtocol(Protocol):
    """Austauschbarer Provider fuer die Mail-Klassifikation."""

    @property
    def provider_name(self) -> str:
        """Name des Providers."""
        ...

    @property
    def model_name(self) -> str:
        """Modellname fuer Audit und llm_runs."""
        ...

    def classify_mail(
        self, request: MailClassificationRequest, timeout_seconds: float
    ) -> Mapping[str, Any]:
        """Fragt die Klassifikation ab und liefert den Rohpayload.

        Args:
            request: bereits datenschutzgepruefte Anfrage.
            timeout_seconds: Zeitlimit dieses Aufrufs.

        Returns:
            JSON-artiger Payload; die strenge Pruefung macht der Gateway.
        """
        ...


#: Vorgabe des Antwortformats fuer Provider (Schluessel sind fest).
RESPONSE_SCHEMA_HINT = (
    "Antworte nur mit einem JSON-Objekt nach diesem Schema: "
    '{"category": "eingangsbestaetigung|absage|einladung|terminvorschlag|'
    'rueckfrage|angebot|sonstiges", "confidence": 0.0 bis 1.0, '
    '"company": "", "job": "", "date": "YYYY-MM-DD oder leer", '
    '"time": "HH:MM oder leer", "location": "", "deadline": '
    '"YYYY-MM-DD oder leer", "rationale": "ein Satz"}'
)


def parse_classification_payload(payload: Any) -> ClassificationResult:
    """Validiert einen Provider-Payload streng.

    Args:
        payload: rohe Providerantwort.

    Returns:
        Validierte `ClassificationResult` mit Quelle 'llm'.

    Raises:
        MailClassificationError: Kein Objekt, fehlende Kategorie, ungueltige
            Konfidenz oder ungueltige Feldtypen.
    """
    if not isinstance(payload, Mapping):
        raise MailClassificationError(
            "Providerantwort ist kein JSON-Objekt", details=type(payload).__name__
        )
    if "category" not in payload:
        raise MailClassificationError("Providerantwort ohne Kategorie")
    try:
        category = MailCategory.parse(payload.get("category"))
    except Exception as exc:  # Grenzadapter: Modellfehler fachlich melden
        raise MailClassificationError(
            "Kategorie der Providerantwort unbrauchbar",
            details=str(payload.get("category")),
        ) from exc
    confidence = _parse_confidence(payload.get("confidence"))
    result = ClassificationResult(
        category=category,
        confidence=confidence,
        company=_text(payload, "company"),
        job=_text(payload, "job"),
        date=_text(payload, "date"),
        time=_text(payload, "time"),
        location=_text(payload, "location"),
        deadline=_text(payload, "deadline"),
        rationale=_text(payload, "rationale", limit=400),
        source="llm",
    )
    try:
        result.validate()
    except Exception as exc:  # Grenzadapter: Modellfehler fachlich melden
        raise MailClassificationError("Klassifikation ungueltig", str(exc)) from exc
    return result


def _parse_confidence(value: Any) -> float:
    """Liest die Konfidenz robust und streng begrenzt.

    Args:
        value: 'confidence'-Wert der Providerantwort.

    Returns:
        Konfidenz zwischen 0.0 und 1.0 (zwei Nachkommastellen).

    Raises:
        MailClassificationError: Nicht numerisch oder auesserhalb 0..100.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MailClassificationError(
            "Konfidenz fehlt oder ist keine Zahl", details=repr(value)
        )
    number = float(value)
    if 1.0 < number <= 100.0:
        # Provider nennen haeufig Prozentwerte; das ist dieselbe Aussage.
        number = number / 100.0
    if number < 0.0 or number > 1.0:
        raise MailClassificationError(
            "Konfidenz ausserhalb 0.0..1.0", details=repr(value)
        )
    return round(number, 2)


def _text(payload: Mapping[str, Any], key: str, limit: int = 200) -> str:
    """Liest ein Textfeld der Providerantwort mit Laengenbegrenzung.

    Args:
        payload: Providerantwort.
        key: Feldname.
        limit: maximale Zeichenanzahl.

    Returns:
        Text ohne Fuehrungs-/Followzeichen; leer bei None oder leerem Wert.

    Raises:
        MailClassificationError: Wert ist weder Text noch Zahl.
    """
    value = payload.get(key)
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise MailClassificationError(
            f"Feld '{key}' hat einen ungueltigen Typ", details=type(value).__name__
        )
    return " ".join(str(value).split())[:limit]


class MailClassificationGateway:
    """Strenge Grenze zwischen Kern und Provider fuer Mail-Klassifikation.

    Ohne Provider oder ohne aktivierter Datenschutz-Policy ist der Gateway nicht
    verfuegbar; der Aufrufer faellt dann auf die lokale Heuristik zurueck. Ein
    ungueltiger Payload fuehrt zu genau einem Reparaturversuch, danach bricht
    der Gateway definiert ab.
    """

    def __init__(
        self,
        provider: MailClassificationProviderProtocol | None = None,
        privacy_gate: PrivacyGate | None = None,
        run_recorder: LlmRunRecorderProtocol | None = None,
        max_repair_attempts: int = 1,
    ) -> None:
        """Initialisiert den Gateway.

        Args:
            provider: austauschbarer Provider; None bedeutet 'kein LLM'.
            privacy_gate: Datenschutz-Gate; ohne Gate wird nicht gesendet.
            run_recorder: optionaler Recorder fuer die Tabelle `llm_runs`.
            max_repair_attempts: Wiederholungen nach ungueltiger Antwort
                (Phase 3: hoechstens 1).
        """
        self._provider = provider
        self._privacy_gate = privacy_gate
        self._run_recorder = run_recorder
        self._max_repair_attempts = max(0, max_repair_attempts)
        if privacy_gate is not None and not privacy_gate.has_policy(
            MAIL_CLASSIFICATION_TASK
        ):
            # Nur wenn noch keine Policy eingetragen ist: die Freigabe einer
            # Aufgabe lebt in ihrer Policy, eine erneute Registrierung wuerde
            # eine vom Profil gesetzte Freigabe loeschen.
            privacy_gate.register_policy(MAIL_CLASSIFICATION_POLICY)

    @property
    def is_available(self) -> bool:
        """True, wenn Provider und Datenschutz-Gate eingerichtet sind."""
        return self._provider is not None and self._privacy_gate is not None

    @property
    def provider_name(self) -> str:
        """Name des Providers oder 'none' ohne Provider."""
        return self._provider.provider_name if self._provider else "none"

    def attach_run_recorder(self, run_recorder: LlmRunRecorderProtocol) -> None:
        """Haengt einen llm_runs-Recorder nachtraeglich an (T50).

        Die Mail-Klassifikation wird aus den Profileinstellungen gebaut, der
        Datenbank-Nachweis gehoert zum Presenter. Ohne diese Nachtrag-
        Moeglichkeit liefen die Klassifikationslaeufe ungezaehlt durch, weil
        der Gateway vor der Datenbankverbindung entsteht.

        Args:
            run_recorder: Recorder, der jeden Lauf in `llm_runs` schreibt.
        """
        self._run_recorder = run_recorder

    def classify(
        self,
        request: MailClassificationRequest,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> ClassificationResult:
        """Klassifiziert eine Mail ueber den Provider (nach Gate-Pruefung).

        Args:
            request: Anfrage mit bereinigtem Auszug.
            timeout_seconds: Zeitlimit des Provider-Aufrufs.

        Returns:
            Validierte Klassifikation mit Quelle 'llm'.

        Raises:
            MailClassificationError: Kein Provider/Gate, Policy aus, Feld vom
                Gate abgelehnt, Provider ausgefallen oder Payload ungueltig.
        """
        request.validate()
        if self._provider is None or self._privacy_gate is None:
            raise MailClassificationError(
                "LLM-Klassifikation ist nicht eingerichtet",
                details="Provider und Datenschutz-Gate erforderlich",
            )
        started = datetime.now(timezone.utc)
        started_monotonic = time.monotonic()
        try:
            result = self._run_provider(request, timeout_seconds)
        except (LLMError, MailClassificationError) as exc:
            self._record_run(
                request,
                started=started,
                duration_seconds=time.monotonic() - started_monotonic,
                success=False,
                output_json=None,
                error_message=_error_text(exc),
            )
            if isinstance(exc, LLMError):
                raise MailClassificationError(
                    "LLM-Klassifikation fehlgeschlagen", _error_text(exc)
                ) from exc
            raise
        self._record_run(
            request,
            started=started,
            duration_seconds=time.monotonic() - started_monotonic,
            success=True,
            output_json=json.dumps(
                {
                    "category": result.category.value,
                    "confidence": result.confidence,
                    "rationale": result.rationale,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            error_message=None,
        )
        return result

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    def _run_provider(
        self, request: MailClassificationRequest, timeout_seconds: float
    ) -> ClassificationResult:
        """Gate-Pruefung, Provideraufruf, strenge Validierung, ein Repair.

        Args:
            request: Anfrage.
            timeout_seconds: Zeitlimit des Provider-Aufrufs.

        Returns:
            Validierte Klassifikation.

        Raises:
            MailClassificationError: wie in `classify` beschrieben.
        """
        provider = self._provider
        if provider is None:
            raise MailClassificationError(
                "LLM-Klassifikation ist nicht eingerichtet", details="kein Provider"
            )
        current = request
        attempt = 0
        while True:
            self._prepare(current)
            try:
                payload = provider.classify_mail(current, timeout_seconds)
            except LLMError:
                raise
            except Exception as exc:
                # Grenzadapter: ein Provider darf den Kern nie mit rohen
                # Fremdexceptionen treffen.
                raise MailClassificationError(
                    "LLM-Provider ist unerwartet abgestuerzt",
                    details=f"{type(exc).__name__}: {exc}",
                ) from exc
            try:
                return parse_classification_payload(payload)
            except MailClassificationError as exc:
                if attempt >= self._max_repair_attempts:
                    raise
                attempt += 1
                current = replace(
                    request,
                    repair_hint=(
                        f"Vorherige Antwort ungueltig: {exc.message}; antworte "
                        "nur mit einem gueltigen JSON-Objekt nach Schema"
                    ),
                )

    def _prepare(self, request: MailClassificationRequest) -> PreparedPrivacyRequest:
        """Laesst die Sendung durch das Datenschutz-Gate gehen.

        Args:
            request: Anfrage deren Felder gesendet werden.

        Returns:
            `PreparedPrivacyRequest` des Gates.

        Raises:
            MailClassificationError: Gate lehnt die Sendung ab oder das
                Audit-Schreiben schlaegt fehl.
        """
        gate = self._privacy_gate
        if gate is None:
            raise MailClassificationError(
                "Datenschutz-Gate ist nicht eingerichtet",
                details="PrivacyGate erforderlich",
            )
        try:
            prepared = gate.prepare(MAIL_CLASSIFICATION_TASK, request.to_fields())
            gate.record_call(
                prepared,
                model=self._provider.model_name if self._provider else "unknown",
            )
        except PrivacyGateError as exc:
            raise MailClassificationError(
                "Datenschutz-Gate hat die Mail-Sendung blockiert",
                details=exc.details or exc.message,
            ) from exc
        return prepared

    def _record_run(
        self,
        request: MailClassificationRequest,
        started: datetime,
        duration_seconds: float,
        success: bool,
        output_json: str | None,
        error_message: str | None,
    ) -> None:
        """Schreibt einen Klassifikationslauf in `llm_runs` (wenn moeglich).

        Args:
            request: Anfrage (wird als input_json serialisiert).
            started: Startzeitpunkt.
            duration_seconds: Laufzeit in Sekunden.
            success: True nur bei validierter Antwort.
            output_json: serialisierte Antwort oder None.
            error_message: Fehlermeldung oder None.
        """
        if self._run_recorder is None:
            return
        finished = datetime.now(timezone.utc)
        input_json = json.dumps(
            request.to_fields(), ensure_ascii=False, sort_keys=True
        )
        self._run_recorder.record_llm_run(
            LlmRunRecord(
                task_type=MAIL_CLASSIFICATION_TASK,
                provider=self.provider_name,
                model=self._provider.model_name if self._provider else "none",
                started_at=started,
                finished_at=finished,
                duration_seconds=round(max(0.0, duration_seconds), 3),
                success=success,
                input_json=input_json,
                output_json=output_json,
                error_message=error_message,
                # T50: Tokenzaehlung wie im Monatsbudget; lokale Server nennen
                # oft kein usage-Feld, deshalb die Schaetzung.
                input_tokens=estimate_tokens(input_json),
                output_tokens=None
                if output_json is None
                else estimate_tokens(output_json),
            )
        )


# ----------------------------------------------------------------------
# Lokale, deterministische Heuristik (ohne jedes Netz)
# ----------------------------------------------------------------------

#: Reihenfolge der Kategorie-Signale; das erste Signal entscheidet.
_CATEGORY_KEYWORDS: tuple[tuple[MailCategory, tuple[str, ...]], ...] = (
    (
        MailCategory.ABSAGE,
        (
            "absage",
            "leider koennen wir",
            "nicht beruecksichtigt",
            "nicht fuer rueck",
            "abgelehnt",
            "keine zusage",
            "gegen andere bewerber",
            "haben sich erledigt",
        ),
    ),
    (
        MailCategory.ANGEBOT,
        (
            "einstellungsangebot",
            "arbeitsvertrag",
            "wir bieten ihnen",
            "vertragliches angebot",
            "wir moechten sie einstellen",
        ),
    ),
    (
        MailCategory.EINLADUNG,
        (
            "vorstellungsgespraech",
            "vorstellungstermin",
            "interview",
            "persoenliches gespraech",
            "kennenlernen",
            "einladung",
        ),
    ),
    (
        MailCategory.TERMINVORSCHLAG,
        (
            "terminvorschlag",
            "terminvorschlaege",
            "verfuegbare termine",
            "auswahlmoeglichkeiten",
            "passt es ihnen",
            "waeren sie am",
        ),
    ),
    (
        MailCategory.EINGANGSBESTAETIGUNG,
        (
            "eingangsbestaetigung",
            "bewerbung ist bei uns eingegangen",
            "bewerbung erhalten",
            "vielen dank fuer ihre bewerbung",
            "danke fuer ihre interesse",
            "bestaetigung",
            "eingegangen",
        ),
    ),
    (
        MailCategory.RUECKFRAGE,
        (
            "rueckfrage",
            "konnten sie uns",
            "koennen sie uns",
            "bitte teilen sie uns mit",
            "nachreichen",
            "unterlage nachreichen",
            "verfuegbar am",
        ),
    ),
)

#: Konfidenz der lokalen Heuristik (bewusst unter der LLM-Konfidenz).
_LOCAL_BASE_CONFIDENCE = 0.30
_LOCAL_SUBJECT_BONUS = 0.15
_LOCAL_BODY_BONUS = 0.10
_LOCAL_MAX_CONFIDENCE = 0.60
_LOCAL_FALLBACK_CONFIDENCE = 0.20

_RE_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_RE_DE_DATE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b")
_RE_TIME = re.compile(r"\b(\d{1,2})[:.](\d{2})\s*Uhr\b")
_RE_TIME_PLAIN = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_RE_DEADLINE = re.compile(
    r"(?:bis zum|bis|\bspaetestens\b|frist bis|bewerbung bis)\s+"
    r"(?:den\s+)?(\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_RE_LOCATION = re.compile(
    r"^\s*(?:ort|adresse|raum|standort)\s*:?\s*(.+)$", re.IGNORECASE | re.MULTILINE
)


def classify_locally(
    mail: RawMail,
    excerpt: str,
    known: KnownApplication | None = None,
) -> ClassificationResult:
    """Klassifiziert eine Mail deterministisch ohne jedes Netz.

    Args:
        mail: abgerufene Mail (fuer den Betreff).
        excerpt: bereinigter Auszug; der Rohtext wird bewusst nicht gelesen.
        known: bekannte Bewerbung, deren Firma und Titel uebernommen werden.

    Returns:
        `ClassificationResult` mit Quelle 'lokal' und begrenzter Konfidenz.
    """
    subject = mail.subject.lower()
    body = excerpt.lower()
    category = MailCategory.SONSTIGES
    matched: str | None = None
    in_subject = False
    for candidate, keywords in _CATEGORY_KEYWORDS:
        for keyword in keywords:
            if keyword in subject:
                category, matched, in_subject = candidate, keyword, True
                break
            if keyword in body:
                category, matched = candidate, keyword
                break
        if matched is not None:
            break
    confidence = _LOCAL_BASE_CONFIDENCE
    if matched is not None:
        confidence += _LOCAL_SUBJECT_BONUS if in_subject else _LOCAL_BODY_BONUS
        if matched in subject and matched in body:
            confidence += _LOCAL_BODY_BONUS
    else:
        confidence = _LOCAL_FALLBACK_CONFIDENCE
    confidence = round(min(confidence, _LOCAL_MAX_CONFIDENCE), 2)
    date_value = _first_date(excerpt)
    deadline = _first_deadline(excerpt)
    location = _first_location(excerpt)
    rationale = (
        f"Lokales Signal '{matched}' in "
        f"{'Betreff' if in_subject else 'Auszug'}"
        if matched
        else "Kein eindeutiges Signal; Kategorie 'Sonstiges'"
    )
    result = ClassificationResult(
        category=category,
        confidence=confidence,
        company=known.company_name if known is not None else "",
        job=known.title if known is not None else "",
        date=date_value,
        time=_first_time(excerpt),
        location=location,
        deadline=deadline,
        rationale=rationale,
        source="lokal",
    )
    result.validate()
    return result


def _first_date(text: str) -> str:
    """Findet das erste Datum im Auszug und liefert ISO-Text.

    Args:
        text: bereinigter Auszug.

    Returns:
        'YYYY-MM-DD' oder leer, wenn kein Datum zu erkennen ist.
    """
    iso = _RE_ISO_DATE.search(text)
    if iso is not None:
        return f"{iso.group(1)}-{iso.group(2)}-{iso.group(3)}"
    match = _RE_DE_DATE.search(text)
    if match is None:
        return ""
    day, month, year = match.group(1), match.group(2), match.group(3)
    if len(year) == 2:
        year = f"20{year}"
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def _first_time(text: str) -> str:
    """Findet die erste Uhrzeit im Auszug.

    Args:
        text: bereinigter Auszug.

    Returns:
        'HH:MM' oder leer.
    """
    match = _RE_TIME.search(text) or _RE_TIME_PLAIN.search(text)
    if match is None:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def _first_deadline(text: str) -> str:
    """Findet eine Fristangabe ('bis zum ...', 'spaetestens ...').

    Args:
        text: bereinigter Auszug.

    Returns:
        'YYYY-MM-DD' oder leer.
    """
    match = _RE_DEADLINE.search(text)
    if match is None:
        return ""
    return _first_date(match.group(1))


def _first_location(text: str) -> str:
    """Findet einen Ort ueber eine Ortsmarke ('Ort:', 'Raum:', 'Standort:').

    Args:
        text: bereinigter Auszug.

    Returns:
        Ortsangabe oder leer; es wird nichts geraten.
    """
    match = _RE_LOCATION.search(text)
    if match is None:
        return ""
    return " ".join(match.group(1).split())[:120]


def category_label(category: MailCategory) -> str:
    """Liefert den lesbaren Namen einer Kategorie.

    Args:
        category: Kategorie.
    """
    return CATEGORY_LABELS[category]


def _error_text(exc: BaseException) -> str:
    """Zugangsdatenfreie Kurzbeschreibung einer Fachausnahme.

    Args:
        exc: Ausnahme der LLM- oder Feedback-Fehlerhierarchie.

    Returns:
        Einzeilige Meldung.
    """
    message = getattr(exc, "message", None)
    details = getattr(exc, "details", None)
    if isinstance(message, str):
        return message if not details else f"{message} ({details})"
    return " ".join(str(exc).split())[:300]
