"""Profilregister ``profiles/registry.db`` mit Passwort und Backoff (T09).

Die Registerdatei haelt pro Profil den Namen, den Ordnernamen und den
Passwortnachweis (KDF, Salt, Hash, Parameter) sowie die Zahl der
Fehlversuche und den letzten Fehlversuch. Das Klartextpasswort wird
niemals geschrieben; auch Fehlermeldungen enthalten es nicht.

Fehlversuche erhoehen eine wachsende Wartezeit (Backoff) vor dem naechsten
Anmeldeversuch. Fuer deterministische Tests ist die Uhr injizierbar
(``now``-Callback); die Produktion nutzt die Systemzeit in UTC.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jobcockpit.profiles.exceptions import (
    IncorrectPasswordError,
    ProfileError,
    ProfileExistsError,
    ProfileNotFoundError,
    ProfileValidationError,
)
from jobcockpit.profiles.password import (
    KDF_SCRYPT,
    PasswordRecord,
    hash_password,
    validate_password,
    verify_password,
)

#: Dateiname des Registers innerhalb des Profil-Stammordners.
REGISTRY_DB_FILENAME = "registry.db"

#: Backoff: nach n Fehlversuchen gilt eine Wartezeit von
#: BASE * 2**(n-1) Sekunden, gedeckelt auf MAX Sekunden.
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MAX_SECONDS = 900.0

#: Erlaubte Profilnamen: Buchstabe/Ziffer am Anfang, danach Buchstaben
#: (inkl. Umlaute), Ziffern, Leerzeichen, Punkt, Bindestrich, Unterstrich.
#: Das verhindert Pfadtrenner, Steuerzeichen und Windows-reserved Namen.
_PROFILE_NAME_RE = re.compile(r"[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß ._-]{0,63}")
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

#: DDL des Registers; idempotent, enthaelt niemals Passwortklartext.
REGISTRY_DDL = """
CREATE TABLE IF NOT EXISTS app_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    folder TEXT NOT NULL,
    kdf TEXT NOT NULL,
    salt_hex TEXT NOT NULL,
    hash_hex TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    last_failure_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


@dataclass(frozen=True)
class ProfileRecord:
    """Offene Profilzeile ohne jeden Passwortanteil.

    Args:
        id: Primuerschluessel der Registerzeile.
        name: Anzeigename des Profils.
        folder: Ordnername unterhalb des Profil-Stammordners.
        failed_attempts: Zahl der Fehlversuche (zurueckgesetzt bei Erfolg).
        last_failure_at: ISO-Zeitstempel des letzten Fehlversuchs oder None.
        created_at: ISO-Zeitstempel der Anlage.
    """

    id: int
    name: str
    folder: str
    failed_attempts: int
    last_failure_at: str | None
    created_at: str


@dataclass(frozen=True)
class LoginResult:
    """Ergebnis eines Anmeldeversuchs ohne Passwortanteile.

    Args:
        ok: True bei erfolgreicher Anmeldung.
        profile: Die Profilzeile bei erfolgreicher Anmeldung, sonst None.
        message: Dem Nutzer zeigbarer Text (enthalt nie das Passwort).
        retry_after_seconds: Restliche Backoff-Wartezeit; 0.0 ohne Sperre.
    """

    ok: bool
    profile: ProfileRecord | None
    message: str
    retry_after_seconds: float


def validate_profile_name(name: str) -> str:
    """Prueft einen Profilnamen und liefert die normalisierte Form.

    Der Name wird vor der Pruefung nach NFC normalisiert; damit ist die
    zerlegte NFD-Schreibweise (``u`` + Tremapunkt) zulaessig und wird auf
    dieselbe Form wie die vorcomposede Schreibweise gebracht (T27).

    Args:
        name: Der eingegebene Profilname.

    Returns:
        Der Name in NFC-Normalform ohne fuehrende/abschliessende Leerzeichen.

    Raises:
        ProfileValidationError: Wenn der Name leer, zu lang, mit
            Pfadtrennern, mit reservierten Windows-Namen oder ungueltigen
            Zeichen gefuehrt wird.
    """
    cleaned = unicodedata.normalize("NFC", name).strip()
    if not cleaned:
        raise ProfileValidationError("Der Profilname darf nicht leer sein.")
    if not _PROFILE_NAME_RE.fullmatch(cleaned):
        raise ProfileValidationError(
            "Ungueltiger Profilname: erlaubt sind Buchstaben (inkl. Umlaute), "
            "Ziffern, Leerzeichen, Punkt, Bindestrich und Unterstrich; "
            "maximal 64 Zeichen, keine Pfadtrenner."
        )
    if cleaned.endswith((".", " ")):
        raise ProfileValidationError(
            "Der Profilname darf nicht mit Punkt oder Leerzeichen enden."
        )
    if cleaned.upper() in _WINDOWS_RESERVED:
        raise ProfileValidationError(
            f"'{cleaned}' ist ein reservierter Windows-Name und als Profilname "
            "nicht erlaubt."
        )
    return cleaned


