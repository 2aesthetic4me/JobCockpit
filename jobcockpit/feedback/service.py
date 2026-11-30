"""Orchestrierung der Rueckmeldungs-Pipeline (Phase 3, Abschnitt 5).

Der Service haelt die Reihenfolge fest, die Phase 3 vorgibt:

1. bekannte Bewerbungen als Suchanker sammeln,
2. Postfach nur lesend abrufen,
3. lokal vorfiltern (ohne Bezug keine weitere Verarbeitung),
4. bereinigten, gekuerzten Auszug durch das Datenschutz-Gate geben,
5. Vorschlag speichern - ohne jede Statusaenderung,
6. Statusaenderung erst nach ausdruecklicher Bestaetigung, mit Herkunft
   'gmail' in der Status-Historie.

Der Service ist UI-frei, versendet keine Mails und ist vollstaendig mit
Fake-Postfach und temporärer Datenbank testbar.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timezone

from jobcockpit.domain.models import Application
from jobcockpit.feedback.classification import (
    MailClassificationGateway,
    MailClassificationRequest,
    classify_locally,
)
from jobcockpit.feedback.exceptions import (
    MailAccessError,
    MailClassificationError,
    SuggestionError,
)
from jobcockpit.feedback.excerpt import build_excerpt
from jobcockpit.feedback.gmail import (
    MAX_FETCH_RESULTS,
    MailGatewayProtocol,
    build_since_query,
)
from jobcockpit.feedback.models import (
    CATEGORY_STATUS_CODE,
    ClassificationResult,
    FeedbackReport,
    FeedbackReportEntry,
    MailCheckResult,
    MailFeedbackRecord,
    MailSuggestion,
    RawMail,
    SuggestionStatus,
    TimelineItem,
)
from jobcockpit.feedback.prefilter import (
    KnownApplication,
    prefilter_mail,
)
from jobcockpit.feedback.store import (
    STATE_LAST_CHECK,
    STATE_LAST_SEARCH_AFTER,
    MailFeedbackStore,
)
from jobcockpit.storage.exceptions import EntityNotFoundError, RepositoryError
from jobcockpit.storage.sqlite_repository import (
    ApplicationStore,
    CompanyStore,
    StatusStore,
)
from jobcockpit.storage.status_history import StatusHistoryStore


def utc_now() -> datetime:
    """Liefert den aktuellen Zeitpunkt in UTC (Standard-Zeitquelle).

    Returns:
        Zeitstempel mit Zeitzone UTC.
    """
    return datetime.now(timezone.utc)


class MailFeedbackService:
    """Verbindet Postfach-Gateway, Vorfilter, Klassifikation und Vorschlaege.

    Der Service ist der einzige Ort, der aus einer Mail eine Statusaenderung
    ableiten darf - und das nur nach ausdruecklicher Bestaetigung.
    """

    def __init__(
        self,
        applications: ApplicationStore,
        companies: CompanyStore,
        statuses: StatusStore,
        history: StatusHistoryStore,
        feedback: MailFeedbackStore,
        gateway: MailGatewayProtocol | None = None,
        classification_gateway: MailClassificationGateway | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """Initialisiert den Service mit Stores und optionalen Grenzen.

        Args:
            applications: Bewerbungs-Store.
            companies: Firmen-Store fuer Suchanker und Domains.
            statuses: Status-Store fuer Zielstatus und Anzeigenamen.
            history: Status-Historie (schreibt Herkunft 'gmail').
            feedback: Store fuer `mail_feedback` und `mail_state`.
            gateway: Postfach-Zugang; None bedeutet 'nicht eingerichtet'.
            classification_gateway: optionaler LLM-Klassifikator hinter dem
                Datenschutz-Gate; ohne ihn klassifiziert die lokale Heuristik.
            clock: Zeitquelle fuer Pruefstand und Historie.
        """
        self._applications = applications
        self._companies = companies
        self._statuses = statuses
        self._history = history
        self._feedback = feedback
        self._gateway = gateway
        self._classification_gateway = classification_gateway
        self._clock = clock

    def set_gateway(self, gateway: MailGatewayProtocol | None) -> None:
        """Setzt den Postfach-Zugang der kuenftigen Pruefungen (T39).

        Die Oberflaeche wechselt damit zwischen OAuth- und IMAP-Schiene,
        ohne den Service neu aufzubauen.

        Args:
            gateway: aktiver Postfach-Zugang; None bedeutet 'nicht eingerichtet'.
        """
        self._gateway = gateway

    # ------------------------------------------------------------------
    # Suchanker
    # ------------------------------------------------------------------

    def known_applications(self) -> list[KnownApplication]:
        """Liefert den lokalen Bestand an Bewerbungen als Vorfilter-Anker.

        Returns:
            Eine `KnownApplication` je Bewerbung mit Firma, Titel und Status.
        """
        companies_by_id = {
            company.id: company for company in self._companies.list() if company.id
        }
        status_by_id = {
            status.id: status for status in self._statuses.list() if status.id
        }
        known: list[KnownApplication] = []
        for application in self._applications.list():
            if application.id is None or application.company_id is None:
                continue
            company = companies_by_id.get(application.company_id)
            if company is None or not company.name:
                continue
            status = (
                status_by_id.get(application.status_id)
                if application.status_id is not None
                else None
            )
            known.append(
                KnownApplication(
                    application_id=int(application.id),
                    title=application.title,
                    company_name=company.name,
                    status_code=status.code if status is not None else "",
                    applied_at=(
                        application.applied_at.isoformat()
                        if application.applied_at is not None
                        else ""
                    ),
                )
            )
        return known

    # ------------------------------------------------------------------
    # Postfachpruefung
    # ------------------------------------------------------------------

    def check_mailbox(self, max_results: int = MAX_FETCH_RESULTS) -> MailCheckResult:
        """Liest das Postfach, klassifiziert und legt Vorschlaege ab.

        Es wird kein Status geaendert. Nur der bereinigte Auszug wird
        persistiert; Rohtexte und Anhaenge bleiben unveraendrt aussen vor.

        Args:
            max_results: Hoechstzahl abzurufender Mails.

        Returns:
            Zaehlen und Kurznotizen fuer die UI.

        Raises:
            MailAccessError: Kein Zugang eingerichtet oder Zugriff abgelehnt.
            ValueError: `max_results` ist kleiner als 1.
        """
        if max_results < 1:
            raise ValueError("max_results muss mindestens 1 sein")
        if self._gateway is None:
            raise MailAccessError(
                "Kein Postfach-Zugang eingerichtet",
                details="Gmail-Anbindung aktivieren, bevor das Postfach geprueft wird",
            )

        known = self.known_applications()
        known_by_id = {item.application_id: item for item in known}
        since = self._feedback.get_state(STATE_LAST_SEARCH_AFTER)
        query = build_since_query(since)
        mails = self._gateway.fetch_messages(query, max_results)

        result = _MailCounters()
        result.fetched = len(mails)
        newest_seen = since or ""
        for mail in mails:
            match = prefilter_mail(mail, known)
            if match is None:
                result.ignored += 1
                continue
            application = known_by_id.get(match.application_id)
            excerpt = build_excerpt(
                mail.body_text,
                redact_values=_redact_values(application),
            )
            classification, note = self._classify(mail, excerpt, application)
            if classification.source == "llm":
                result.classified_by_llm += 1
            if note:
                result.messages.append(note)
            _, is_new = self._feedback.save_feedback(
                mail=mail,
                excerpt=excerpt,
                classification=classification,
                application_id=match.application_id,
                match_reason=match.reason,
            )
            result.relevant += 1
            if is_new:
                result.new_suggestions += 1
            else:
                result.duplicates += 1
            if mail.received_at and mail.received_at > newest_seen:
                newest_seen = mail.received_at

        self._feedback.set_state(STATE_LAST_CHECK, self._clock().isoformat())
        if newest_seen:
            self._feedback.set_state(STATE_LAST_SEARCH_AFTER, newest_seen)
        return result.to_result()

    def _classify(
        self,
        mail: RawMail,
        excerpt: str,
        application: KnownApplication | None,
    ) -> tuple[ClassificationResult, str]:
        """Klassifiziert eine Mail; LLM nur wenn Gate und Provider vorhanden.

        Args:
            mail: abgerufene Mail (untrusted content).
            excerpt: bereinigter Auszug; der Rohtext geht nicht an den Provider.
            application: gefundene Bewerbung oder None.

        Returns:
            Tuple `(ClassificationResult, Kurznotiz)`; die Notiz erklaert einen
            Rueckfall auf die lokale Heuristik.
        """
        gateway = self._classification_gateway
        if gateway is None or not gateway.is_available:
            return classify_locally(mail, excerpt, application), ""
        request = MailClassificationRequest(
            subject=mail.subject,
            excerpt=excerpt,
            sender_domain=mail.sender_domain,
            company=application.company_name if application else "",
            job=application.title if application else "",
            status_code=application.status_code if application else "",
        )
        try:
            return gateway.classify(request), ""
        except MailClassificationError as exc:
            # Der Lauf ist bereits im llm_runs-Audit des Gateways gespeichert.
            local = classify_locally(mail, excerpt, application)
            note = (
                f"LLM-Klassifikation fuer {mail.message_id} nicht moeglich "
                f"({exc.message}); lokale Heuristik verwendet"
            )
            return local, note

    # ------------------------------------------------------------------
    # Vorschlagsliste
    # ------------------------------------------------------------------

    def suggestions(self) -> list[MailSuggestion]:
        """Liefert alle offenen Vorschlaege mit Kontext der Bewerbung.

        Returns:
            Vorschlaege, neueste zuerst.
        """
        return [self._to_suggestion(record) for record in self._feedback.list_suggestions()]

    def confirm_suggestion(self, feedback_id: int) -> MailSuggestion:
        """Bestaetigt einen Vorschlag und aendert erst jetzt den Status.

        Args:
            feedback_id: ID des Rueckmeldungs-Eintrags.

        Returns:
            Der aktualisierte Vorschlag.

        Raises:
            SuggestionError: Eintrag fehlt, ist nicht mehr offen oder die
                Bewerbung/der Status ist nicht verfuegbar.
            RepositoryError: Schreiben in applications oder status_history
                schlug fehl.
        """
        record = self._require_open(feedback_id)
        status_code = CATEGORY_STATUS_CODE.get(record.category)
        if status_code is not None:
            self._apply_status(record, status_code)
        updated = self._feedback.set_suggestion_status(
            feedback_id, SuggestionStatus.BESTAETIGT
        )
        return self._to_suggestion(updated)

    def discard_suggestion(self, feedback_id: int) -> MailSuggestion:
        """Verwirft einen Vorschlag ohne jede Statusaenderung.

        Args:
            feedback_id: ID des Rueckmeldungs-Eintrags.

        Returns:
            Der aktualisierte Vorschlag.

        Raises:
            SuggestionError: Eintrag fehlt oder ist nicht mehr offen.
        """
        self._require_open(feedback_id)
        updated = self._feedback.set_suggestion_status(
            feedback_id, SuggestionStatus.VERWORFEN
        )
        return self._to_suggestion(updated)

    def _require_open(self, feedback_id: int) -> MailFeedbackRecord:
        """Holt einen Eintrag und verlangt den Zustand 'vorgeschlagen'.

        Args:
            feedback_id: ID des Eintrags.

        Returns:
            Der Eintrag im Zustand 'vorgeschlagen'.

        Raises:
            SuggestionError: Eintrag fehlt oder wurde bereits bearbeitet.
        """
        record = self._feedback.get(feedback_id)
        if record is None:
            raise SuggestionError("Rueckmeldung nicht gefunden", str(feedback_id))
        if record.suggestion_status != SuggestionStatus.VORGESCHLAGEN.value:
            raise SuggestionError(
                "Vorschlag ist nicht mehr offen",
                f"Status ist bereits '{record.suggestion_status}'",
            )
        if record.application_id is None:
            raise SuggestionError(
                "Vorschlag ist keiner Bewerbung zugeordnet",
                "Bitte Zuordnung pruefen oder Vorschlag verwerfen",
            )
        return record

    def _apply_status(self, record: MailFeedbackRecord, status_code: str) -> None:
        """Setzt den Bewerbungsstatus und schreibt die Gmail-Historie.

        Args:
            record: bestaetigte Rueckmeldung mit `application_id`.
            status_code: Zielstatuscode, z. B. 'REJECTED'.

        Raises:
            SuggestionError: Bewerbung oder Status nicht vorhanden.
            RepositoryError: Datenbank-Schreiben schlug fehl.
        """
        application_id = int(record.application_id or 0)
        try:
            application = self._applications.get(application_id)
        except EntityNotFoundError as exc:
            raise SuggestionError(
                "Zugeordnete Bewerbung nicht gefunden", str(application_id)
            ) from exc
        try:
            target = self._statuses.get_by_code(status_code)
        except EntityNotFoundError as exc:
            raise SuggestionError(
                "Zielstatus nicht gefunden", f"Code {status_code!r}"
            ) from exc
        if target.id is None:
            raise SuggestionError(
                "Zielstatus hat keine ID", f"Code {status_code!r}"
            )
        old_status_id = application.status_id
        if old_status_id == target.id:
            return
        application.status_id = target.id
        if status_code == "APPLIED" and application.applied_at is None:
            application.applied_at = self._clock()
        self._applications.update(application)
        self._history.record(
            application_id=application_id,
            old_status_id=old_status_id,
            new_status_id=int(target.id),
            note=f"Gmail-Rueckmeldung: {record.category}",
            changed_at=self._clock().isoformat(),
            source="gmail",
        )

    def _to_suggestion(self, record: MailFeedbackRecord) -> MailSuggestion:
        """Ergaenzt einen Eintrag um Bewerbungs- und Statuskontext.

        Args:
            record: persistierter Rueckmeldungs-Eintrag.

        Returns:
            Anzeige-faehiger Vorschlag; fehlende Bewerbung fuehrt zu leeren
            Feldern, nicht zu einem Fehler.
        """
        title = ""
        company_name = ""
        current_code = ""
        if record.application_id is not None:
            application: Application | None
            try:
                application = self._applications.get(int(record.application_id))
            except (EntityNotFoundError, RepositoryError):
                application = None
            if application is not None:
                title = application.title
                current_code = self._status_code(application.status_id)
                company_name = self._company_name(application.company_id)
        target_code = CATEGORY_STATUS_CODE.get(record.category)
        return MailSuggestion(
            record=record,
            application_title=title,
            company_name=company_name,
            current_status_code=current_code,
            target_status_code=target_code,
            target_status_label=self._status_label(target_code),
        )

    # ------------------------------------------------------------------
    # Bericht 'Rueckmeldungen'
    # ------------------------------------------------------------------

    def report(self) -> FeedbackReport:
        """Erstellt den Bericht ueber Rueckmeldungen und Antworten.

        Returns:
            Bericht mit einer Zeile je Bewerbung, den Bewerbungen ohne
            Antwort und der Zaehlung je Kategorie.
        """
        today = self._clock().date()
        latest_by_application: dict[int, MailFeedbackRecord] = {}
        for record in self._feedback.list_all():
            if record.application_id is None:
                continue
            latest_by_application.setdefault(int(record.application_id), record)
        entries: list[FeedbackReportEntry] = []
        unanswered: list[FeedbackReportEntry] = []
        for item in self.known_applications():
            latest = latest_by_application.get(item.application_id)
            days = _days_between(_parse_date(item.applied_at), today)
            base = FeedbackReportEntry(
                application_id=item.application_id,
                company_name=item.company_name,
                application_title=item.title,
                status_code=item.status_code,
                applied_at=item.applied_at,
                days_since_application=days,
            )
            if latest is None:
                unanswered.append(base)
                continue
            entries.append(
                replace(
                    base,
                    category_label=latest.category_enum.label,
                    received_at=latest.received_at,
                    suggestion_status=latest.suggestion_status,
                    has_feedback=True,
                )
            )
        return FeedbackReport(
            entries=tuple(entries),
            unanswered=tuple(unanswered),
            category_counts=self._feedback.category_counts(),
            generated_at=self._clock().isoformat(),
        )

    # ------------------------------------------------------------------
    # Verlauf / Zeitleiste
    # ------------------------------------------------------------------

    def timeline(
        self,
        limit: int = 50,
        source: str | None = None,
    ) -> list[TimelineItem]:
        """Baut die Zeitleiste aus Statusaenderungen und Mail-Rueckmeldungen.

        Args:
            limit: Hoechstzahl der Eintraege.
            source: optionaler Filter 'manuell', 'excel' oder 'gmail';
                None liefert alle Quellen.

        Returns:
            Eintraege, neueste zuerst.

        Raises:
            ValueError: `limit` ist kleiner als 1.
            RepositoryError: `source` ist keine erlaubte Quelle.
        """
        if limit < 1:
            raise ValueError("limit muss mindestens 1 sein")
        items: list[TimelineItem] = []
        for entry in self._history.list_recent(limit=limit, source=source):
            items.append(
                TimelineItem(
                    kind="status",
                    occurred_at=entry.changed_at or "",
                    source=entry.source,
                    application_id=entry.application_id,
                    title=self._status_transition_title(entry.new_status_id),
                    detail=entry.note or "",
                    confirmed=True,
                )
            )
        if source is None or source == "gmail":
            for record in self._feedback.list_all(limit=limit):
                if record.application_id is None:
                    continue
                items.append(
                    TimelineItem(
                        kind="mail",
                        occurred_at=record.received_at,
                        source="gmail",
                        application_id=int(record.application_id),
                        title=record.category_enum.label,
                        detail=record.subject,
                        confirmed=record.suggestion_status
                        == SuggestionStatus.BESTAETIGT.value,
                    )
                )
        items.sort(key=lambda item: item.occurred_at, reverse=True)
        return items[:limit]

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    def _status_code(self, status_id: int | None) -> str:
        """Liest den Statuscode zu einer Status-ID.

        Args:
            status_id: Status-ID oder None.

        Returns:
            Statuscode oder leerer String.
        """
        if status_id is None:
            return ""
        try:
            return self._statuses.get(status_id).code
        except (EntityNotFoundError, RepositoryError):
            return ""

    def _status_label(self, status_code: str | None) -> str:
        """Liest den Anzeigenamen zu einem Statuscode.

        Args:
            status_code: Statuscode oder None.

        Returns:
            Anzeigename oder leerer String.
        """
        if not status_code:
            return ""
        try:
            return self._statuses.get_by_code(status_code).label
        except (EntityNotFoundError, RepositoryError):
            return ""

    def _status_transition_title(self, new_status_id: int) -> str:
        """Formuliert den Titel eines Statuswechsels.

        Args:
            new_status_id: Zielstatus des Wechsels.

        Returns:
            Lesbarer Titel, z. B. 'Status: Absage'.
        """
        label = ""
        try:
            label = self._statuses.get(new_status_id).label
        except (EntityNotFoundError, RepositoryError):
            label = ""
        return f"Status: {label}" if label else f"Status-ID {new_status_id}"

    def _company_name(self, company_id: int | None) -> str:
        """Liest den Firmennamen zu einer Firmen-ID.

        Args:
            company_id: Firmen-ID oder None.

        Returns:
            Firmenname oder leerer String.
        """
        if company_id is None:
            return ""
        try:
            return self._companies.get(company_id).name
        except (EntityNotFoundError, RepositoryError):
            return ""


class _MailCounters:
    """Sammelzaehler waehrend eines Postfachlaufs.

    Attribute (oeffentlich):
        fetched: abgerufene Mails.
        relevant: Mails mit Vorfiltertreffer.
        new_suggestions: neu gespeicherte Vorschlaege.
        duplicates: bereits bekannte Message-IDs.
        ignored: Mails ohne Bezug zu einer bekannten Bewerbung.
        classified_by_llm: Mails mit LLM-Klassifikation.
        messages: Kurznotizen fuer die UI.
    """

    def __init__(self) -> None:
        """Setzt alle Zaehler auf 0."""
        self.fetched = 0
        self.relevant = 0
        self.new_suggestions = 0
        self.duplicates = 0
        self.ignored = 0
        self.classified_by_llm = 0
        self.messages: list[str] = []

    def to_result(self) -> MailCheckResult:
        """Erzeugt das unveraenderliche Ergebnis des Laufs.

        Returns:
            `MailCheckResult` mit den aktuellen Zaehlen.
        """
        return MailCheckResult(
            fetched=self.fetched,
            relevant=self.relevant,
            new_suggestions=self.new_suggestions,
            duplicates=self.duplicates,
            ignored=self.ignored,
            classified_by_llm=self.classified_by_llm,
            messages=tuple(self.messages),
        )


def _redact_values(application: KnownApplication | None) -> tuple[str, ...]:
    """Baut die Schwaerzwerte fuer den Auszug einer Mail.

    Args:
        application: gefundene Bewerbung oder None.

    Returns:
        Tuple mit Firmenname und Stellentitel der Bewerbung.
    """
    if application is None:
        return ()
    values = [application.company_name]
    if application.title:
        values.append(application.title)
    return tuple(values)


def _parse_date(value: str) -> date | None:
    """Liest ein ISO-Datum aus einem Datenbanktext.

    Args:
        value: ISO-Text ('2026-10-01' oder mit Zeitanteil) oder leer.

    Returns:
        Datum oder None, wenn der Text unlesbar ist.
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return date.fromisoformat(text[:10]) if len(text) >= 10 else None


def _days_between(start: date | None, end: date) -> int | None:
    """Berechnet Tage zwischen zwei Daten.

    Args:
        start: Startdatum oder None.
        end: Enddatum.

    Returns:
        Tagesdifferenz oder None ohne Startdatum.
    """
    if start is None:
        return None
    return (end - start).days
