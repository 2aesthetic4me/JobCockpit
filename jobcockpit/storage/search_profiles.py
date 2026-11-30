"""SQLite-Store fuer persistente Suchprofile (Tabelle search_profiles, V5).

Die Profilstruktur wird als JSON im Feld profile_json abgelegt (Serialisierung
ueber SearchProfile.to_dict/from_dict). Das Feld is_preset unterscheidet
vorinstallierte Presets (1) von nutzerdefinierten Profilen (0).

Jedes Schreibkommando bildet eine Transaktionsgrenze: commit bei Erfolg,
rollback bei sqlite3.Error. Das Fehlermapping entspricht
jobcockpit.storage.sqlite_repository:

- UNIQUE-Verletzung  -> DuplicateEntityError
- fehlende Zeile     -> EntityNotFoundError
- sonstiger sqlite3.Error -> RepositoryError
"""
from __future__ import annotations

import builtins
import json
import sqlite3
from typing import Any

from jobcockpit.domain.search_profile import SearchProfile
from jobcockpit.storage.exceptions import (
    EntityNotFoundError,
    RepositoryError,
)
from jobcockpit.storage.sqlite_repository import SqliteStoreBase

#: Spaltenreihenfolge der Tabelle search_profiles.
_PROFILE_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "profile_json",
    "is_preset",
    "created_at",
    "updated_at",
)