def normalize_profile_name(name: str) -> str:
    """Liefert die Vergleichsform eines Profilnamens (T27).

    Windows-Dateisysteme behandeln ``Jürgen`` und ``JÜRGEN`` oder ``Strauß``
    und ``STRAUSS`` als denselben Ordner, waehrend das SQLite-Collate
    ``NOCASE`` nur ASCII-Gross-/Kleinschreibung abbildet. Alle Namens- und
    Ordnervergleiche laufen deshalb ueber diese Normalform.

    Args:
        name: Ein Profil- oder Ordnername in beliebiger Schreibweise.

    Returns:
        Der Name in NFC-normalisierter, casefoldeter Form; damit sind
        ``Jürgen``/``JÜRGEN``, ``Jürgen`` (NFD-Zerlegung)/``Jürgen`` (NFC)
        und ``Strauß``/``STRAUSS`` gleich.
    """
    return unicodedata.normalize("NFC", name).casefold()


def cooldown_seconds(failed_attempts: int) -> float:
    """Liefert die geforderte Wartezeit nach einer Zahl von Fehlversuchen.

    Args:
        failed_attempts: Zahl der bisherigen Fehlversuche (0 bedeutet frei).

    Returns:
        Wartezeit in Sekunden: 0.0 ohne Fehlversuch, sonst
        ``BACKOFF_BASE_SECONDS * 2**(n-1)``, gedeckelt auf
        ``BACKOFF_MAX_SECONDS``.
    """
    if failed_attempts <= 0:
        return 0.0
    return min(
        BACKOFF_BASE_SECONDS * (2.0 ** (failed_attempts - 1)), BACKOFF_MAX_SECONDS
    )


