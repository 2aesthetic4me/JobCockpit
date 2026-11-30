"""SQLite-Zugriff auf `mail_feedback` und `mail_state` (Phase 3, Abschnitt 5).

Das Store-Modul ist die einzige Stelle, die Rueckmeldungszeilen schreibt. Es
erzeugt pro Message-ID genau einen Eintrag (Idempotenz mehrerer Prueflaeufe),
haelt den Bearbeitungsstand des Vorschlags getrennt von der Klassifikation und
verwaltet den Postfach-Pruefstand in `mail_state`. Eine Zuordnung zu einer
Bewerbung ist optional; faellt eine Bewerbung weg, bleibt die Rueckmeldung als
`application_id = NULL` erhalten (ON DELETE SET NULL im Schema V7).
"""
from __future__ import annotations

import sqlite3
from typing import Any

from jobcockpit.feedback.exceptions import SuggestionError
from jobcockpit.feedback.models import (
    ClassificationResult,
    MailFeedbackRecord,
    RawMail,
    SuggestionStatus,
)
from jobcockpit.storage.exceptions import EntityNotFoundError
from jobcockpit.storage.sqlite_repository import SqliteStoreBase

#: Spaltenreihenfolge aller Lesespalten von `mail_feedback`.
_FEEDBACK_COLUMNS: tuple[str, ...] = (
    "id",
    "message_id",
    "thread_id",
    "sender",
    "subject",
    "received_at",
    "excerpt",
    "application_id",
    "match_reason",
    "category",
    "confidence",
    "extracted_company",
    "extracted_job",
    "extracted_date",
    "extracted_time",
    "extracted_location",
    "extracted_deadline",
    "suggestion_status",
    "created_at",
    "updated_at",
)

#: Pruefstand-Schluessel des letzten Postfach-Laufs in `mail_state`.
STATE_LAST_CHECK = "last_check"
#: Schluessel der letzten abgesuchten Zeitmarke in `mail_state`.
STATE_LAST_SEARCH_AFTER = "last_search_after"


