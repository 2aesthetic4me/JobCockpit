"""Getrennte Profilordner mit eigener SQLite und Kopie-Migration (T09).

Jedes Bewerbungsprofil erhaelt den Ordner ``profiles/<name>/`` mit
eigener Datenbank ``jobcockpit.db``, ``settings.json`` sowie den
Unterordnern ``documents/``, ``tokens/`` und ``application_packs/``.

Die Migration des Altbestands **kopiert** ``data/jobcockpit.db`` (oder
eine andere Quelldatei) in den Profilordner und migriert nur die Kopie.
Die Quelldatei wird dabei nie geoeffnet, verschoben oder veraendert.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from jobcockpit.profiles.exceptions import ProfileError
from jobcockpit.storage.backup import backup_before_schema_upgrade
from jobcockpit.storage.exceptions import SchemaError
from jobcockpit.storage.migrations import upgrade_to_current_schema

#: Dateiname der Profil-Datenbank im Profilordner.
PROFILE_DB_FILENAME = "jobcockpit.db"

#: Dateiname der Profileinstellungen.
SETTINGS_FILENAME = "settings.json"

#: Unterordner jedes Profilordners.
PROFILE_SUBDIRS: tuple[str, ...] = ("documents", "tokens", "application_packs")


@dataclass(frozen=True)
class ProfileWorkspace:
    """Pfade eines Profilordners; alle Pfade sind absolut.

    Args:
        name: Profilname (identisch mit dem Ordnernamen).
        root: Profilordner ``profiles/<name>/``.
        db_path: Eigene SQLite-Datenbank des Profils.
        pack_root: Zielwurzel fuer Bewerbungsordner des Profils.
        settings_path: JSON-Datei mit Profileinstellungen.
        documents_dir: Ablage fuer Dokumente des Profils.
        tokens_dir: Ablage fuer Token/Client-Dateien des Profils.
    """

    name: str
    root: Path
    db_path: Path
    pack_root: Path
    settings_path: Path
    documents_dir: Path
    tokens_dir: Path


def workspace_for(profiles_root: Path, name: str) -> ProfileWorkspace:
    """Berechnet die Pfade eines Profilordners ohne ihn anzulegen.

    Args:
        profiles_root: Stammordner aller Profile (Standard: profiles/).
        name: Profilname (Ordnername).

    Returns:
        Die ``ProfileWorkspace``-Pfade des Profils.
    """
    root = Path(profiles_root) / name
    return ProfileWorkspace(
        name=name,
        root=root,
        db_path=root / PROFILE_DB_FILENAME,
        pack_root=root / "application_packs",
        settings_path=root / SETTINGS_FILENAME,
        documents_dir=root / "documents",
        tokens_dir=root / "tokens",
    )


def create_workspace(
    profiles_root: Path,
    name: str,
    *,
    legacy_source: Path | None = None,
) -> ProfileWorkspace:
    """Legt den Profilordner an und stellt seine aktuelle Datenbank bereit.

    Der Aufruf ist idempotent: Bestehende Ordner, Einstellungen und
    Datenbanken werden bestaetigt, nie ueberschrieben.

    Args:
        profiles_root: Stammordner aller Profile.
        name: Profilname (Ordnername, bereits validiert, siehe
            ``jobcockpit.profiles.registry.validate_profile_name``).
        legacy_source: Optionaler Pfad zur Alt-Datenbank
            (z. B. data/jobcockpit.db). Wird gesetzt, wird die Datei
            **kopiert** und die Kopie migriert; die Quelle bleibt
            unveraendert.

    Returns:
        Die Pfade des Profilordners.

    Raises:
        ProfileError: Ordner/Dateien konnten nicht angelegt werden oder
            die Kopie-Migration ist fehlgeschlagen.
    """
    workspace = workspace_for(profiles_root, name)
    try:
        workspace.root.mkdir(parents=True, exist_ok=True)
        for sub in PROFILE_SUBDIRS:
            (workspace.root / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProfileError(
            f"Profilordner kann nicht angelegt werden: {workspace.root}",
            details=str(exc),
        ) from exc
    if not workspace.settings_path.exists():
        _write_default_settings(workspace, name)
    if legacy_source is not None and not workspace.db_path.exists():
        migrate_legacy_database(legacy_source, workspace.db_path)
    _init_profile_database(workspace.db_path)
    return workspace


def delete_workspace(profiles_root: Path, name: str) -> bool:
    """Entfernt den Profilordner inkl. seiner Datenbank und Dokumente.

    Der Ordner muss direkt unter ``profiles_root`` liegen und heissen wie
    das Profil; alles andere wird als Fehler abgewiesen, damit kein
    beliebiger Pfad geloescht werden kann.

    Args:
        profiles_root: Stammordner aller Profile.
        name: Profilname (Ordnername).

    Returns:
        True wenn ein Ordner geloescht wurde, False wenn es ihn nicht gab.

    Raises:
        ProfileError: Der Pfad liegt ausserhalb des Profil-Stammordners oder
            der Ordner konnte nicht vollstaendig entfernt werden.
    """
    root = Path(profiles_root)
    workspace = workspace_for(root, name)
    try:
        parent = root.resolve()
        target = workspace.root.resolve()
    except OSError as exc:
        raise ProfileError(
            f"Profilordner '{name}' kann nicht sicher aufgeloescht werden.",
            details=str(exc),
        ) from exc
    if target.parent != parent or target == parent:
        raise ProfileError(
            f"Profilordner '{name}' liegt ausserhalb des Profil-Ordners "
            f"{root} und wird nicht geloescht."
        )
    if not target.exists():
        return False
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise ProfileError(
            f"Profilordner '{name}' konnte nicht geloescht werden.",
            details=str(exc),
        ) from exc
    return True


def migrate_legacy_database(source: Path, dest: Path) -> None:
    """Kopiert eine Alt-Datenbank und migriert ausschliesslich die Kopie.

    Die Quelldatei wird nie geoeffnet, verschoben oder veraendert; es
    werden nur ihre Bytes kopiert. Die Kopie wird auf das aktuelle Schema
    gebracht (siehe jobcockpit.storage.migrations.upgrade_to_current_schema).

    Args:
        source: Pfad zur Alt-Datenbank (z. B. data/jobcockpit.db).
        dest: Zielpfad im Profilordner; darf noch nicht existieren.

    Raises:
        ProfileError: Quelle fehlt, Ziel existiert bereits (nie
            ueberschreiben) oder die Migration der Kopie schlaegt fehl.
    """
    source = Path(source)
    dest = Path(dest)
    if not source.is_file():
        raise ProfileError(
            f"Alt-Datenbank nicht gefunden: {source}",
            details="Ohne Alt-Bestand wird das Profil mit leerer Datenbank "
            "angelegt.",
        )
    if dest.exists():
        raise ProfileError(
            f"Zieldatenbank existiert bereits: {dest}",
            details="Vorhandene Profildatenbanken werden nie ueberschrieben.",
        )
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    except OSError as exc:
        raise ProfileError(
            f"Alt-Datenbank konnte nicht kopiert werden: {source} -> {dest}",
            details=str(exc),
        ) from exc
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(dest)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        upgrade_to_current_schema(conn)
    except (sqlite3.Error, SchemaError) as exc:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise ProfileError(
            f"Kopie der Alt-Datenbank konnte nicht migriert werden: {dest}",
            details=str(exc),
        ) from exc
    finally:
        if conn is not None:
            conn.close()


def _write_default_settings(workspace: ProfileWorkspace, name: str) -> None:
    """Schreibt die Standard-Settings-Datei, falls sie fehlt.

    Args:
        workspace: Pfade des Profilordners.
        name: Profilname fuer den Einstellungen-Eintrag.

    Raises:
        ProfileError: Die Datei konnte nicht geschrieben werden.
    """
    payload = {
        "profile": name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "llm": {"enabled": False},
        "gmail": {"enabled": False},
    }
    try:
        workspace.settings_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        raise ProfileError(
            f"Profileinstellungen konnten nicht geschrieben werden: "
            f"{workspace.settings_path}",
            details=str(exc),
        ) from exc


def _init_profile_database(db_path: Path) -> None:
    """Stellt das aktuelle Schema der Profildatenbank sicher (idempotent).

    Laeuft bei jedem Login die vollstaendige, idempotente Migrationskette
    (siehe jobcockpit.storage.migrations.upgrade_to_current_schema), damit
    auch vor einer Schema-Erweiterung angelegte Profile die neuen Spalten
    erhalten. Der Seed ist create-only; vom Nutzer geaenderte URLs und
    Typen bleiben dauerhaft erhalten.

    Vor dem Umzug sichert jobcockpit.storage.backup eine veraltete oder
    unvollstaendige Datenbank genau einmal im Profilordner. Frische und
    aktuelle Datenbanken bekommen kein Backup.

    Args:
        db_path: Pfad zur Profildatenbank (frisch oder kopierte Migration).

    Raises:
        ProfileError: Die Datenbank konnte nicht geoeffnet oder das Schema
            nicht hergestelt werden.
    """
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        # Bestandsprofile koennen aelter als das aktuelle Schema sein; ihre
        # Migrationskette bekommt vorher eine Sicherung im Profilordner.
        backup_before_schema_upgrade(conn, db_path)
        upgrade_to_current_schema(conn)
    except (sqlite3.Error, SchemaError) as exc:
        raise ProfileError(
            f"Profildatenbank ist nicht bereit: {db_path}", details=str(exc)
        ) from exc
    finally:
        if conn is not None:
            conn.close()
