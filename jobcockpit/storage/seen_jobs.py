"""Speicher fuer bereits gesehene Stellen (Tabelle seen_jobs, Schema V4).

Die Tabelle stammt hauptsaechlich aus dem Excel-Blatt 'Stellenhistorie'
(tasks/PHASE2.md, Excel-Import) und dient dem spaeteren Crawling als
Nachschlagewerk: bereits gesehene Stellen duerfen nicht als neu angezeigt,
sondern nur mit ihrer Disposition gezeigt werden.

Der Store ist die einzige Schreib-/Lesegrenze auf seen_jobs. Duplikate
werden ueber einen normalisierten match_key (Firma + Titel, Umlaute
gefoldt) erkannt; derselbe Aufruf ist damit wiederholbar (UPSERT).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from jobcockpit.storage.exceptions import RepositoryError

#: Explizite Spaltenliste: SELECT- und INSERT-Reihenfolge bleiben stabil.
_SEEN_JOB_COLUMNS: tuple[str, ...] = (
    "id",
    "match_key",
    "company_name",
    "title",
    "location",
    "url",
    "source",
    "fit_class",
    "disposition",
    "note",
    "first_seen",
    "last_seen",
    "application_id",
    "created_at",
    "updated_at",
)

#: Normalisierungstabelle nach casefold(); casefold wandelt ß bereits zu ss.
_UMLAUT_FOLD = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
    }
)


def fold_text(text: str) -> str:
    """Normalisiert Text fuer vergleichbare Schluessel.

    Args:
        text: Beliebiger Rohtext (Firmenname, Titel).

    Returns:
        Kleingeschriebener Text mit aufgelosten Umlauten (ae/oe/ue/ss)
        und auf einfache Leerzeichen komprimierten Whitespace-Folgen.
    """
    return " ".join(text.casefold().translate(_UMLAUT_FOLD).split())


def seen_job_match_key(company_name: str, title: str) -> str:
    """Baut den stabilen Duplikatschluessel einer gesehenen Stelle.

    Args:
        company_name: Firmenname der Stelle.
        title: Stellenbezeichnung der Stelle.

    Returns:
        Normalisierter Schluessel '<firma>|<titel>' fuer die UNIQUE-Spalte
        seen_jobs.match_key.
    """
    return f"{fold_text(company_name)}|{fold_text(title)}"


@dataclass(frozen=True)
class SeenJobRecord:
    """Gelesener Eintrag der Tabelle seen_jobs.

    Attribute:
        id: Primerschluessel.
        match_key: Normalisierter Duplikatschluessel (Firma|Titel).
        company_name: Firmenname.
        title: Stellenbezeichnung.
        location: Einsatzort oder None.
        url: URL der Stellenanzeige oder None.
        source: Quelle der Entdeckung (z. B. Excel, Quelle) oder None.
        fit_class: Fit-Klasse (CORE MATCH, ...) oder None.
        disposition: Disposition (Bereits gesehen, Beworben, ...) oder None.
        note: Hinweis / Haupt-Gap oder None.
        first_seen: Erstmals genannt (ISO-Text) oder None.
        last_seen: Zuletzt gesehen (ISO-Text) oder None.
        application_id: Verknuepfte Bewerbung oder None.
        created_at: Anlagezeitpunkt (ISO-Text).
        updated_at: Letzte Aenderung (ISO-Text).
    """

    id: int
    match_key: str
    company_name: str
    title: str
    location: str | None
    url: str | None
    source: str | None
    fit_class: str | None
    disposition: str | None
    note: str | None
    first_seen: str | None
    last_seen: str | None
    application_id: int | None
    created_at: str
    updated_at: str


class SeenJobStore:
    """Liest und schreibt die Liste bereits gesehener Stellen."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert den Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V4-Datenbank; foreign_keys
                wird aktiviert, damit eine unbekannte application_id sofort
                scheitert.
        """
        self._conn = connection
        self._conn.execute("PRAGMA foreign_keys=ON")

    def upsert(
        self,
        company_name: str,
        title: str,
        location: str | None = None,
        url: str | None = None,
        source: str | None = None,
        fit_class: str | None = None,
        disposition: str | None = None,
        note: str | None = None,
        first_seen: str | None = None,
        last_seen: str | None = None,
        application_id: int | None = None,
    ) -> tuple[int, bool]:
        """Legt eine gesehene Stelle an oder aktualisiert sie ohne Dublette.

        Bestehende Eintraege werden ueber den match_key gefunden. Neue,
        gesetzte Felder ergaenzen vorhandene Werte; first_seen/last_seen
        behalten den fruehesten spaetesten Rand bei. Kein Feld wird mit
        None ueberschrieben.

        Args:
            company_name: Firmenname (Pflicht).
            title: Stellenbezeichnung (Pflicht).
            location: Einsatzort oder None.
            url: URL der Stellenanzeige oder None.
            source: Quelle der Entdeckung oder None.
            fit_class: Fit-Klasse oder None.
            disposition: Disposition oder None.
            note: Hinweis / Haupt-Gap oder None.
            first_seen: Erstmals genannt (ISO-Text) oder None.
            last_seen: Zuletzt gesehen (ISO-Text) oder None.
            application_id: Verknuepfte Bewerbungs-ID oder None.

        Returns:
            Tuple (id, created): created ist True nur bei neu angelegtem
            Eintrag, False bei Aktualisierung eines bestehenden.

        Raises:
            ValueError: Wenn company_name oder title leer ist.
            RepositoryError: Bei SQL-Fehlern, einschliesslich unbekannter
                application_id (Foreign-Key-Verletzung).
        """
        if not company_name.strip() or not title.strip():
            raise ValueError("SeenJobStore.upsert requires company_name and title")
        match_key = seen_job_match_key(company_name, title)
        try:
            row = self._conn.execute(
                "SELECT id, first_seen, last_seen FROM seen_jobs WHERE match_key = ?",
                (match_key,),
            ).fetchone()
            if row is None:
                cursor = self._conn.execute(
                    "INSERT INTO seen_jobs (match_key, company_name, title, "
                    "location, url, source, fit_class, disposition, note, "
                    "first_seen, last_seen, application_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        match_key,
                        company_name,
                        title,
                        location,
                        url,
                        source,
                        fit_class,
                        disposition,
                        note,
                        first_seen,
                        last_seen,
                        application_id,
                    ),
                )
                new_id = int(cursor.lastrowid) if cursor.lastrowid is not None else 0
                self._conn.commit()
                return new_id, True

            existing_id = int(row[0])
            merged_first = _min_text(row[1], first_seen)
            merged_last = _max_text(row[2], last_seen)
            self._conn.execute(
                "UPDATE seen_jobs SET "
                "location = COALESCE(?, location), "
                "url = COALESCE(?, url), "
                "source = COALESCE(?, source), "
                "fit_class = COALESCE(?, fit_class), "
                "disposition = COALESCE(?, disposition), "
                "note = COALESCE(?, note), "
                "first_seen = COALESCE(?, first_seen), "
                "last_seen = COALESCE(?, last_seen), "
                "application_id = COALESCE(?, application_id) "
                "WHERE id = ?",
                (
                    location,
                    url,
                    source,
                    fit_class,
                    disposition,
                    note,
                    merged_first,
                    merged_last,
                    application_id,
                    existing_id,
                ),
            )
            self._conn.commit()
            return existing_id, False
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise RepositoryError(
                "Gesehene Stelle konnte nicht gespeichert werden", str(exc)
            ) from exc

    def find(
        self,
        company_name: str,
        title: str,
        url: str | None = None,
    ) -> SeenJobRecord | None:
        """Findet eine bereits gesehene Stelle (Rolle/Firma zwingend).

        Args:
            company_name: Firmenname der gesuchten Stelle.
            title: Stellenbezeichnung der gesuchten Stelle.
            url: Optionale URL; ohne dieselbe Firma und Rolle kein Treffer.

        Returns:
            Der passende Eintrag oder None, wenn die Stelle unbekannt ist.

        Raises:
            RepositoryError: Bei SQL-Fehlern.
        """
        try:
            if url and url.strip():
                row = self._conn.execute(
                    f"SELECT {', '.join(_SEEN_JOB_COLUMNS)} FROM seen_jobs "
                    "WHERE url = ? COLLATE NOCASE LIMIT 1",
                    (url.strip(),),
                ).fetchone()
                if row is not None and row[1] == seen_job_match_key(company_name, title):
                    return self._row_to_record(row)
            row = self._conn.execute(
                f"SELECT {', '.join(_SEEN_JOB_COLUMNS)} FROM seen_jobs "
                "WHERE match_key = ? LIMIT 1",
                (seen_job_match_key(company_name, title),),
            ).fetchone()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Gesehene Stellen konnten nicht gelesen werden", str(exc)
            ) from exc
        if row is None:
            return None
        return self._row_to_record(row)

    def list_all(self) -> list[SeenJobRecord]:
        """Listet alle gesehenen Stellen in deterministischer Reihenfolge.

        Returns:
            Eintraege sortiert nach company_name, title und id.

        Raises:
            RepositoryError: Bei SQL-Fehlern.
        """
        try:
            rows = self._conn.execute(
                f"SELECT {', '.join(_SEEN_JOB_COLUMNS)} FROM seen_jobs "
                "ORDER BY company_name COLLATE NOCASE ASC, title ASC, id ASC"
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Gesehene Stellen konnten nicht gelesen werden", str(exc)
            ) from exc
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: tuple[object, ...]) -> SeenJobRecord:
        """Uebersetzt eine seen_jobs-Zeile in ein SeenJobRecord.

        Args:
            row: Zeile in Reihenfolge von _SEEN_JOB_COLUMNS.

        Returns:
            Das Datenobjekt mit typisierten Feldern.
        """
        return SeenJobRecord(
            id=int(str(row[0])),
            match_key=str(row[1]),
            company_name=str(row[2]),
            title=str(row[3]),
            location=None if row[4] is None else str(row[4]),
            url=None if row[5] is None else str(row[5]),
            source=None if row[6] is None else str(row[6]),
            fit_class=None if row[7] is None else str(row[7]),
            disposition=None if row[8] is None else str(row[8]),
            note=None if row[9] is None else str(row[9]),
            first_seen=None if row[10] is None else str(row[10]),
            last_seen=None if row[11] is None else str(row[11]),
            application_id=None if row[12] is None else int(str(row[12])),
            created_at=str(row[13]),
            updated_at=str(row[14]),
        )


def _min_text(a: str | None, b: str | None) -> str | None:
    """Liefert den lexikografisch frueheren ISO-Text (None ignoriert).

    Args:
        a: Erster ISO-Text oder None.
        b: Zweiter ISO-Text oder None.

    Returns:
        Der kleinere der beiden Werte; None nur wenn beide None sind.
    """
    if a is None:
        return b
    if b is None:
        return a
    return a if a <= b else b


def _max_text(a: str | None, b: str | None) -> str | None:
    """Liefert den lexikografisch spaeteren ISO-Text (None ignoriert).

    Args:
        a: Erster ISO-Text oder None.
        b: Zweiter ISO-Text oder None.

    Returns:
        Der groessere der beiden Werte; None nur wenn beide None sind.
    """
    if a is None:
        return b
    if b is None:
        return a
    return a if a >= b else b