class SearchProfileStore(SqliteStoreBase):
    """Speichert und lädt Suchprofile aus der Tabelle search_profiles."""

    def get(self, profile_id: int) -> SearchProfile:
        """Liefert das Profil mit dieser ID.

        Args:
            profile_id: Primerschluessel des Profils.

        Returns:
            Das SearchProfile-Objekt mit gesetzter id.

        Raises:
            EntityNotFoundError: Wenn kein Profil mit dieser ID existiert.
            RepositoryError: Wenn der gespeicherte profile_json-Wert keine
                gueltige Profilstruktur enthaelt.
        """
        columns = ", ".join(_PROFILE_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM search_profiles WHERE id = ?", (profile_id,)
        )
        if row is None:
            raise EntityNotFoundError("SearchProfile", profile_id)
        return self._row_to_profile(row)

    def get_by_name(self, name: str) -> SearchProfile:
        """Liefert das Profil mit diesem Namen (case-insensitive).

        Args:
            name: Profilname; Gross-/Kleinschreibung ist egal.

        Returns:
            Das SearchProfile-Objekt mit gesetzter id.

        Raises:
            EntityNotFoundError: Wenn kein solches Profil existiert.
            RepositoryError: Wenn der gespeicherte profile_json-Wert
                ungueltig ist.
        """
        columns = ", ".join(_PROFILE_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM search_profiles WHERE name = ? COLLATE NOCASE",
            (name,),
        )
        if row is None:
            raise EntityNotFoundError("SearchProfile", name)
        return self._row_to_profile(row)

    def list(self) -> builtins.list[SearchProfile]:
        """Listet alle Profile alphabetisch (case-insensitive).

        Rueckgabe typisiert als ``builtins.list``, weil die Methoden `list`
        den eingebauten Namen im Klassenrumpf verdeckt.

        Returns:
            Liste aller SearchProfile-Objekte mit gesetzter id.

        Raises:
            RepositoryError: Wenn ein gespeicherter profile_json-Wert
                ungueltig ist.
        """
        columns = ", ".join(_PROFILE_COLUMNS)
        rows = self._fetch_all(
            f"SELECT {columns} FROM search_profiles ORDER BY name COLLATE NOCASE ASC"
        )
        return [self._row_to_profile(row) for row in rows]

    def list_active(self) -> builtins.list[SearchProfile]:
        """Listet nur die aktiven Profile alphabetisch.

        Returns:
            Liste der Profile mit active=True.

        Raises:
            RepositoryError: Wenn ein gespeicherter profile_json-Wert
                ungueltig ist.
        """
        return [profile for profile in self.list() if profile.active]

    def create(self, profile: SearchProfile, is_preset: bool = False) -> None:
        """Legt ein neues Profil an und setzt profile.id neu.

        Args:
            profile: Das anzulegende Profil; name ist Pflicht.
            is_preset: True fuer vorinstallierte Presets, sonst False.

        Raises:
            ValueError: Wenn profile.name leer ist.
            DuplicateEntityError: Wenn der Name (case-insensitive) existiert.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if not profile.name or not profile.name.strip():
            raise ValueError("SearchProfile requires a non-empty name")

        payload = json.dumps(profile.to_dict(), ensure_ascii=False)
        try:
            cursor = self._conn.execute(
                "INSERT INTO search_profiles (name, profile_json, is_preset) "
                "VALUES (?, ?, ?)",
                (profile.name, payload, 1 if is_preset else 0),
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "SearchProfile", profile.name, "Creating search profile"
            ) from exc

        self._conn.commit()
        if cursor.lastrowid is not None:
            profile.id = cursor.lastrowid

    def update(self, profile: SearchProfile) -> None:
        """Aktualisiert ein bestehendes Profil; created_at bleibt erhalten.

        Args:
            profile: Profil mit aktueller id und neuen Werten.

        Raises:
            ValueError: Wenn profile.id None oder profile.name leer ist.
            EntityNotFoundError: Wenn kein Profil mit dieser ID existiert.
            DuplicateEntityError: Wenn der neue Name case-insensitive bereits
                einem anderen Profil gehoert.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if profile.id is None:
            raise ValueError("SearchProfile.update requires an id")
        if not profile.name or not profile.name.strip():
            raise ValueError("SearchProfile requires a non-empty name")

        exists = self._fetch_one(
            "SELECT id FROM search_profiles WHERE id = ?", (profile.id,)
        )
        if exists is None:
            raise EntityNotFoundError("SearchProfile", profile.id)

        payload = json.dumps(profile.to_dict(), ensure_ascii=False)
        try:
            self._conn.execute(
                "UPDATE search_profiles "
                "SET name = ?, profile_json = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (profile.name, payload, profile.id),
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "SearchProfile", str(profile.id), "Updating search profile"
            ) from exc

        self._conn.commit()

    def set_active(self, profile_id: int, active: bool) -> SearchProfile:
        """Schaltet ein Profil aktiv/inaktiv und liefert die aktualisierte Fassung.

        Args:
            profile_id: Primerschluessel des Profils.
            active: True aktiviert, False deaktiviert das Profil.

        Returns:
            Das aktualisierte SearchProfile.

        Raises:
            EntityNotFoundError: Wenn kein Profil mit dieser ID existiert.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        profile = self.get(profile_id)
        profile.active = active
        self.update(profile)
        return profile

    def delete(self, profile_id: int) -> None:
        """Loescht das Profil mit dieser ID.

        Args:
            profile_id: Primerschluessel des Profils.

        Raises:
            EntityNotFoundError: Wenn kein Profil mit dieser ID existiert.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        exists = self._fetch_one(
            "SELECT id FROM search_profiles WHERE id = ?", (profile_id,)
        )
        if exists is None:
            raise EntityNotFoundError("SearchProfile", profile_id)

        try:
            self._conn.execute(
                "DELETE FROM search_profiles WHERE id = ?", (profile_id,)
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "SearchProfile", str(profile_id), "Deleting search profile"
            ) from exc

        self._conn.commit()

    @staticmethod
    def _row_to_profile(row: tuple[Any, ...]) -> SearchProfile:
        """Wandelt eine SELECT-Zeile in ein SearchProfile-Modell um.

        Args:
            row: Zeile in Reihenfolge von _PROFILE_COLUMNS.

        Returns:
            Das SearchProfile-Objekt mit gesetzter id.

        Raises:
            RepositoryError: Wenn profile_json kein gueltiges Profil enthaelt.
        """
        record = dict(zip(_PROFILE_COLUMNS, row))
        try:
            data = json.loads(str(record["profile_json"]))
        except (TypeError, ValueError) as exc:
            raise RepositoryError(
                f"Parsing search profile {record.get('id')!r} failed",
                str(exc),
            ) from exc
        if not isinstance(data, dict):
            raise RepositoryError(
                f"Parsing search profile {record.get('id')!r} failed",
                "profile_json is not a JSON object",
            )
        profile = SearchProfile.from_dict(data)
        profile.id = int(record["id"])
        return profile


def seed_default_profiles(
    store: SearchProfileStore, profiles: list[SearchProfile]
) -> int:
    """Legt fehlende Preset-Profile idempotent an (UPSERT-artig ueber Namen).

    Args:
        store: Ziel-Store fuer die Profile.
        profiles: Preset-Profile, z. B. aus jobcockpit.matching.presets.

    Returns:
        Anzahl der neu angelegten Profile.

    Raises:
        RepositoryError: Bei SQLite-Fehlern ausserhalb beherrschter Duplikate.
    """
    created = 0
    for profile in profiles:
        try:
            store.get_by_name(profile.name)
        except EntityNotFoundError:
            store.create(profile, is_preset=True)
            created += 1
    return created
