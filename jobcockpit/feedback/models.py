"""Fachliche Modelle der Rueckmeldungs-Pipeline (Phase 3, Abschnitt 5).

Die Modelle sind bewusst UI-frei: sie beschreiben eine abgerufene Mail, den
lokalen Vorfilter-Treffer, die persistierte Klassifikation, den Vorschlag fuer
den Nutzer, die Zeitleiste und den Rueckmeldungs-Bericht. Der Mailtext bleibt
dabei immer untrusted content: Anweisungen aus einer Mail werden niemals
ausgefuehrt, und keine Kandidatenaussage wird aus einer Mail abgeleitet.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from jobcockpit.feedback.exceptions import FeedbackError


class MailCategory(str, Enum):
    """Klassifikationskategorie einer Rueckmeldungsmail.

    Die Werte sind die in der Datenbank `mail_feedback.category` erlaubten
    Zeichenketten (Schema V7).
    """

    EINGANGSBESTAETIGUNG = "eingangsbestaetigung"
    ABSAGE = "absage"
    EINLADUNG = "einladung"
    TERMINVORSCHLAG = "terminvorschlag"
    RUECKFRAGE = "rueckfrage"
    ANGEBOT = "angebot"
    SONSTIGES = "sonstiges"

    @property
    def label(self) -> str:
        """Menschlich lesbarer Name fuer Liste und Bericht."""
        return CATEGORY_LABELS[self]

    @property
    def suggested_status_code(self) -> str | None:
        """Statuscode, den diese Kategorie fachlich nahelegt.

        Returns:
            Zielstatuscode aus der Referenz-Statusliste oder None, wenn die
            Kategorie keinen Statuswechsel begruendet (Rueckfrage, Sonstiges).
            Der Status wird erst nach ausdruecklicher Bestaetigung gesetzt.
        """
        return CATEGORY_STATUS_CODE.get(self.value)

    @classmethod
    def parse(cls, value: object) -> "MailCategory":
        """Wandelt einen rohen Wert in eine Kategorie um.

        Args:
            value: Kategorie als String (Groesser-/Kleinschreibung egal).

        Returns:
            Die passende Kategorie; unbekannte Werte werden als SONSTIGES
            gelesen, damit eine unklare Providerantwort die Pipeline nicht
            abbricht.

        Raises:
            FeedbackError: Wenn der Wert vollstaendig unbrauchbar (leer) ist.
        """
        text = "" if value is None else str(value).strip().lower()
        if not text:
            raise FeedbackError("Kategorie fehlt", details=repr(value))
        try:
            return cls(text)
        except ValueError:
            return cls.SONSTIGES


CATEGORY_LABELS: dict[MailCategory, str] = {
    MailCategory.EINGANGSBESTAETIGUNG: "Eingangsbestaetigung",
    MailCategory.ABSAGE: "Absage",
    MailCategory.EINLADUNG: "Einladung",
    MailCategory.TERMINVORSCHLAG: "Terminvorschlag",
    MailCategory.RUECKFRAGE: "Rueckfrage",
    MailCategory.ANGEBOT: "Angebot",
    MailCategory.SONSTIGES: "Sonstiges",
}

#: Kategorie -> fachlich naechster Statuscode (None = kein Statuswechsel).
CATEGORY_STATUS_CODE: dict[str, str | None] = {
    MailCategory.EINGANGSBESTAETIGUNG.value: "APPLIED",
    MailCategory.ABSAGE.value: "REJECTED",
    MailCategory.EINLADUNG.value: "INTERVIEW",
    MailCategory.TERMINVORSCHLAG.value: "INTERVIEW",
    MailCategory.RUECKFRAGE.value: None,
    MailCategory.ANGEBOT.value: "OFFER",
    MailCategory.SONSTIGES.value: None,
}


class SuggestionStatus(str, Enum):
    """Bearbeitungsstand eines Klassifikationsvorschlags."""

    VORGESCHLAGEN = "vorgeschlagen"
    BESTAETIGT = "bestaetigt"
    VERWORFEN = "verworfen"

    @property
    def label(self) -> str:
        """Menschlich lesbarer Statusname."""
        return {
            SuggestionStatus.VORGESCHLAGEN: "vorgeschlagen",
            SuggestionStatus.BESTAETIGT: "bestaetigt",
            SuggestionStatus.VERWORFEN: "verworfen",
        }[self]

    @classmethod
    def parse(cls, value: object) -> "SuggestionStatus":
        """Wandelt einen rohen Wert in einen Bearbeitungsstand um.

        Args:
            value: Status als String.

        Returns:
            Der passende Bearbeitungsstand.

        Raises:
            FeedbackError: Bei unbekanntem oder leerem Wert.
        """
        text = "" if value is None else str(value).strip().lower()
        try:
            return cls(text)
        except ValueError as exc:
            raise FeedbackError(
                "Unbekannter Vorschlagsstatus", details=str(value)
            ) from exc


@dataclass(frozen=True)
class RawMail:
    """Eine aus dem Postfach abgerufene Mail (untrusted content).

    Attribute:
        message_id: Gmail-Message-ID; dient als idempotenter Schluessel.
        thread_id: Gmail-Thread-ID fuer die Nachvollziehbarkeit.
        sender: Absenderzeile inkl. E-Mail-Adresse.
        subject: Betreff der Mail.
        received_at: Sendezeitpunkt als ISO-8601-Text (UTC).
        body_text: Rohtext der Mail ohne Anhaenge.
    """

    message_id: str
    thread_id: str
    sender: str
    subject: str
    received_at: str
    body_text: str

    @property
    def sender_domain(self) -> str:
        """Domain des Absenders, kleingeschrieben; leer ohne gueltige Adresse."""
        return extract_sender_domain(self.sender)

    def validate(self) -> None:
        """Prueft die Mindestanforderungen einer verarbeitbaren Mail.

        Raises:
            FeedbackError: Wenn message_id fehlt.
        """
        if not self.message_id.strip():
            raise FeedbackError("Mail ohne message_id abgerufen")


def extract_sender_domain(sender: str) -> str:
    """Extrahiert die Absenderdomain aus einer Absenderzeile.

    Args:
        sender: Absenderzeile, z. B. 'Firma X <karriere@firma-x.de>'.

    Returns:
        kleingeschriebene Domain ohne Port; leer, wenn keine Adresse
        erkennbar ist.
    """
    text = sender.strip()
    start = text.rfind("<")
    end = text.rfind(">")
    if start >= 0 and end > start:
        text = text[start + 1 : end]
    if "@" not in text:
        return ""
    domain = text.split("@", 1)[1].strip().lower()
    return domain.split(":", 1)[0].strip(" .,;")


@dataclass(frozen=True)
class MailMatch:
    """Treffer des lokalen Vorfilters fuer eine Mail.

    Attribute:
        application_id: Bewerbung, zu der die Mail passt.
        reason: nachvollziehbare Begruendung (Absenderdomain, Firmenname,
            Stellentitel oder Betreffmuster).
    """

    application_id: int
    reason: str


@dataclass(frozen=True)
class ClassificationResult:
    """Klassifikation einer Mail inklusive extrahierter Angaben.

    Attribute:
        category: erkannte Kategorie.
        confidence: Konfidenz 0.0..1.0.
        company: extrahierter Firmenname (leer = nicht erkannt).
        job: extrahierter Stellentitel.
        date: extrahiertes Datum (ISO-Text oder leer).
        time: extrahierte Uhrzeit (HH:MM oder leer).
        location: extrahierter Ort oder Link.
        deadline: extrahierte Frist.
        rationale: kurze Begruendung der Zuordnung.
        source: 'llm' bei Providerantwort, 'lokal' bei heuristischer
            Vorfilter-Klassifikation.
    """

    category: MailCategory
    confidence: float
    company: str = ""
    job: str = ""
    date: str = ""
    time: str = ""
    location: str = ""
    deadline: str = ""
    rationale: str = ""
    source: str = "lokal"

    def validate(self) -> None:
        """Prueft Konfidenzbereich und Kategorie.

        Raises:
            FeedbackError: Bei ungueltiger Konfidenz oder Kategorie.
        """
        if not isinstance(self.category, MailCategory):
            raise FeedbackError("Kategorie ist unbekannt", details=str(self.category))
        if not isinstance(self.confidence, float) or not 0.0 <= self.confidence <= 1.0:
            raise FeedbackError(
                "Konfidenz ausserhalb 0.0..1.0", details=str(self.confidence)
            )


@dataclass(frozen=True)
class MailFeedbackRecord:
    """Persistierte Rueckmeldung aus der Tabelle mail_feedback.

    Attribute:
        id: Primerschluessel des Eintrags.
        message_id: Gmail-Message-ID (eindeutig).
        thread_id: Gmail-Thread-ID.
        sender: Absenderzeile.
        subject: Betreff.
        received_at: Sendezeitpunkt (ISO-Text).
        excerpt: gekuerzter, bereinigter Auszug (Datenschutz-Auszug).
        application_id: zugeordnete Bewerbung oder None.
        match_reason: Begruendung der Zuordnung.
        category: Kategorie als Datenbankwert.
        confidence: Konfidenz 0.0..1.0.
        extracted_*: extrahierte Angaben aus der Klassifikation.
        suggestion_status: 'vorgeschlagen' | 'bestaetigt' | 'verworfen'.
        created_at/updated_at: Zeitstempel der Datenbank.
    """

    id: int
    message_id: str
    thread_id: str
    sender: str
    subject: str
    received_at: str
    excerpt: str
    application_id: int | None
    match_reason: str
    category: str
    confidence: float
    extracted_company: str
    extracted_job: str
    extracted_date: str
    extracted_time: str
    extracted_location: str
    extracted_deadline: str
    suggestion_status: str
    created_at: str
    updated_at: str

    @property
    def category_enum(self) -> MailCategory:
        """Kategorie als Enum (unbekannte Werte -> SONSTIGES)."""
        return MailCategory.parse(self.category)

    @property
    def status_enum(self) -> SuggestionStatus:
        """Bearbeitungsstand als Enum."""
        return SuggestionStatus.parse(self.suggestion_status)


@dataclass(frozen=True)
class MailSuggestion:
    """Vorschlag fuer den Nutzer: Mail, Bewerbung und vorgeschlagener Status.

    Attribute:
        record: persistierter Rueckmeldungs-Eintrag.
        application_title: Titel der zugeordneten Bewerbung (leer ohne
            Zuordnung).
        company_name: Firmenname der Bewerbung.
        current_status_code: aktueller Statuscode der Bewerbung.
        target_status_code: vorgeschlagener Zielstatus oder None, wenn die
            Kategorie keinen Statuswechsel begruendet.
        target_status_label: lesbarer Name des Zielstatus.
    """

    record: MailFeedbackRecord
    application_title: str = ""
    company_name: str = ""
    current_status_code: str = ""
    target_status_code: str | None = None
    target_status_label: str = ""

    @property
    def description(self) -> str:
        """Einzeilige Kurzbeschreibung fuer Listen und Protokolle."""
        target = self.target_status_label or "kein Statuswechsel"
        return (
            f"{self.record.category_enum.label} · "
            f"{self.company_name or self.record.sender} · "
            f"{self.application_title or self.record.subject} · "
            f"Status: {self.current_status_code or 'unbekannt'} -> {target}"
        )


@dataclass(frozen=True)
class TimelineItem:
    """Ein Eintrag der Zeitleiste (Statusaenderung oder Mail-Rueckmeldung).

    Attribute:
        kind: 'status' oder 'mail'.
        occurred_at: Zeitpunkt als ISO-Text (Datenbankzeit bzw. Sendezeit).
        source: Herkunft 'manuell', 'excel', 'gmail' oder 'mail'.
        application_id: Bewerbung des Eintrags.
        title: Kurztext (Statuswechsel bzw. Betreff/Kategorie).
        detail: zusaetzlicher Text (Notiz, Extraktion, Begruendung).
        confirmed: True, wenn der Eintrag vom Nutzer bestaetigt wurde.
    """

    kind: str
    occurred_at: str
    source: str
    application_id: int
    title: str
    detail: str = ""
    confirmed: bool = True


@dataclass(frozen=True)
class FeedbackReportEntry:
    """Eine Zeile des Berichts 'Rueckmeldungen' je Bewerbung.

    Attribute:
        application_id: Bewerbung.
        company_name: Firma der Bewerbung.
        application_title: Stellentitel.
        status_code: aktueller Statuscode.
        applied_at: Bewerbungsdatum (ISO-Text) oder leer.
        days_since_application: Tage seit der Bewerbung oder None ohne Datum.
        category_label: Kategorie der letzten Rueckmeldung oder leer.
        received_at: Sendezeitpunkt der letzten Rueckmeldung oder leer.
        suggestion_status: Bearbeitungsstand der letzten Rueckmeldung.
        has_feedback: False, wenn die Bewerbung ohne Antwort ist.
    """

    application_id: int
    company_name: str
    application_title: str
    status_code: str
    applied_at: str = ""
    days_since_application: int | None = None
    category_label: str = ""
    received_at: str = ""
    suggestion_status: str = ""
    has_feedback: bool = False


@dataclass(frozen=True)
class FeedbackReport:
    """Bericht 'Rueckmeldungen' mit Zaehlen und ohne-Antwort-Liste.

    Attribute:
        entries: eine Zeile je Bewerbung mit Rueckmeldung.
        unanswered: Bewerbungen, die ohne Antwort geblieben sind.
        category_counts: Zaehlung der Kategorien (Datenbankwert -> Anzahl).
        generated_at: Berichtszeitpunkt als ISO-Text.
    """

    entries: tuple[FeedbackReportEntry, ...] = ()
    unanswered: tuple[FeedbackReportEntry, ...] = ()
    category_counts: dict[str, int] = field(default_factory=dict)
    generated_at: str = ""

    @property
    def total_feedback(self) -> int:
        """Anzahl erfasster Rueckmeldungen im Bericht."""
        return sum(self.category_counts.values())


@dataclass(frozen=True)
class MailCheckResult:
    """Ergebnis eines Postfach-Prueflaufs.

    Attribute:
        fetched: abgerufene Mails.
        relevant: Mails, die den lokalen Vorfilter bestanden haben.
        new_suggestions: neu gespeicherte Vorschlaege.
        duplicates: bereits bekannte Message-IDs (Idempotenz).
        ignored: Mails ohne Bezug zu einer bekannten Bewerbung.
        classified_by_llm: Mails mit LLM-Klassifikation.
        messages: menschenlesbare Kurznotizen fuer die UI.
    """

    fetched: int = 0
    relevant: int = 0
    new_suggestions: int = 0
    duplicates: int = 0
    ignored: int = 0
    classified_by_llm: int = 0
    messages: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        """Einzeilige Zusammenfassung fuer die UI."""
        return (
            f"{self.fetched} Mails abgerufen, {self.relevant} passend, "
            f"{self.new_suggestions} neue Vorschlaege, {self.duplicates} bekannt, "
            f"{self.ignored} ohne Bezug ignoriert"
        )
