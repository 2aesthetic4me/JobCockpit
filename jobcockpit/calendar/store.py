"""SQLite-Zugriff auf die Tabelle `events` (Phase 3, Task T14).

Das Store ist die einzige Stelle, die Terminzeilen schreibt. Beginn und
Ende werden als naive Berliner Lokalzeit im ISO-Format
'YYYY-MM-DDTHH:MM' gespeichert; diese Darstellung ist lexikografisch
sortierbar, sodass Bereichsabfragen ohne Zeitumrechnung funktionieren.
Die Idempotenz der Terminuebernahme aus Mail-Rueckmeldungen sichert der
UNIQUE-Index auf `source_feedback_id`.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from jobcockpit.calendar import berlin_time
from jobcockpit.calendar.exceptions import EventNotFoundError, EventValidationError
from jobcockpit.calendar.models import (
    CalendarEvent,
    EventOrigin,
    EventStatus,
)
from jobcockpit.storage.sqlite_repository import SqliteStoreBase

#: Spaltenreihenfolge aller Lesespalten von `events`.
_EVENT_COLUMNS: tuple[str, ...] = (
    "id",
    "title",
    "start_local",
    "end_local",
    "timezone",
    "location",
    "link",
    "note",
    "application_id",
    "origin",
    "status",
    "reminder_minutes",
    "source_feedback_id",
    "created_at",
    "updated_at",
)


class EventStore(SqliteStoreBase):
    """Persistiert Kalender-Termine in der Tabelle `events`."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert das Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V8-Datenbank.
        """
        super().__init__(connection)

    # ------------------------------------------------------------------
    # Schreiben
    # ------------------------------------------------------------------

    def create(
        self,
        *,
        title: str,
        start_local: datetime,
        end_local: datetime,
        location: str = "",
        link: str = "",
        note: str = "",
        application_id: int | None = None,
        origin: EventOrigin = EventOrigin.MANUELL,
        status: EventStatus = EventStatus.VORGESCHLAGEN,
        reminder_minutes: int | None = None,
        source_feedback_id: int | None = None,
    ) -> CalendarEvent:
        """Legt einen Termin an.

        Args:
            title: Terminname (nicht leer).
            start_local: Beginn als naive Berliner Wandzeit.
            end_local: Ende als naive Berliner Wandzeit.
            location: Ort des Termins.
            link: URL zum Termin.
            note: Notiz.
            application_id: zugeordnete Bewerbung oder None.
            origin: Herkunft manuell oder mail.
            status: vorgeschlagen oder bestaetigt.
            reminder_minutes: Erinnerung Minuten vor Beginn oder None.
            source_feedback_id: Mail-Rueckmeldung als Herkunftsnachweis.

        Returns:
            Der gespeicherte Termin inkl. ID und Zeitstempel.

        Raises:
            EventNotFoundError: Die Zeile wurde nach dem INSERT nicht
                gefunden (interner Konsistenzfehler).
            RepositoryError/DuplicateEntityError: SQLite-Schreibfehler,
            z. B. UNIQUE-Verletzung auf source_feedback_id.
        """
        probe = CalendarEvent(
            id=0,
            title=title,
            start_local=start_local,
            end_local=end_local,
            location=location,
            link=link,
            note=note,
            application_id=application_id,
            origin=origin,
            status=status,
            reminder_minutes=reminder_minutes,
            source_feedback_id=source_feedback_id,
        )
        probe.validate()
        sql = """
            INSERT INTO events (
                title, start_local, end_local, timezone, location, link, note,
                application_id, origin, status, reminder_minutes,
                source_feedback_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = (
            title.strip(),
            berlin_time.format_local(start_local),
            berlin_time.format_local(end_local),
            berlin_time.BERLIN_TZID,
            location,
            link,
            note,
            application_id,
            origin.value,
            status.value,
            reminder_minutes,
            source_feedback_id,
        )
        try:
            self._conn.execute(sql, params)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "Event", title, "Creating event"
            ) from exc
        row = self._fetch_one(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events "
            "WHERE rowid = last_insert_rowid()",
            (),
        )
        if row is None:
            raise EventNotFoundError(-1)
        return self._row_to_event(row)

    def update(self, event: CalendarEvent) -> CalendarEvent:
        """Schreibt einen Termin vollstaendig zurueck (Update by ID).

        Args:
            event: Der Termin mit Zielwerten; `id` muss existieren.

        Returns:
            Der gespeicherte Termin inkl. aktualisiertem `updated_at`.

        Raises:
            EventNotFoundError: Es existiert kein Termin mit dieser ID.
            EventValidationError: Die Terminwerte sind ungueltig.
            RepositoryError: SQLite-Schreibfehler.
        """
        event.validate()
        if event.id <= 0:
            raise EventValidationError(
                "Ein Termin ohne ID kann nicht aktualisiert werden"
            )
        sql = """
            UPDATE events
            SET title = ?, start_local = ?, end_local = ?, timezone = ?,
                location = ?, link = ?, note = ?, application_id = ?,
                origin = ?, status = ?, reminder_minutes = ?,
                source_feedback_id = ?
            WHERE id = ?
        """
        params = (
            event.title.strip(),
            berlin_time.format_local(event.start_local),
            berlin_time.format_local(event.end_local),
            berlin_time.BERLIN_TZID,
            event.location,
            event.link,
            event.note,
            event.application_id,
            event.origin.value,
            event.status.value,
            event.reminder_minutes,
            event.source_feedback_id,
            event.id,
        )
        try:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "Event", str(event.id), "Updating event"
            ) from exc
        if cursor.rowcount == 0:
            raise EventNotFoundError(event.id)
        return self.get(event.id)

    def delete(self, event_id: int) -> None:
        """Loescht einen Termin.

        Args:
            event_id: Primerschluessel des Termins.

        Raises:
            EventNotFoundError: Es existiert kein Termin mit dieser ID.
            RepositoryError: SQLite-Schreibfehler.
        """
        try:
            cursor = self._conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "Event", str(event_id), "Deleting event"
            ) from exc
        if cursor.rowcount == 0:
            raise EventNotFoundError(event_id)

    def set_status(self, event_id: int, status: EventStatus) -> CalendarEvent:
        """Setzt nur den Status eines Termins (bestaetigen/zurueckstufen).

        Args:
            event_id: Primerschluessel des Termins.
            status: Zielstatus.

        Returns:
            Der aktualisierte Termin.

        Raises:
            EventNotFoundError: Es existiert kein Termin mit dieser ID.
            RepositoryError: SQLite-Schreibfehler.
        """
        try:
            cursor = self._conn.execute(
                "UPDATE events SET status = ? WHERE id = ?",
                (status.value, event_id),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "Event", str(event_id), "Updating event status"
            ) from exc
        if cursor.rowcount == 0:
            raise EventNotFoundError(event_id)
        return self.get(event_id)

    # ------------------------------------------------------------------
    # Lesen
    # ------------------------------------------------------------------

    def get(self, event_id: int) -> CalendarEvent:
        """Liefert den Termin mit dieser ID.

        Args:
            event_id: Primerschluessel des Termins.

        Returns:
            Der Termin.

        Raises:
            EventNotFoundError: Wenn kein Termin mit dieser ID existiert.
        """
        row = self._fetch_one(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events WHERE id = ?",
            (event_id,),
        )
        if row is None:
            raise EventNotFoundError(event_id)
        return self._row_to_event(row)

    def get_by_source_feedback(self, feedback_id: int) -> CalendarEvent | None:
        """Liefert den Termin, der aus dieser Mail-Rueckmeldung entstand.

        Args:
            feedback_id: ID des Rueckmeldungs-Eintrags.

        Returns:
            Der Termin oder None, falls noch keiner uebernommen wurde.
        """
        row = self._fetch_one(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events "
            "WHERE source_feedback_id = ?",
            (feedback_id,),
        )
        if row is None:
            return None
        return self._row_to_event(row)

    def list_in_range(
        self,
        range_start: datetime,
        range_end: datetime,
        *,
        include_suggestions: bool = True,
    ) -> list[CalendarEvent]:
        """Liefert alle Termine, die den Bereich [start, end) ueberlappen.

        Args:
            range_start: Bereichsbeginn als naive Berliner Wandzeit.
            range_end: Bereichsende als naive Berliner Wandzeit.
            include_suggestions: Auch vorgeschlagene Termine liefern.

        Returns:
            Termine sortiert aufsteigend nach Beginn.
        """
        where = "start_local < ? AND end_local > ?"
        params: list[Any] = [
            berlin_time.format_local(range_end),
            berlin_time.format_local(range_start),
        ]
        if not include_suggestions:
            where += " AND status = ?"
            params.append(EventStatus.BESTAETIGT.value)
        rows = self._fetch_all(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events "
            f"WHERE {where} ORDER BY start_local, id",
            tuple(params),
        )
        return [self._row_to_event(row) for row in rows]

    def list_all(
        self, *, include_suggestions: bool = True
    ) -> list[CalendarEvent]:
        """Liefert alle Termine sortiert nach Beginn.

        Args:
            include_suggestions: Auch vorgeschlagene Termine liefern.

        Returns:
            Alle Termine.
        """
        where = "" if include_suggestions else "WHERE status = ?"
        params: tuple[Any, ...] = (
            () if include_suggestions else (EventStatus.BESTAETIGT.value,)
        )
        rows = self._fetch_all(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events {where} "
            "ORDER BY start_local, id",
            params,
        )
        return [self._row_to_event(row) for row in rows]

    def list_open_suggestions(self) -> list[CalendarEvent]:
        """Liefert bereits uebernommene, aber noch unbestaetigte Mail-Termine.

        Returns:
            Termine mit Herkunft 'mail' und Status 'vorgeschlagen',
            sortiert nach Beginn.
        """
        rows = self._fetch_all(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM events "
            "WHERE origin = ? AND status = ? ORDER BY start_local, id",
            (EventOrigin.MAIL.value, EventStatus.VORGESCHLAGEN.value),
        )
        return [self._row_to_event(row) for row in rows]

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_event(row: tuple[Any, ...]) -> CalendarEvent:
        """Mappt eine events-Zeile auf ein ``CalendarEvent``.

        Args:
            row: Zeile in Reihenfolge von ``_EVENT_COLUMNS``.

        Returns:
            Das Termin-Objekt.
        """
        (
            event_id,
            title,
            start_local,
            end_local,
            timezone_name,
            location,
            link,
            note,
            application_id,
            origin,
            status,
            reminder_minutes,
            source_feedback_id,
            created_at,
            updated_at,
        ) = row
        return CalendarEvent(
            id=int(event_id),
            title=str(title),
            start_local=berlin_time.parse_local(str(start_local)),
            end_local=berlin_time.parse_local(str(end_local)),
            timezone_name=str(timezone_name),
            location=str(location or ""),
            link=str(link or ""),
            note=str(note or ""),
            application_id=(
                int(application_id) if application_id is not None else None
            ),
            origin=EventOrigin(str(origin)),
            status=EventStatus(str(status)),
            reminder_minutes=(
                int(reminder_minutes) if reminder_minutes is not None else None
            ),
            source_feedback_id=(
                int(source_feedback_id) if source_feedback_id is not None else None
            ),
            created_at=str(created_at or ""),
            updated_at=str(updated_at or ""),
        )
