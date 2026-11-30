"""GUI-freier Dienst fuer Anmeldung, Profilanlage und Passwort (T09).

Der ``ProfileService`` ist die einzige Schnittstelle, die die
CustomTkinter-Anmeldung in ``jobcockpit.ui.app`` benutzt. Er kombiniert
das Profilregister (``ProfileRegistry``) mit den Profilordnern
(``create_workspace``) und haelt samtliche Regeln (Bestaetigungs-Passwort,
Import des Altbestands, Backoff-Meldungen) ohne jedes GUI testbar.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from jobcockpit.profiles.exceptions import (
    ProfileError,
    ProfileNotFoundError,
    ProfileValidationError,
)
from jobcockpit.profiles.registry import (
    LoginResult,
    ProfileRecord,
    ProfileRegistry,
)
from jobcockpit.profiles.workspace import (
    ProfileWorkspace,
    create_workspace,
    delete_workspace,
)


@dataclass(frozen=True)
class LoginSession:
    """Beglaubigte Sitzung nach erfolgreicher Anmeldung.

    Args:
        profile_name: Name des angemeldeten Profils.
        workspace: Pfade des Profilordners inkl. eigener Datenbank.
    """

    profile_name: str
    workspace: ProfileWorkspace


@dataclass(frozen=True)
class LoginAttempt:
    """Ergebnis eines Anmeldeversuchs fuer die Oberflaeche.

    Args:
        ok: True bei erfolgreicher Anmeldung.
        message: Dem Nutzer zeigbarer Text (ohne Passwort).
        retry_after_seconds: Restliche Backoff-Wartezeit; 0.0 ohne Sperre.
        session: Die Sitzung bei Erfolg, sonst None.
    """

    ok: bool
    message: str
    retry_after_seconds: float
    session: LoginSession | None


class ProfileService:
    """Verbindet Profilregister und Profilordner zu einem Dienst.

    Raises:
        ProfileError: Wenn das Profilregister nicht geoeffnet werden kann.
    """

    def __init__(
        self,
        profiles_root: Path,
        legacy_db_path: Path | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Erzeugt den Dienst ueber einem Profil-Stammordner.

        Args:
            profiles_root: Stammordner aller Profile (Standard: profiles/).
            legacy_db_path: Optionaler Pfad zur Alt-Datenbank
                (z. B. data/jobcockpit.db) fuer die Kopie-Migration.
            now: Injizierbare Uhr fuer Backoff-Tests.
        """
        self._profiles_root = Path(profiles_root)
        self._legacy_db_path = Path(legacy_db_path) if legacy_db_path else None
        self._registry = ProfileRegistry(self._profiles_root, now=now)

    @property
    def profiles_root(self) -> Path:
        """Stammordner aller Profile."""
        return self._profiles_root

    @property
    def registry_db_path(self) -> Path:
        """Pfad der Registerdatei ``profiles/registry.db``."""
        return self._registry.db_path

    def close(self) -> None:
        """Schliesst die Registerverbindung (idempotent)."""
        self._registry.close()

    def list_profiles(self) -> list[ProfileRecord]:
        """Liefert alle Profilnamen inkl. Fehlversuch-Zaehler."""
        return self._registry.list_profiles()

    def create_profile(
        self,
        name: str,
        password: str,
        confirm_password: str,
        *,
        import_legacy: bool = False,
        hash_options: Mapping[str, Any] | None = None,
    ) -> ProfileWorkspace:
        """Legt ein Profil an: Name, Passwort doppelt, optional Altbestand.

        Args:
            name: Profilname.
            password: Erstes Passwort (mindestens 10 Zeichen).
            confirm_password: Wiederholtes Passwort; muss exakt passen.
            import_legacy: True kopiert die Alt-Datenbank
                (``legacy_db_path``) in den Profilordner; die Quelle bleibt
                unveraendert.
            hash_options: Durchreich-Puffer fuer ``hash_password``
                (nur Tests; Sicherheitsgrenzen gelten unveraendert).

        Returns:
            Die Pfade des neuen Profilordners.

        Raises:
            ProfileValidationError: Passwoerter stimmen nicht ueberein,
                Passwort zu schwach oder Altbestand gewuenscht aber nicht
                gefunden.
            ProfileExistsError: Profilname bereits vergeben.
            ProfileError: Ordner-/Datenbankprobleme bei der Anlage.
        """
        if password != confirm_password:
            raise ProfileValidationError(
                "Passwort und Passwort-Wiederholung stimmen nicht ueberein."
            )
        legacy_source: Path | None = None
        if import_legacy:
            if self._legacy_db_path is None or not self._legacy_db_path.is_file():
                raise ProfileValidationError(
                    "Keine Alt-Datenbank gefunden; der Altbestand kann nicht "
                    "importiert werden.",
                    details=(
                        f"Erwartete Datei: {self._legacy_db_path or '(nicht gesetzt)'}"
                    ),
                )
            legacy_source = self._legacy_db_path
        record = self._registry.create_profile(name, password, hash_options=hash_options)
        try:
            return create_workspace(
                self._profiles_root, record.folder, legacy_source=legacy_source
            )
        except ProfileError:
            self._delete_failed_profile(record)
            raise

    def login(self, name: str, password: str) -> LoginAttempt:
        """Prueft die Anmeldung und oeffnet bei Erfolg den Profilordner.

        Args:
            name: Profilname.
            password: Das eingegebene Passwort (wird nicht gespeichert).

        Returns:
            Ein ``LoginAttempt``; bei Erfolg mit ``session`` und
            bereitstem Profilordner.
        """
        result: LoginResult = self._registry.verify_login(name, password)
        if not result.ok or result.profile is None:
            return LoginAttempt(
                ok=False,
                message=result.message,
                retry_after_seconds=result.retry_after_seconds,
                session=None,
            )
        workspace = create_workspace(self._profiles_root, result.profile.folder)
        return LoginAttempt(
            ok=True,
            message=result.message,
            retry_after_seconds=0.0,
            session=LoginSession(
                profile_name=result.profile.name, workspace=workspace
            ),
        )

    def change_password(
        self,
        name: str,
        old_password: str,
        new_password: str,
        confirm_password: str,
        *,
        hash_options: Mapping[str, Any] | None = None,
    ) -> ProfileRecord:
        """Aendert das Passwort eines Profils (altes Passwort noetig).

        Args:
            name: Profilname.
            old_password: Das bisherige Passwort.
            new_password: Das neue Passwort (mindestens 10 Zeichen).
            confirm_password: Wiederholung des neuen Passworts.
            hash_options: Durchreich-Puffer fuer ``hash_password``.

        Returns:
            Die aktualisierte Profilzeile.

        Raises:
            ProfileValidationError: Neues Passwort und Wiederholung weichen
                ab oder das neue Passwort ist zu schwach.
            ProfileNotFoundError: Profil existiert nicht.
            IncorrectPasswordError: Das alte Passwort ist falsch.
        """
        if new_password != confirm_password:
            raise ProfileValidationError(
                "Neues Passwort und Wiederholung stimmen nicht ueberein."
            )
        return self._registry.change_password(
            name, old_password, new_password, hash_options=hash_options
        )

    def delete_profile(self, name: str, *, delete_files: bool = True) -> bool:
        """Loescht ein Konto: Registerzeile und (standardmaessig) seinen Ordner.

        Der Vorgang ist endgueltig: Mit dem Profilordner verschwinden auch
        die eigene Datenbank, die Dokumente und die Bewerbungsordner des
        Kontos. Deshalb gehoert vor dem Aufruf eine Bestaetigung des
        Nutzers.

        Args:
            name: Profilname.
            delete_files: True zusaetzlich den Profilordner entfernen;
                False behaelt Dokumente und Datenbank auf der Platte.

        Returns:
            True wenn ein Profilordner geloescht wurde, False wenn kein
            Ordner existierte oder ``delete_files`` False war.

        Raises:
            ProfileNotFoundError: Das Konto existiert nicht.
            ProfileError: Registerzeile oder Ordner konnten nicht entfernt
                werden; die Meldung nennt den verbleibenden Zustand. Auch
                wenn ein anderes Profil wegen einer Namensschreibvariante
                (z. B. ``Jürgen``/``JÜRGEN``) denselben Ordner nutzt, wird
                abgebrochen, bevor etwas geloescht wird (T27).
        """
        record = self._registry.get_profile(name)
        if record is None:
            raise ProfileNotFoundError(f"Profil '{name.strip()}' existiert nicht.")
        others = self._registry.folder_collisions(record.name)
        if others:
            other_names = ", ".join(sorted(other.name for other in others))
            raise ProfileError(
                f"Profil '{record.name}' teilt sich den Ordner mit dem Profil "
                f"'{other_names}'. Es wurde nichts geloescht; bitte zuerst "
                "die kollidierenden Konten pruefen.",
                details=(
                    "Ein zweites Profil nutzt denselben Profilordner; das "
                    "Loeschen wuerde auch die Daten des anderen Kontos "
                    "entfernen."
                ),
            )
        self._registry.delete_profile(record.name)
        if not delete_files:
            return False
        try:
            return delete_workspace(self._profiles_root, record.folder)
        except ProfileError as exc:
            raise ProfileError(
                f"Konto '{record.name}' wurde aus dem Register entfernt, aber "
                f"der Profilordner konnte nicht geloescht werden.",
                details=exc.message,
            ) from exc

    def _delete_failed_profile(self, record: ProfileRecord) -> None:
        """Entfernt eine Registerzeile, deren Ordneranlage fehlschlug.

        Args:
            record: Die zurueckzunehmende Profilzeile.

        Raises:
            ProfileError: Wenn auch der Rueckbau der Registerzeile
                fehlschlaegt; der Nutzer muss den Stand pruefen.
        """
        try:
            self._registry.delete_profile(record.name)
        except ProfileError as exc:
            raise ProfileError(
                f"Profil '{record.name}' wurde angelegt, aber der Profilordner "
                "konnte nicht vorbereitet werden; der Rueckbau schlug fehl.",
                details=exc.message,
            ) from exc