class ProfileRegistry:
    """Register aller Bewerbungsprofile inkl. Anmeldung und Backoff.

    Das Register liegt in ``<profiles_root>/registry.db`` und wird bei
    Bedarf idempotent angelegt. Alle Passwoerter werden mit frischem Salt
    gehasht (``jobcockpit.profiles.password``); verglichen wird mit
    ``hmac.compare_digest``.
    """

    def __init__(
        self,
        profiles_root: Path,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Oeffnet (oder legt an) die Registerdatei.

        Args:
            profiles_root: Stammordner aller Profile (Standard: profiles/).
            now: Uhr fuer Backoff-Berechnungen; Default ist die Systemzeit
                in UTC. Tests injizieren eine schaltbare Uhr.

        Raises:
            ProfileError: Wenn die Registerdatei nicht geoeffnet oder das
                Register nicht angelegt werden kann.
        """
        self._root = Path(profiles_root)
        self._now = now or (lambda: datetime.now(timezone.utc))
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ProfileError(
                f"Profilordner kann nicht angelegt werden: {self._root}",
                details=str(exc),
            ) from exc
        self._db_path = self._root / REGISTRY_DB_FILENAME
        try:
            self._conn = sqlite3.connect(self._db_path)
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute(REGISTRY_DDL)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ProfileError(
                f"Profilregister kann nicht geoeffnet werden: {self._db_path}",
                details=str(exc),
            ) from exc

    @property
    def db_path(self) -> Path:
        """Pfad der Registerdatei."""
        return self._db_path

    def close(self) -> None:
        """Schliesst die Registerverbindung (idempotent)."""
        self._conn.close()

    # ------------------------------------------------------------------
    # Profilverwaltung
    # ------------------------------------------------------------------

    def list_profiles(self) -> list[ProfileRecord]:
        """Liefert alle Profile in alphabetischer Reihenfolge."""
        rows = self._conn.execute(
            "SELECT id, name, folder, kdf, salt_hex, hash_hex, params_json, "
            "failed_attempts, last_failure_at, created_at "
            "FROM app_profiles ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [self._record_from_row(row) for row in rows]

    def get_profile(self, name: str) -> ProfileRecord | None:
        """Liefert die Profilzeile zu einem Namen (case-insensitive) oder None."""
        row = self._conn.execute(
            "SELECT id, name, folder, kdf, salt_hex, hash_hex, params_json, "
            "failed_attempts, last_failure_at, created_at "
            "FROM app_profiles WHERE name = ?",
            (name.strip(),),
        ).fetchone()
        if row is None:
            return None
        return self._record_from_row(row)

    def create_profile(
        self,
        name: str,
        password: str,
        *,
        hash_options: Mapping[str, Any] | None = None,
    ) -> ProfileRecord:
        """Legt ein Profil mit gehashtem Passwort an.

        Args:
            name: Profilname (wird gegen Pfadtrenner und reservierte Namen
                geprueft).
            password: Das Klartextpasswort; es wird ausschliesslich als
                Salt-plus-Hash gespeichert.
            hash_options: Optionaler Durchreich-Puffer fuer
                ``hash_password`` (z. B. ``{"scrypt_n": 4096}`` in Tests);
                Sicherheitsgrenzen gelten unveraendert.

        Returns:
            Die neu angelegte Profilzeile.

        Raises:
            ProfileValidationError: Ungueltiger Name oder zu schwaches
                Passwort.
            ProfileExistsError: Der Name ist bereits vergeben. Die Pruefung
                vergleicht alle vorhandenen Namen in der Normalform
                ``NFC``/``casefold`` (T27), damit Schreibvarianten wie
                ``Jürgen``/``JÜRGEN`` oder ``Strauß``/``STRAUSS`` keinen
                zweiten Zugriff auf denselben Windows-Ordner erhalten.
        """
        cleaned = validate_profile_name(name)
        validate_password(password)
        collisions = self._find_folder_collisions(cleaned, exclude_id=None)
        if collisions:
            raise ProfileExistsError(
                f"Ein Profil namens '{collisions[0].name}' existiert bereits; "
                f"'{cleaned}' waere dieselbe Schreibvariante und wuerde "
                "denselben Ordner nutzen."
            )
        options: Mapping[str, Any] = hash_options or {"kdf": KDF_SCRYPT}
        password_record = hash_password(password, **options)
        try:
            self._conn.execute(
                "INSERT INTO app_profiles "
                "(name, folder, kdf, salt_hex, hash_hex, params_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    cleaned,
                    cleaned,
                    password_record.kdf,
                    password_record.salt_hex,
                    password_record.hash_hex,
                    json.dumps(dict(password_record.params)),
                ),
            )
            self._conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ProfileExistsError(
                f"Ein Profil namens '{cleaned}' existiert bereits."
            ) from exc
        except sqlite3.Error as exc:
            raise ProfileError(
                f"Profil '{cleaned}' konnte nicht angelegt werden.",
                details=str(exc),
            ) from exc
        created = self.get_profile(cleaned)
        assert created is not None  # direkt eingefuegt; Zeile existiert
        return created

    def change_password(
        self,
        name: str,
        old_password: str,
        new_password: str,
        *,
        hash_options: Mapping[str, Any] | None = None,
    ) -> ProfileRecord:
        """Setzt das Passwort eines Profils (altes Passwort noetig).

        Args:
            name: Profilname.
            old_password: Das bisherige Passwort; ohne Uebereinstimmung
                wird nichts geaendert.
            new_password: Das neue Passwort (mindestens 10 Zeichen); es
                wird mit frischem Salt neu gehasht.
            hash_options: Optionaler Durchreich-Puffer fuer
                ``hash_password`` (siehe ``create_profile``).

        Returns:
            Die aktualisierte Profilzeile.

        Raises:
            ProfileNotFoundError: Das Profil existiert nicht.
            ProfileValidationError: Das neue Passwort ist zu schwach.
            IncorrectPasswordError: Das alte Passwort passt nicht; der
                Fehlversuch-Zaehler des Anmelde-Backoffs wird dabei nicht
                erhoeht.
        """
        validate_password(new_password)
        row = self._fetch_full_row(name)
        if row is None:
            raise ProfileNotFoundError(f"Profil '{name.strip()}' existiert nicht.")
        if not verify_password(old_password, self._password_record_from_row(row)):
            raise IncorrectPasswordError(
                "Das alte Passwort ist nicht korrekt. Das Passwort wurde "
                "nicht geaendert."
            )
        options: Mapping[str, Any] = hash_options or {"kdf": KDF_SCRYPT}
        password_record = hash_password(new_password, **options)
        try:
            self._conn.execute(
                "UPDATE app_profiles SET kdf = ?, salt_hex = ?, hash_hex = ?, "
                "params_json = ?, failed_attempts = 0, last_failure_at = NULL, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (
                    password_record.kdf,
                    password_record.salt_hex,
                    password_record.hash_hex,
                    json.dumps(dict(password_record.params)),
                    int(row[0]),
                ),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ProfileError(
                f"Passwort von Profil '{name.strip()}' konnte nicht geaendert "
                "werden.",
                details=str(exc),
            ) from exc
        updated = self.get_profile(name)
        assert updated is not None
        return updated

    def delete_profile(self, name: str) -> None:
        """Entfernt die Registerzeile eines Profils (nicht den Ordner).

        Args:
            name: Profilname.

        Raises:
            ProfileNotFoundError: Das Profil existiert nicht.
            ProfileError: Das Loeschen schlug fehl.
        """
        row = self._fetch_full_row(name)
        if row is None:
            raise ProfileNotFoundError(f"Profil '{name.strip()}' existiert nicht.")
        try:
            self._conn.execute("DELETE FROM app_profiles WHERE id = ?", (int(row[0]),))
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ProfileError(
                f"Profil '{name.strip()}' konnte nicht entfernt werden.",
                details=str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # Anmeldung mit Backoff
    # ------------------------------------------------------------------

    def verify_login(self, name: str, password: str) -> LoginResult:
        """Prueft eine Anmeldung und verwaltet Fehlversuche mit Backoff.

        Args:
            name: Profilname.
            password: Das eingegebene Klartextpasswort (wird nicht
                gespeichert und erscheint in keiner Meldung).

        Returns:
            Ein ``LoginResult``. Bei Erfolg ist der Fehlversuch-Zaehler
            zurueckgesetzt; bei Misserfolg waechst die Wartezeit
            (``cooldown_seconds``).
        """
        cleaned = name.strip()
        row = self._fetch_full_row(cleaned)
        if row is None:
            return LoginResult(
                ok=False,
                profile=None,
                message="Profil oder Passwort ist falsch.",
                retry_after_seconds=0.0,
            )
        record = self._record_from_row(row)
        blocked_for = self._remaining_cooldown(record)
        if blocked_for > 0.0:
            wait_label = int(-(-blocked_for // 1))
            return LoginResult(
                ok=False,
                profile=None,
                message=(
                    f"Zu viele Fehlversuche. Bitte {wait_label} Sekunden "
                    "warten und erneut versuchen."
                ),
                retry_after_seconds=blocked_for,
            )
        password_record = self._password_record_from_row(row)
        if verify_password(password, password_record):
            self._reset_failures(int(row[0]))
            success = self.get_profile(cleaned)
            return LoginResult(
                ok=True,
                profile=success,
                message=f"Willkommen zurueck, {record.name}.",
                retry_after_seconds=0.0,
            )
        self._register_failure(int(row[0]))
        updated = self.get_profile(cleaned)
        wait_after = cooldown_seconds(
            updated.failed_attempts if updated else record.failed_attempts + 1
        )
        return LoginResult(
            ok=False,
            profile=None,
            message="Profil oder Passwort ist falsch.",
            retry_after_seconds=wait_after,
        )

    def _remaining_cooldown(self, record: ProfileRecord) -> float:
        """Berechnet die verbleibende Backoff-Zeit einer Profilzeile.

        Args:
            record: Die Profilzeile mit Zaehler und letztem Fehlversuch.

        Returns:
            Verbleibende Wartezeit in Sekunden; 0.0 wenn frei.
        """
        required = cooldown_seconds(record.failed_attempts)
        if required <= 0.0 or record.last_failure_at is None:
            return 0.0
        try:
            last = datetime.fromisoformat(record.last_failure_at)
        except ValueError:
            return 0.0
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        elapsed = (self._now() - last).total_seconds()
        return max(0.0, required - elapsed)

    def _register_failure(self, profile_id: int) -> None:
        """Erhoeht den Fehlversuch-Zaehler und setzt die Backoff-Zeit.

        Args:
            profile_id: Primuerschluessel der Profilzeile.

        Raises:
            ProfileError: Bei SQL-Fehlern beim Aktualisieren.
        """
        try:
            self._conn.execute(
                "UPDATE app_profiles SET failed_attempts = failed_attempts + 1, "
                "last_failure_at = ? WHERE id = ?",
                (self._now().isoformat(), profile_id),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ProfileError(
                "Fehlversuch konnte nicht gespeichert werden.", details=str(exc)
            ) from exc

    def _reset_failures(self, profile_id: int) -> None:
        """Setzt den Fehlversuch-Zaehler nach erfolgreicher Anmeldung.

        Args:
            profile_id: Primuerschluessel der Profilzeile.

        Raises:
            ProfileError: Bei SQL-Fehlern beim Aktualisieren.
        """
        try:
            self._conn.execute(
                "UPDATE app_profiles SET failed_attempts = 0, "
                "last_failure_at = NULL WHERE id = ?",
                (profile_id,),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ProfileError(
                "Anmeldung konnte nicht abgeschlossen werden.", details=str(exc)
            ) from exc

    # ------------------------------------------------------------------
    # interne Helfer
    # ------------------------------------------------------------------

    def _fetch_full_row(self, name: str) -> tuple[Any, ...] | None:
        """Holt die komplette Zeile inkl. Hashfelder fuer einen Namen."""
        row: tuple[Any, ...] | None = self._conn.execute(
            "SELECT id, name, folder, kdf, salt_hex, hash_hex, params_json, "
            "failed_attempts, last_failure_at, created_at "
            "FROM app_profiles WHERE name = ?",
            (name.strip(),),
        ).fetchone()
        return row

    def _find_folder_collisions(
        self, folder: str, exclude_id: int | None
    ) -> list[ProfileRecord]:
        """Findet alle Profile, deren Ordner mit ``folder`` kollidiert (T27).

        Der Vergleich laeuft ueber alle Zeilen in der Normalform
        ``NFC``/``casefold``, weil Windows-Ordner so behandelt werden und
        das SQLite-Collate ``NOCASE`` Umlaute und ``ß``/``SS`` nicht
        abbildet.

        Args:
            folder: Der zu pruefende Ordnername.
            exclude_id: Id eines Profils, das bei der Suche ignoriert wird
                (z. B. das Profil selbst); None prueft gegen alle.

        Returns:
            Alle anderen Profile mit demselben normalisierten Ordnernamen;
                leer bei keiner Kollision.
        """
        wanted = normalize_profile_name(folder)
        collisions: list[ProfileRecord] = []
        for record in self.list_profiles():
            if exclude_id is not None and record.id == exclude_id:
                continue
            if normalize_profile_name(record.folder) == wanted:
                collisions.append(record)
        return collisions

    def folder_collisions(self, name: str) -> list[ProfileRecord]:
        """Andere Profile, die denselben Windows-Ordner wie ``name`` nutzen.

        Args:
            name: Name des zu pruefenden Profils.

        Returns:
            Alle Profile mit demselben normalisierten Ordnernamen ausser dem
            Profil selbst; leer, wenn der Ordner eindeutig ist (T27).
        """
        record = self.get_profile(name)
        if record is None:
            return []
        return self._find_folder_collisions(record.folder, record.id)

    @staticmethod
    def _record_from_row(row: tuple[Any, ...]) -> ProfileRecord:
        """Baut die offene Profilzeile aus einer Registerzeile."""
        return ProfileRecord(
            id=int(row[0]),
            name=str(row[1]),
            folder=str(row[2]),
            failed_attempts=int(row[7]),
            last_failure_at=str(row[8]) if row[8] is not None else None,
            created_at=str(row[9]),
        )

    @staticmethod
    def _password_record_from_row(row: tuple[Any, ...]) -> PasswordRecord:
        """Rekonstruiert den Passwortnachweis aus einer Registerzeile."""
        try:
            params = json.loads(str(row[6]))
        except json.JSONDecodeError as exc:
            raise ProfileError(
                "Gespeicherte Passwort-Parameter sind beschaedigt.",
                details=str(exc),
            ) from exc
        if not isinstance(params, dict):
            raise ProfileError("Gespeicherte Passwort-Parameter sind ungueltig.")
        typed_params = {str(key): int(value) for key, value in params.items()}
        return PasswordRecord(
            kdf=str(row[3]),
            salt_hex=str(row[4]),
            hash_hex=str(row[5]),
            params=typed_params,
        )
