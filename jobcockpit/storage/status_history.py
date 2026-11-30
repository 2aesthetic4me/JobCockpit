"""Schreib- und Lesepfad fuer die Status-Historie (R07-Finding H1).

Der Prototyp schrieb bei Anlage und Statuswechsel je eine Zeile in
`status_history`; dieser Pfad fehlte im V2-Code. Das Store schliesst die
Luecke: jede Statusaenderung wird als Audit-Eintrag mit alter/neuer Status-ID,
Zeitpunkt und optionaler Notiz persistiert. Der Presenter ruft das Store nach
erfolgreicher Aenderung auf, damit fehlgeschlagene Wechsel keine Historie
schreiben.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from jobcockpit.storage.exceptions import RepositoryError


#: Erlaubte Herkunftsquellen einer Statusaenderung (Spalte source).
STATUS_SOURCES: tuple[str, ...] = ("manuell", "excel", "gmail")


@dataclass(frozen=True)
class StatusHistoryEntry:
    """Gelesener Historieneintrag der Tabelle status_history.

    Attribute:
        application_id: Bewerbung, deren Status sich aenderte.
        old_status_id: Vorheriger Status (None bei der Anlage).
        new_status_id: Neuer Status nach der Aenderung.
        changed_at: Zeitpunkt der Aenderung (ISO-Text oder None bei
            Datenbank-Defaults aus Altdaten).
        note: Optionale Notiz, z. B. 'Bewerbung angelegt'.
        source: Herkunftsquelle der Aenderung ('manuell', 'excel',
            'gmail'); Altdaten gelten als 'manuell'.
    """

    application_id: int
    old_status_id: int | None
    new_status_id: int
    changed_at: str | None
    note: str | None
    source: str = "manuell"


class StatusHistoryStore:
    """Persistiert Statusuebergaenge einer Bewerbung (Tabelle status_history)."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert das Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V2-Datenbank; foreign_keys
                wird aktiviert, damit unbekannte Status-IDs sofort scheitern.
        """
        self._conn = connection
        self._conn.execute("PRAGMA foreign_keys=ON")

    def record(
        self,
        application_id: int,
        old_status_id: int | None,
        new_status_id: int,
        note: str | None = None,
        changed_at: str | None = None,
        source: str = "manuell",
    ) -> None:
        """Schreibt genau eine Historienzeile und committet sie.

        Args:
            application_id: Bewerbung, deren Status sich geaendert hat.
            old_status_id: Vorheriger Status; None bei der Erstanlage.
            new_status_id: Neuer Status.
            note: Optionale Menschenlesbare Notiz.
            changed_at: Optionaler Zeitpunkt (ISO-Text) fuer uebernommene
                Altdaten, z. B. Excel-Import; None nutzt den
                Datenbank-Default CURRENT_TIMESTAMP.
            source: Herkunftsquelle der Aenderung; eine der in
                STATUS_SOURCES erlaubten Quellen ('manuell', 'excel',
                'gmail').

        Raises:
            RepositoryError: Bei SQL-Fehlern, einschliesslich unbekannter
                Bewerbungs- oder Status-IDs (Foreign-Key-Verletzung) oder
                einer nicht erlaubten Quelle.
        """
        if source not in STATUS_SOURCES:
            raise RepositoryError(
                "Unbekannte Herkunftsquelle in der Status-Historie",
                f"{source!r}; erlaubt: {', '.join(STATUS_SOURCES)}",
            )
        try:
            if changed_at is None:
                self._conn.execute(
                    "INSERT INTO status_history "
                    "(application_id, old_status_id, new_status_id, note, source) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (application_id, old_status_id, new_status_id, note, source),
                )
            else:
                self._conn.execute(
                    "INSERT INTO status_history "
                    "(application_id, old_status_id, new_status_id, changed_at, "
                    "note, source) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        application_id,
                        old_status_id,
                        new_status_id,
                        changed_at,
                        note,
                        source,
                    ),
                )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise RepositoryError(
                "Status-Historie konnte nicht geschrieben werden", str(exc)
            ) from exc
        self._conn.commit()

    def exists_similar(
        self,
        application_id: int,
        new_status_id: int,
        changed_at: str,
        note: str | None,
    ) -> bool:
        """Prueft, ob ein inhaltlich gleicher Historieneintrag schon existiert.

        Der Import-Verlauf ist damit wiederholbar: derselbe Ereignistext
        mit gleichem Datum und Zielstatus wird nicht erneut geschrieben.

        Args:
            application_id: Bewerbung des Ereignisses.
            new_status_id: Zielstatus des Ereignisses.
            changed_at: Ereigniszeitpunkt (ISO-Text) fuer den Vergleich.
            note: Notiztext (enthält Ereignis und Rohstatus) fuer den
                exakten Vergleich; None vergleicht nur NOT NULL note IS NULL.

        Returns:
            True, wenn ein uebereinstimmender Eintrag existiert.

        Raises:
            RepositoryError: Bei SQL- oder Verbindungsfehlern.
        """
        try:
            row = self._conn.execute(
                "SELECT 1 FROM status_history "
                "WHERE application_id = ? AND new_status_id = ? "
                "AND changed_at = ? AND note IS ? "
                "LIMIT 1",
                (application_id, new_status_id, changed_at, note),
            ).fetchone()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Status-Historie konnte nicht gelesen werden", str(exc)
            ) from exc
        return row is not None

    def exists_with_note(self, application_id: int, note: str) -> bool:
        """Prueft, ob ein Eintrag mit exakt diesem Notiztext schon existiert.

        Dient dem wiederholbaren Import von Verlauf-Zeilen ohne Datum: ohne
        Ereignisdatum ist der Notiztext der einzige stabile Schluessel.

        Args:
            application_id: Bewerbung des Ereignisses.
            note: Exakter Notiztext fuer den Vergleich.

        Returns:
            True, wenn ein Eintrag mit diesem Notiztext existiert.

        Raises:
            RepositoryError: Bei SQL- oder Verbindungsfehlern.
        """
        try:
            row = self._conn.execute(
                "SELECT 1 FROM status_history "
                "WHERE application_id = ? AND note IS ? LIMIT 1",
                (application_id, note),
            ).fetchone()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Status-Historie konnte nicht gelesen werden", str(exc)
            ) from exc
        return row is not None

    def list_for_application(self, application_id: int) -> list[StatusHistoryEntry]:
        """Liefert alle Historieneintraege einer Bewerbung in Zeitreihenfolge.

        Args:
            application_id: Bewerbung deren Historie gelesen wird.

        Returns:
            Eintraege aufsteigend nach changed_at und id (aelteste zuerst).
        """
        rows = self._conn.execute(
            "SELECT application_id, old_status_id, new_status_id, changed_at, note, "
            "source FROM status_history WHERE application_id = ? "
            "ORDER BY changed_at ASC, id ASC",
            (application_id,),
        ).fetchall()
        return [
            StatusHistoryEntry(
                application_id=int(row[0]),
                old_status_id=None if row[1] is None else int(row[1]),
                new_status_id=int(row[2]),
                changed_at=None if row[3] is None else str(row[3]),
                note=None if row[4] is None else str(row[4]),
                source=_safe_source(row[5]),
            )
            for row in rows
        ]

    def list_recent(
        self,
        limit: int = 50,
        source: str | None = None,
    ) -> list[StatusHistoryEntry]:
        """Liefert die aktuellsten Historieneintraege ueber alle Bewerbungen.

        Die Verlaufsansicht (T13) benoetigt einen Quellfilter, ohne jede
        Bewerbung einzeln lesen zu muessen.

        Args:
            limit: Maximale Anzahl Eintraege (neueste zuerst).
            source: Optionaler Filter auf eine Quelle aus STATUS_SOURCES;
                None liefert alle Quellen.

        Returns:
            Eintraege absteigend nach changed_at und id (neueste zuerst).

        Raises:
            ValueError: limit ist kleiner als 1.
            RepositoryError: source ist keine erlaubte Quelle oder die
                Anfrage schlaegt fehl.
        """
        if limit < 1:
            raise ValueError("limit muss mindestens 1 sein")
        if source is not None and source not in STATUS_SOURCES:
            raise RepositoryError(
                "Unbekannte Herkunftsquelle in der Status-Historie",
                f"{source!r}; erlaubt: {', '.join(STATUS_SOURCES)}",
            )
        source_clause = ""
        params: list[object] = []
        if source is not None:
            source_clause = " AND source = ?"
            params.append(source)
        params.append(limit)
        try:
            rows = self._conn.execute(
                "SELECT application_id, old_status_id, new_status_id, changed_at, "
                "note, source FROM status_history WHERE 1=1"
                f"{source_clause} ORDER BY changed_at DESC, id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Status-Historie konnte nicht gelesen werden", str(exc)
            ) from exc
        return [
            StatusHistoryEntry(
                application_id=int(row[0]),
                old_status_id=None if row[1] is None else int(row[1]),
                new_status_id=int(row[2]),
                changed_at=None if row[3] is None else str(row[3]),
                note=None if row[4] is None else str(row[4]),
                source=_safe_source(row[5]),
            )
            for row in rows
        ]


def _safe_source(value: object) -> str:
    """Normalisiert einen gelesenen source-Wert auf eine erlaubte Quelle.

    Altdaten und manuell gesetzte NULL-Werte gelten als 'manuell', damit die
    Verlaufsansicht auch nach einer Migration ohne Datenverlust funktioniert.

    Args:
        value: roher Spaltenwert aus status_history.source.

    Returns:
        Eine der Quellen aus STATUS_SOURCES.
    """
    text = "" if value is None else str(value).strip().lower()
    return text if text in STATUS_SOURCES else "manuell"
