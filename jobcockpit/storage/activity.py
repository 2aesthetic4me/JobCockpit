"""Lesende Zusammenfassung aller Cockpit-Aktivitaeten (Aktivitaets-Log).

Das Cockpit schreibt Nachweise bereits an drei Stellen: Statusuebergaenge in
``status_history``, Quellenlaeufe in ``search_runs`` und LLM-Anfragen in
``llm_runs``. Dieses Modelliert keine neue Tabelle, sondern fuehrt genau diese
Zeitstempel zu einer chronologischen Ansicht zusammen. Dadurch bleibt jede
Zeile auf ihre Ursprungstabelle zurueckfuehrbar, und es gibt keine zweite,
widerspruechliche Wahrheit ueber das, was passiert ist.

Grenze: Es werden ausschliesslich vorhandene Tabellen gelesen. Aktionen ohne
eigene Tabelle (Anmeldung, Konto geloescht, Bewerbungsordner erzeugt) tauchen
hier bewusst nicht auf; fuer sie waere eine eigene ``activity_log``-Tabelle mit
Migration noetig.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from jobcockpit.storage.exceptions import RepositoryError

#: Kategorien, die diese Ansicht kennt (Feld ``category``).
ACTIVITY_CATEGORIES: tuple[str, ...] = ("status", "crawl", "llm")

#: Referenzzeitpunkt fuer Zeitstempel, die nicht lesbar sind. Solche Eintraege
#: rutschen in der sortierten Ansicht ans Ende, statt die Sortierung zu sprengen.
_UNPARSEABLE_SORT_KEY = datetime(1, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class ActivityEntry:
    """Eine Zeile der Aktivitaetsansicht.

    Attribute:
        occurred_at: Zeitstempel als ISO-Text aus der Datenbank; leer, wenn die
            Zeile keinen Zeitstempel hat.
        category: Herkunft der Zeile: 'status', 'crawl' oder 'llm'.
        action: Menschenlesbare Kurzbeschreibung der Aktion.
        detail: Einzelheiten zur Aktion (Zaehlungen, Statusnamen, Fehlergrund).
        reference: Worauf sich die Aktion bezieht (Bewerbung, Quelle, Modell).
    """

    occurred_at: str
    category: str
    action: str
    detail: str
    reference: str


def parse_activity_timestamp(value: object) -> Optional[datetime]:
    """Wandelt einen gespeicherten Zeitstempel in eine UTC-Zeit um.

    Args:
        value: Rohwert aus einer TEXT-Spalte; erwartet ISO-Text, auch mit
            Leerzeichen als Trenner (SQLite-``CURRENT_TIMESTAMP``).

    Returns:
        Zeit mit Zeitzone (UTC, wenn der Wert zonefrei ist) oder None, wenn der
        Wert fehlt oder nicht lesbar ist.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


