"""SQLite-Store fuer das strukturierte Stellendetail (Tabelle job_details, V6).

Genau eine Detailzeile je Bewerbung (application_id ist Primerschluessel),
daher ist ``upsert`` der einzige Schreibweg. Die Struktur liegt als JSON in
``requirements_json`` und ``warning_json``; die uebrigen Felder sind eigene
Spalten, damit Frist und Route ohne JSON-Parsing filterbar bleiben.

Wie in den anderen Stores gilt: jedes Schreibkommando ist eine
Transaktionsgrenze (commit bei Erfolg, rollback bei ``sqlite3.Error``), und
``sqlite3.Error`` wird auf die Storage-Ausnahmen aus
``jobcockpit.storage.exceptions`` abgebildet.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from jobcockpit.domain.job_detail import JobDetail
from jobcockpit.storage.exceptions import EntityNotFoundError, RepositoryError
from jobcockpit.storage.sqlite_repository import SqliteStoreBase

#: Spaltenreihenfolge der Tabelle job_details.
_DETAIL_COLUMNS: tuple[str, ...] = (
    "application_id",
    "description",
    "requirements_json",
    "tasks",
    "contact",
    "deadline",
    "route",
    "source_kind",
    "warning_json",
    "created_at",
    "updated_at",
)


class JobDetailStore(SqliteStoreBase):
    """Speichert und lädt das aufbereitete Stellendetail je Bewerbung."""

    def get(self, application_id: int) -> JobDetail:
        """Liefert das Detail einer Bewerbung.

        Args:
            application_id: Bewerbungs-ID (Primerschluessel).

        Returns:
            Das JobDetail-Objekt mit gesetzem application_id.

        Raises:
            EntityNotFoundError: Wenn kein Detail zu dieser Bewerbung
                existiert.
            RepositoryError: Wenn ein gespeicherter JSON-Wert ungueltig ist.
        """
        columns = ", ".join(_DETAIL_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM job_details WHERE application_id = ?",
            (application_id,),
        )
        if row is None:
            raise EntityNotFoundError("JobDetail", application_id)
        return self._row_to_detail(row)

    def find(self, application_id: int) -> JobDetail | None:
        """Liefert das Detail einer Bewerbung oder None (ohne Ausnahme).

        Args:
            application_id: Bewerbungs-ID.

        Returns:
            Das JobDetail-Objekt oder None, wenn kein Detail gespeichert ist.

        Raises:
            RepositoryError: Wenn ein gespeicherter JSON-Wert ungueltig ist.
        """
        try:
            return self.get(application_id)
        except EntityNotFoundError:
            return None

    def upsert(self, detail: JobDetail) -> None:
        """Legt das Detail an oder ersetzt es; created_at bleibt erhalten.

        Args:
            detail: Das gespeicherte Stellendetail.

        Raises:
            RepositoryError: Wenn ein JSON-Wert ungueltig ist oder die
                Bewerbung nicht existiert (Foreign Key) bzw. ein sonstiger
                SQLite-Fehler auftritt.
        """
        payload = detail.to_dict()
        try:
            requirements_json = json.dumps(
                payload["requirements"], ensure_ascii=False, sort_keys=True
            )
            warning_json = json.dumps(
                payload["warnings"], ensure_ascii=False, sort_keys=True
            )
        except (TypeError, ValueError) as exc:
            raise RepositoryError(
                f"Serialisieren des Stellendetails {detail.application_id} "
                "fehlgeschlagen",
                str(exc),
            ) from exc

        try:
            self._conn.execute(
                """
                INSERT INTO job_details (
                    application_id, description, requirements_json, tasks,
                    contact, deadline, route, source_kind, warning_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(application_id) DO UPDATE SET
                    description = excluded.description,
                    requirements_json = excluded.requirements_json,
                    tasks = excluded.tasks,
                    contact = excluded.contact,
                    deadline = excluded.deadline,
                    route = excluded.route,
                    source_kind = excluded.source_kind,
                    warning_json = excluded.warning_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    detail.application_id,
                    detail.description,
                    requirements_json,
                    detail.tasks,
                    detail.contact,
                    detail.deadline,
                    detail.route,
                    detail.source_kind.value,
                    warning_json,
                ),
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc,
                "JobDetail",
                str(detail.application_id),
                "Saving job detail",
            ) from exc

        self._conn.commit()

    def delete(self, application_id: int) -> bool:
        """Entfernt das Detail einer Bewerbung (idempotent).

        Args:
            application_id: Bewerbungs-ID.

        Returns:
            True, wenn eine Zeile geloescht wurde, sonst False.

        Raises:
            RepositoryError: Bei SQL- oder Verbindungsfehlern.
        """
        try:
            cursor = self._conn.execute(
                "DELETE FROM job_details WHERE application_id = ?",
                (application_id,),
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc,
                "JobDetail",
                str(application_id),
                "Deleting job detail",
            ) from exc
        self._conn.commit()
        return cursor.rowcount > 0

    @staticmethod
    def _row_to_detail(row: tuple[Any, ...]) -> JobDetail:
        """Wandelt eine SELECT-Zeile in ein JobDetail-Modell um.

        Args:
            row: Zeile in Reihenfolge von _DETAIL_COLUMNS.

        Returns:
            Das JobDetail-Objekt mit gesetztem application_id.

        Raises:
            RepositoryError: Wenn requirements_json oder warning_json
                ungueltiges JSON enthaelt oder die Struktur fachlich
                ungueltig ist.
        """
        record = dict(zip(_DETAIL_COLUMNS, row))
        try:
            requirements = json.loads(str(record["requirements_json"]))
            warnings = json.loads(str(record["warning_json"]))
        except (TypeError, ValueError) as exc:
            raise RepositoryError(
                f"Parsing Stellendetail {record.get('application_id')!r} "
                "fehlgeschlagen",
                str(exc),
            ) from exc
        payload = {
            "application_id": record["application_id"],
            "description": record["description"],
            "requirements": requirements,
            "tasks": record["tasks"],
            "contact": record["contact"],
            "deadline": record["deadline"],
            "route": record["route"],
            "source_kind": record["source_kind"],
            "warnings": warnings,
        }
        try:
            return JobDetail.from_dict(
                payload,
                created_at=str(record["created_at"] or ""),
                updated_at=str(record["updated_at"] or ""),
            )
        except ValueError as exc:
            raise RepositoryError(
                f"Parsing Stellendetail {record.get('application_id')!r} "
                "fehlgeschlagen",
                str(exc),
            ) from exc
