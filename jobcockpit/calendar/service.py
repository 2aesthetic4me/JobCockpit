"""Fachlicher Kalender-Dienst (T14): Store, Views, Vorschlaege, Export.

Der ``CalendarService`` bündelt die Kalender-Funktionen, die Presenter
und UI benoetigen: Termine anlegen/ändern/loeschen, Monats-, Wochen-
und Agenda-Ansicht, Konflikterkennung, Uebernahme von
Terminvorschlaegen aus Mail-Rueckmeldungen, ICS-Export und die
optionale Google-Sync. Er enthaelt keine GUI-Logik.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

from jobcockpit.calendar import ics, views
from jobcockpit.calendar.conflicts import conflicts_for, find_conflicts
from jobcockpit.calendar.exceptions import EventValidationError
from jobcockpit.calendar.google import GoogleSyncService, SyncReport
from jobcockpit.calendar.models import (
    CalendarEvent,
    EventOrigin,
    EventStatus,
)
from jobcockpit.calendar.store import EventStore
from jobcockpit.calendar.suggestions import (
    EventSuggestion,
    derive_event_suggestions,
)
from jobcockpit.feedback.models import SuggestionStatus
from jobcockpit.feedback.store import MailFeedbackStore
from jobcockpit.storage.exceptions import DuplicateEntityError


def mail_provenance_note(feedback_id: int) -> str:
    """Lesbare Standardnotiz fuer einen aus einer Mail uebernommenen Termin.

    Der Herkunftsnachweis bleibt auch dann erhalten, wenn der Benutzer die
    Notiz im Uebernahmedialog sieht und bearbeiten kann (T46): Dienst und
    Oberflaeche verwenden dieselbe Funktion, damit keine zweite Textquelle
    entsteht. Zusaetzlich sichert die Spalte ``source_feedback_id`` die
    Herkunft strukturiert.

    Args:
        feedback_id: ID der Mail-Rueckmeldung, aus der der Termin stammt.

    Returns:
        Einzeilige Notiz inklusive Rueckmeldungs-ID.
    """
    return f"Uebernommen aus Mail-Rueckmeldung #{feedback_id}"


class CalendarService:
    """Kalender-Fachlogik ueber ``EventStore`` und ``MailFeedbackStore``."""

    def __init__(
        self,
        event_store: EventStore,
        feedback_store: MailFeedbackStore,
        sync_service: GoogleSyncService | None = None,
    ) -> None:
        """Initialisiert den Dienst.

        Args:
            event_store: Store der Tabelle events.
            feedback_store: Store der Mail-Rueckmeldungen (Quelle der
                Terminvorschlaege).
            sync_service: optionaler Google-Sync-Dienst; ohne ihn ist
                Google-Sync nicht veruegbar (Standard: aus).
        """
        self._events = event_store
        self._feedback = feedback_store
        self._sync = sync_service

    # ------------------------------------------------------------------
    # Termine
    # ------------------------------------------------------------------

    def create_event(
        self,
        *,
        title: str,
        start_local: datetime,
        end_local: datetime,
        location: str = "",
        link: str = "",
        note: str = "",
        application_id: int | None = None,
        reminder_minutes: int | None = None,
        status: EventStatus = EventStatus.BESTAETIGT,
    ) -> CalendarEvent:
        """Legt einen manuellen Termin an.

        Args:
            title: Terminname.
            start_local: Beginn als naive Berliner Wandzeit.
            end_local: Ende als naive Berliner Wandzeit.
            location: Ort.
            link: URL.
            note: Notiz.
            application_id: zugeordnete Bewerbung oder None.
            reminder_minutes: Erinnerung oder None.
            status: Standard bestaetigt, weil manuell angelegte Termine
                vom Benutzer bewusst erstellt werden.

        Returns:
            Der gespeicherte Termin.
        """
        return self._events.create(
            title=title,
            start_local=start_local,
            end_local=end_local,
            location=location,
            link=link,
            note=note,
            application_id=application_id,
            origin=EventOrigin.MANUELL,
            status=status,
            reminder_minutes=reminder_minutes,
        )

    def update_event(self, event: CalendarEvent) -> CalendarEvent:
        """Aendert einen bestehenden Termin.

        Args:
            event: Termin mit Zielwerten.

        Returns:
            Der gespeicherte Termin.
        """
        return self._events.update(event)

    def delete_event(self, event_id: int) -> None:
        """Loescht einen Termin.

        Args:
            event_id: Termin-ID.
        """
        self._events.delete(event_id)

    def confirm_event(self, event_id: int) -> CalendarEvent:
        """Bestaetigt einen vorgeschlagenen Termin ausdruecklich.

        Args:
            event_id: Termin-ID.

        Returns:
            Der bestaetigte Termin.
        """
        return self._events.set_status(event_id, EventStatus.BESTAETIGT)

    # ------------------------------------------------------------------
    # Views und Konflikte
    # ------------------------------------------------------------------

    def month(
        self, year: int, month: int, *, include_suggestions: bool = True
    ) -> list[views.DayView]:
        """Monatsansicht mit den Terminen des Monatsrasters.

        Args:
            year: Kalenderjahr.
            month: Kalendermonat (1-12).
            include_suggestions: auch Vorschlaege anzeigen.

        Returns:
            DayView-Liste des Rasters.
        """
        grid = views.month_grid(year, month)
        range_start = datetime.combine(grid[0], time(0, 0))
        range_end = datetime.combine(grid[-1], time(0, 0)) + timedelta(days=1)
        events = self._events.list_in_range(
            range_start, range_end, include_suggestions=include_suggestions
        )
        return views.month_view(year, month, events, include_suggestions=include_suggestions)

    def week(
        self, week_start: date, *, include_suggestions: bool = True
    ) -> list[views.DayView]:
        """Wochenansicht ab ``week_start`` (ueblicherweise Montag).

        Args:
            week_start: erster Anzeigetag.
            include_suggestions: auch Vorschlaege anzeigen.

        Returns:
            Sieben DayView-Eintraege.
        """
        range_start = datetime.combine(week_start, time(0, 0))
        range_end = range_start + timedelta(days=7)
        events = self._events.list_in_range(
            range_start, range_end, include_suggestions=include_suggestions
        )
        return views.week_view(week_start, events, include_suggestions=include_suggestions)

    def agenda(
        self,
        today: date,
        *,
        days: int = views.AGENDA_DEFAULT_DAYS,
        include_suggestions: bool = True,
    ) -> list[CalendarEvent]:
        """Agenda der naechsten ``days`` Tage.

        Args:
            today: Bezugsdatum.
            days: Anzahl Tage.
            include_suggestions: auch Vorschlaege anzeigen.

        Returns:
            Termine aufsteigend nach Beginn.
        """
        range_start = datetime.combine(today, time(0, 0))
        range_end = range_start + timedelta(days=days)
        return self._events.list_in_range(
            range_start, range_end, include_suggestions=include_suggestions
        )

    def conflicts(self) -> list[tuple[CalendarEvent, CalendarEvent]]:
        """Alle Terminpaare, die sich zeitlich ueberlappen.

        Returns:
            KonfliktPaare sortiert nach Beginn.
        """
        return find_conflicts(self._events.list_all())

    def conflicts_for(self, event_id: int) -> list[CalendarEvent]:
        """Konflikte eines einzelnen Termins.

        Args:
            event_id: Termin-ID.

        Returns:
            Die ueberlappenden anderen Termine.
        """
        event = self._events.get(event_id)
        return conflicts_for(event, self._events.list_all())

    # ------------------------------------------------------------------
    # Vorschlaege aus Mail-Rueckmeldungen
    # ------------------------------------------------------------------

    def suggestions(self) -> list[EventSuggestion]:
        """Terminvorschlaege aus noch offenen Mail-Rueckmeldungen.

        Bereits uebernommene Rueckmeldungen (Termin mit
        ``source_feedback_id`` oder verworfene Vorschlaege) erscheinen
        nicht erneut.

        Returns:
            Vorschlaege, neueste Rueckmeldung zuerst.
        """
        records = self._feedback.list_suggestions(SuggestionStatus.VORGESCHLAGEN)
        open_records = [
            record
            for record in records
            if self._events.get_by_source_feedback(record.id) is None
        ]
        return derive_event_suggestions(open_records)

    def adopt_suggestion(
        self,
        suggestion: EventSuggestion,
        *,
        start_local: datetime | None = None,
        end_local: datetime | None = None,
        title: str | None = None,
        location: str | None = None,
        note: str | None = None,
    ) -> CalendarEvent:
        """Uebernimmt einen Vorschlag als bestaetigten Termin.

        Der Benutzer bestaetigt damit ausdruecklich; unvollstaendige
        Vorschlaege koennen mit korrigierten Werten uebernommen werden.
        Ohne korrigierende Werte muss der Vorschlag vollstaendig lesbar
        sein - sonst wird nichts geraten und abgelehnt.

        Args:
            suggestion: der Vorschlag.
            start_local: optional korrigierter Beginn.
            end_local: optional korrigiertes Ende.
            title: optional korrigierter Titel; leer oder None uebernimmt
                den vorgeschlagenen Titel.
            location: optional korrigierter Ort; None uebernimmt den
                vorgeschlagenen Ort, ein leerer Text loescht den Ort.
            note: optional eigene Notiz; None erhaelt den
                Herkunftsnachweis aus ``mail_provenance_note``.

        Returns:
            Der angelegte bestaetigte Termin (idempotent pro
            Rueckmeldung: bereits uebernommene liefern den bestehenden).

        Raises:
            EventValidationError: Beginn/Ende fehlen oder sind ungueltig.
        """
        existing = self._events.get_by_source_feedback(suggestion.feedback_id)
        if existing is not None:
            return existing
        start = start_local or suggestion.start_local
        end = end_local or suggestion.end_local
        if start is None or end is None:
            raise EventValidationError(
                "Unvollstaendiger Terminvorschlag: Beginn und Ende muessen "
                "angegeben werden, bevor er uebernommen wird.",
                details=f"feedback_id={suggestion.feedback_id}",
            )
        # Bearbeitete Felder des Nutzers haben Vorrang; ein leerer Titel ist
        # kein Titel, deshalb gilt hier der Vorschlag als Rueckfall (T46).
        edited_title = title.strip() if title is not None else ""
        resolved_title = edited_title or suggestion.title
        resolved_location = (
            suggestion.location if location is None else location.strip()
        )
        resolved_note = (
            mail_provenance_note(suggestion.feedback_id)
            if note is None
            else note.strip()
        )
        try:
            event = self._events.create(
                title=resolved_title,
                start_local=start,
                end_local=end,
                location=resolved_location,
                note=resolved_note,
                application_id=suggestion.application_id,
                origin=EventOrigin.MAIL,
                status=EventStatus.BESTAETIGT,
                source_feedback_id=suggestion.feedback_id,
            )
        except DuplicateEntityError:
            # Wettlauf oder Vorbestand: der bestehende Termin gilt.
            existing = self._events.get_by_source_feedback(suggestion.feedback_id)
            if existing is None:
                raise
            return existing
        self._feedback.set_suggestion_status(
            suggestion.feedback_id, SuggestionStatus.BESTAETIGT
        )
        return event

    # ------------------------------------------------------------------
    # Export und Sync
    # ------------------------------------------------------------------

    def export_ics(
        self,
        path: Path,
        *,
        generated_at: datetime | None = None,
    ) -> Path:
        """Exportiert alle bestaetigten Termine als ICS-Datei.

        Args:
            path: Zieldatei.
            generated_at: feste UTC-Zeit fuer DTSTAMP (Tests).

        Returns:
            Pfad der geschriebenen Datei.
        """
        return ics.export_ics(
            self._events.list_all(include_suggestions=False),
            path,
            generated_at=generated_at,
        )

    def sync_google(self) -> SyncReport:
        """Synchronisiert bestaetigte Termine in den Google-Kalender.

        Returns:
            Bericht; ohne eingerichteten oder deaktivierten Dienst ein
            Bericht mit ``enabled=False`` (kein Netzwerkaufruf).
        """
        if self._sync is None:
            return SyncReport(enabled=False)
        return self._sync.sync()