class MailFeedbackStore(SqliteStoreBase):
    """Persistiert Mail-Rueckmeldungen und den Postfach-Pruefstand."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert das Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V7-Datenbank.
        """
        super().__init__(connection)

    # ------------------------------------------------------------------
    # Schreiben
    # ------------------------------------------------------------------

    def save_feedback(
        self,
        mail: RawMail,
        excerpt: str,
        classification: ClassificationResult,
        application_id: int | None = None,
        match_reason: str = "",
    ) -> tuple[int, bool]:
        """Speichert eine klassifizierte Rueckmeldung idempotent.

        Args:
            mail: abgerufene Mail (liefert Message-ID, Thread, Absender,
                Betreff und Sendezeit).
            excerpt: bereinigter, gekuerzter Auszug; nur dieses Fragment wird
                persistiert, nie der Rohtext.
            classification: Kategorie, Konfidenz, Extraktion und Begruendung.
            application_id: zugeordnete Bewerbung oder None.
            match_reason: Begruendung der Zuordnung (leer ohne Zuordnung).

        Returns:
            Tuple `(feedback_id, is_new)`; `is_new` ist False, wenn die
            Message-ID bereits bekannt war (Duplikat in diesem Lauf).

        Raises:
            SuggestionError: Mail ohne Message-ID oder SQLite-Schreibfehler.
        """
        try:
            mail.validate()
        except Exception as exc:  # Grenzadapter: Modellfehler klar melden
            raise SuggestionError("Mail ohne gueltige Message-ID", str(exc)) from exc
        classification.validate()
        message_id = mail.message_id.strip()
        existing = self.get_by_message_id(message_id)
        if existing is not None:
            return existing.id, False
        sql = """
            INSERT INTO mail_feedback (
                message_id, thread_id, sender, subject, received_at, excerpt,
                application_id, match_reason, category, confidence,
                extracted_company, extracted_job, extracted_date, extracted_time,
                extracted_location, extracted_deadline, suggestion_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = (
            message_id,
            mail.thread_id,
            mail.sender,
            mail.subject,
            mail.received_at,
            excerpt,
            application_id,
            match_reason,
            classification.category.value,
            classification.confidence,
            classification.company,
            classification.job,
            classification.date,
            classification.time,
            classification.location,
            classification.deadline,
            SuggestionStatus.VORGESCHLAGEN.value,
        )
        try:
            self._conn.execute(sql, params)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "MailFeedback", message_id, "Saving mail feedback"
            ) from exc
        record = self.get_by_message_id(message_id)
        if record is None:
            raise SuggestionError("Rueckmeldung wurde nicht gespeichert", message_id)
        return record.id, True

    def set_suggestion_status(
        self, feedback_id: int, status: SuggestionStatus
    ) -> MailFeedbackRecord:
        """Setzt den Bearbeitungsstand eines Vorschlags.

        Args:
            feedback_id: ID des Rueckmeldungs-Eintrags.
            status: Zielstatus ('vorgeschlagen', 'bestaetigt', 'verworfen').

        Returns:
            Der aktualisierte Eintrag.

        Raises:
            EntityNotFoundError: Eintrag existiert nicht.
            SuggestionError: SQLite-Fehler beim Schreiben.
        """
        try:
            self._conn.execute(
                "UPDATE mail_feedback SET suggestion_status = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status.value, feedback_id),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "MailFeedback", str(feedback_id), "Updating suggestion status"
            ) from exc
        record = self.get(feedback_id)
        if record is None:
            raise EntityNotFoundError("MailFeedback", str(feedback_id))
        return record

    # ------------------------------------------------------------------
    # Lesen
    # ------------------------------------------------------------------

    def get(self, feedback_id: int) -> MailFeedbackRecord | None:
        """Liefert einen Rueckmeldungs-Eintrag oder None.

        Args:
            feedback_id: ID des Eintrags.
        """
        row = self._fetch_one(self._select_sql() + " WHERE id = ?", (feedback_id,))
        return None if row is None else self._row_to_record(row)

    def get_by_message_id(self, message_id: str) -> MailFeedbackRecord | None:
        """Liefert den Eintrag zu einer Gmail-Message-ID oder None.

        Args:
            message_id: Gmail-Message-ID.
        """
        row = self._fetch_one(
            self._select_sql() + " WHERE message_id = ?", (message_id.strip(),)
        )
        return None if row is None else self._row_to_record(row)

    def list_suggestions(
        self, status: SuggestionStatus = SuggestionStatus.VORGESCHLAGEN
    ) -> list[MailFeedbackRecord]:
        """Listet Vorschlaege eines Bearbeitungsstands, neueste zuerst.

        Args:
            status: gewuenschter Bearbeitungsstand.
        """
        rows = self._fetch_all(
            self._select_sql()
            + " WHERE suggestion_status = ? ORDER BY received_at DESC, id DESC",
            (status.value,),
        )
        return [self._row_to_record(row) for row in rows]

    def list_for_application(self, application_id: int) -> list[MailFeedbackRecord]:
        """Listet alle Rueckmeldungen einer Bewerbung, neueste zuerst.

        Args:
            application_id: ID der Bewerbung.
        """
        rows = self._fetch_all(
            self._select_sql()
            + " WHERE application_id = ? ORDER BY received_at DESC, id DESC",
            (application_id,),
        )
        return [self._row_to_record(row) for row in rows]

    def list_all(self, limit: int | None = None) -> list[MailFeedbackRecord]:
        """Listet Rueckmeldungen unabhaengig vom Zuordnungsstatus.

        Args:
            limit: optionale Hoechstzahl (None = alle).
        """
        sql = self._select_sql() + " ORDER BY received_at DESC, id DESC"
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (max(0, int(limit)),)
        rows = self._fetch_all(sql, params)
        return [self._row_to_record(row) for row in rows]

    def category_counts(self) -> dict[str, int]:
        """Zaehlt gespeicherte Rueckmeldungen je Kategorie.

        Returns:
            Mapping Kategorie-Datenbankwert -> Anzahl.
        """
        rows = self._fetch_all(
            "SELECT category, COUNT(*) FROM mail_feedback GROUP BY category"
        )
        return {str(row[0]): int(row[1]) for row in rows}

    # ------------------------------------------------------------------
    # Pruefstand (mail_state)
    # ------------------------------------------------------------------

    def get_state(self, key: str) -> str | None:
        """Liest einen Pruefstandswert.

        Args:
            key: Schluessel, z. B. STATE_LAST_SEARCH_AFTER.

        Returns:
            Gespeicherter Wert oder None, wenn nie gesetzt.
        """
        row = self._fetch_one("SELECT value FROM mail_state WHERE key = ?", (key,))
        return None if row is None else str(row[0])

    def set_state(self, key: str, value: str) -> None:
        """Setzt einen Pruefstandswert (Idempotent, ersetzt den alten Wert).

        Args:
            key: Schluessel.
            value: Wert als Text.

        Raises:
            SuggestionError: SQLite-Fehler beim Schreiben.
        """
        try:
            self._conn.execute(
                "INSERT INTO mail_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(
                exc, "MailState", key, "Saving mail state"
            ) from exc

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    @staticmethod
    def _select_sql() -> str:
        """SELECT-Konstante in fester Spaltenreihenfolge."""
        return "SELECT " + ", ".join(_FEEDBACK_COLUMNS) + " FROM mail_feedback"

    @staticmethod
    def _row_to_record(row: tuple[Any, ...]) -> MailFeedbackRecord:
        """Wandelt eine Zeile in ein `MailFeedbackRecord` um.

        Args:
            row: Zeile in Reihenfolge von `_FEEDBACK_COLUMNS`.

        Returns:
            Typisierter Rueckmeldungs-Eintrag; NULL-Werte werden zu leeren
            Strings, damit die UI keine None-Faelle behandeln muss.
        """
        application_raw = row[7]
        return MailFeedbackRecord(
            id=int(row[0]),
            message_id=str(row[1]),
            thread_id=str(row[2] or ""),
            sender=str(row[3] or ""),
            subject=str(row[4] or ""),
            received_at=str(row[5] or ""),
            excerpt=str(row[6] or ""),
            application_id=None if application_raw is None else int(application_raw),
            match_reason=str(row[8] or ""),
            category=str(row[9] or "sonstiges"),
            confidence=float(row[10] or 0.0),
            extracted_company=str(row[11] or ""),
            extracted_job=str(row[12] or ""),
            extracted_date=str(row[13] or ""),
            extracted_time=str(row[14] or ""),
            extracted_location=str(row[15] or ""),
            extracted_deadline=str(row[16] or ""),
            suggestion_status=str(row[17] or "vorgeschlagen"),
            created_at=str(row[18] or ""),
            updated_at=str(row[19] or ""),
        )