class ActivityStore:
    """Liest die Aktivitaetshistorie aus den vorhandenen Nachweistabellen."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert das Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V2-Datenbank. Das Store
                schreibt nichts und aendert keine Schema-Objekte.
        """
        self._conn = connection

    def list_activity(self, limit: int = 100) -> list[ActivityEntry]:
        """Liefert die neuesten Aktivitaeten ueber alle Nachweistabellen.

        Aus jeder Tabelle werden bis zu ``limit`` Zeilen gelesen, gemeinsam
        sortiert und auf ``limit`` gekuerzt. Nicht lesbare Zeitstempel landen
        am Ende, damit bekannte Ereignisse sichtbar bleiben.

        Args:
            limit: Maximale Anzahl Eintraege (neueste zuerst).

        Returns:
            Eintraege absteigend nach Zeitstempel.

        Raises:
            ValueError: ``limit`` ist kleiner als 1.
            RepositoryError: Eine Anfrage gegen die Datenbank schlaegt fehl.
        """
        if limit < 1:
            raise ValueError("limit muss mindestens 1 sein")
        entries = [
            *self._status_entries(limit),
            *self._crawl_entries(limit),
            *self._llm_entries(limit),
        ]
        entries.sort(
            key=lambda entry: (
                parse_activity_timestamp(entry.occurred_at)
                or _UNPARSEABLE_SORT_KEY,
                entry.occurred_at,
            ),
            reverse=True,
        )
        return entries[:limit]

    def _status_entries(self, limit: int) -> list[ActivityEntry]:
        """Liest Statusuebergaenge inklusive Bewerbung und Statusnamen.

        Args:
            limit: Maximale Anzahl Zeilen aus ``status_history``.

        Returns:
            Eintraege der Kategorie 'status'.

        Raises:
            RepositoryError: Die Anfrage schlaegt fehl.
        """
        try:
            rows = self._conn.execute(
                "SELECT sh.changed_at, sh.source, sh.note, a.title, co.name, "
                " so.label, sn.label "
                "FROM status_history sh "
                "JOIN applications a ON a.id = sh.application_id "
                "JOIN companies co ON co.id = a.company_id "
                "LEFT JOIN statuses so ON so.id = sh.old_status_id "
                "LEFT JOIN statuses sn ON sn.id = sh.new_status_id "
                "ORDER BY sh.changed_at DESC, sh.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Status-Historie fuer die Aktivitaetsansicht konnte nicht "
                "gelesen werden",
                str(exc),
            ) from exc
        entries: list[ActivityEntry] = []
        for row in rows:
            changed_at, source, note, title, company = row[0], row[1], row[2], row[3], row[4]
            old_label, new_label = row[5], row[6]
            wechsel = (
                f"{old_label or '?'} -> {new_label or '?'}"
                if new_label is not None
                else "Status unbekannt"
            )
            details = [wechsel]
            if note:
                details.append(str(note))
            if source:
                details.append(f"Quelle: {source}")
            entries.append(
                ActivityEntry(
                    occurred_at=_text(changed_at),
                    category="status",
                    action="Status geaendert",
                    detail=" | ".join(details),
                    reference=f"{company or 'Unbekannte Firma'} - {title or '?'}",
                )
            )
        return entries

    def _crawl_entries(self, limit: int) -> list[ActivityEntry]:
        """Liest Quellenlaeufe inklusive Quellenname.

        Args:
            limit: Maximale Anzahl Zeilen aus ``search_runs``.

        Returns:
            Eintraege der Kategorie 'crawl'.

        Raises:
            RepositoryError: Die Anfrage schlaegt fehl.
        """
        try:
            rows = self._conn.execute(
                "SELECT sr.started_at, sr.found_total, sr.new_total, "
                " sr.success, sr.error_message, js.name, sr.source_id "
                "FROM search_runs sr "
                "LEFT JOIN job_sources js ON js.id = sr.source_id "
                "ORDER BY sr.started_at DESC, sr.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Quellenlaeufe fuer die Aktivitaetsansicht konnten nicht "
                "gelesen werden",
                str(exc),
            ) from exc
        entries: list[ActivityEntry] = []
        for row in rows:
            started_at, found, new, success, error, name, source_id = row
            if not success:
                detail = f"fehlgeschlagen: {error or 'Grund unbekannt'}"
            else:
                detail = (
                    f"{int(found or 0)} Stellen gefunden, "
                    f"{int(new or 0)} neue"
                )
            reference = name or f"Quelle {source_id if source_id is not None else '?'}"
            entries.append(
                ActivityEntry(
                    occurred_at=_text(started_at),
                    category="crawl",
                    action="Crawl-Lauf",
                    detail=detail,
                    reference=reference,
                )
            )
        return entries

    def _llm_entries(self, limit: int) -> list[ActivityEntry]:
        """Liest LLM-Nachweise inklusive zugehoeriger Bewerbung.

        Args:
            limit: Maximale Anzahl Zeilen aus ``llm_runs``.

        Returns:
            Eintraege der Kategorie 'llm'.

        Raises:
            RepositoryError: Die Anfrage schlaegt fehl.
        """
        try:
            rows = self._conn.execute(
                "SELECT lr.started_at, lr.task_type, lr.provider, lr.model, "
                " lr.success, lr.error_message, a.title, co.name "
                "FROM llm_runs lr "
                "LEFT JOIN applications a ON a.id = lr.application_id "
                "LEFT JOIN companies co ON co.id = a.company_id "
                "ORDER BY lr.started_at DESC, lr.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "LLM-Nachweise fuer die Aktivitaetsansicht konnten nicht "
                "gelesen werden",
                str(exc),
            ) from exc
        entries: list[ActivityEntry] = []
        for row in rows:
            started_at, task_type, provider, model, success, error = row[:6]
            title, company = row[6], row[7]
            if success:
                detail = f"{task_type} mit {model or provider or 'unbekanntem Modell'}"
            else:
                detail = (
                    f"{task_type} mit {model or provider or 'unbekanntem Modell'} "
                    f"fehlgeschlagen: {error or 'Grund unbekannt'}"
                )
            reference = (
                f"{company or 'Unbekannte Firma'} - {title}"
                if title
                else "ohne Bewerbungsbezug"
            )
            entries.append(
                ActivityEntry(
                    occurred_at=_text(started_at),
                    category="llm",
                    action="LLM-Anfrage",
                    detail=detail,
                    reference=reference,
                )
            )
        return entries


def _text(value: object) -> str:
    """Normalisiert einen TEXT-Spaltenwert auf einen String ('' fuer NULL)."""
    return "" if value is None else str(value)
