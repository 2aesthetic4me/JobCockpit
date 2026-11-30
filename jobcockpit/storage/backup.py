"""Sicherung einer Profildatenbank vor der Schema-Migration (T42).

Eine Profil-DB kann aelter sein als das aktuelle Schema. Vor dem ersten
Umzug muss sie deshalb unveraendert kopiert werden, damit ein fehlgeschla-
gener Umzug den Bestand nicht zerstoert. Die Entscheidung faellt allein
aufgrund des realen Zustands der Datenbank:

* eine frische, noch leere Datenbank bekommt kein Backup,
* eine Datenbank, die ``inspect_schema`` erfuellt und deren Versionsmarke
  bereits ``SCHEMA_VERSION`` ist, bekommt kein Backup,
* alles andere (Versionsmarke zu alt, fehlende Tabellen oder Spalten)
  bekommt genau ein Backup vor der Migration.

Die Kopie nutzt die SQLite-Backup-API (``sqlite3.Connection.backup``) und
nicht ``shutil.copy``, weil sie auch bei aktiver Verbindung einen
konsistenten Stand liefert. Dateiname:
``jobcockpit.db.bak_JJJJMMTT_HHMMSS``. Es werden hoechstens
``MAX_BACKUPS`` Sicherungen je Datenbank behalten; die aeltesten kommen weg.

Tests verwenden ausschliesslich temporare Datenbankdateien, niemals die
produktive Datenbank ``data/jobcockpit.db``.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from jobcockpit.storage.exceptions import SchemaError
from jobcockpit.storage.migrations import get_schema_version
from jobcockpit.storage.schema import SCHEMA_VERSION, inspect_schema

#: Trenner zwischen Datenbankdateiname und Zeitstempel einer Sicherung.
BACKUP_INFIX = ".bak_"

#: Hoechstens behalten Sicherungen je Datenbankdatei.
MAX_BACKUPS = 5

#: Format des Zeitstempels im Sicherungsnamen (JJJJMMTT_HHMMSS).
BACKUP_TIME_FORMAT = "%Y%m%d_%H%M%S"


def backup_glob_pattern(db_path: Path) -> str:
    """Liefert das Glob-Muster aller Sicherungen dieser Datenbank.

    Args:
        db_path: Pfad zur Datenbankdatei, deren Sicherungen gesucht werden.

    Returns:
        Glob-Muster relativ zum Ordner von ``db_path``, z. B.
        ``jobcockpit.db.bak_*``.
    """
    return f"{Path(db_path).name}{BACKUP_INFIX}*"


def is_fresh_database(conn: sqlite3.Connection) -> bool:
    """Erkennt eine noch leere Datenbank ohne jede Nutz-Tabelle.

    Eine solche Datenbank entsteht beim ersten Login eines neuen Profils.
    Sie enthaelt nichts, was man sichern koennte, und wird von
    ``upgrade_to_current_schema`` ohnehin vollstaendig aufgebaut.

    Args:
        conn: Aktive SQLite-Verbindung.

    Returns:
        True, wenn ausser SQLite-internen Objekten nichts existiert.

    Raises:
        sqlite3.Error: Wenn die Verbindung nicht lesbar ist (z. B. keine
            SQLite-Datei). Der Aufrufer behandelt das wie einen Schemafehler.
    """
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()
    return row is None or int(row[0]) == 0


def schema_needs_backup(conn: sqlite3.Connection) -> bool:
    """Entscheidet anhand des echten Zustands, ob vorher zu sichern ist.

    Sicherungspflicht besteht, wenn die Datenbank Strukturobjekte der
    aktuellen Stufe vermisst (``inspect_schema``) oder ihre Versionsmarke
    unter ``SCHEMA_VERSION`` liegt. Eine frische Datenbank ist nie
    sicherungspflichtig.

    Args:
        conn: Aktive SQLite-Verbindung auf einer bestehenden Datenbank.

    Returns:
        True fuer eine veraltete oder unvollstaendige Datenbank, sonst False.

    Raises:
        sqlite3.Error: Wenn die Datenbank nicht lesbar ist. Bewusst nicht
            geschluckt: eine unlesbare Datei ist kein Sicherungsfall, sondern
            ein Fehler, den der Aufrufer melden soll.
    """
    if is_fresh_database(conn):
        return False
    try:
        inspect_schema(conn)
    except SchemaError:
        return True
    return get_schema_version(conn) < SCHEMA_VERSION


def _unique_backup_target(db_path: Path, stamp: str) -> Path:
    """Berechnet einen freien Sicherungspfad fuer denselben Sekundenwert.

    Args:
        db_path: Pfad zur Datenbankdatei.
        stamp: Formatierter Zeitstempel ``JJJJMMTT_HHMMSS``.

    Returns:
        Freier Pfad im Ordner von ``db_path``; bei Kollision mit
        ``_2``, ``_3`` ... ergaenzt.
    """
    name = Path(db_path).name
    candidate = Path(db_path).with_name(f"{name}{BACKUP_INFIX}{stamp}")
    counter = 2
    while candidate.exists():
        candidate = Path(db_path).with_name(f"{name}{BACKUP_INFIX}{stamp}_{counter}")
        counter += 1
    return candidate


def backup_database(
    conn: sqlite3.Connection,
    db_path: Path,
    timestamp: datetime | None = None,
) -> Path:
    """Kopiert die Datenbank vor der Migration in eine Sicherungsdatei.

    Args:
        conn: Aktive Verbindung auf genau dieser Datenbank; der Kopierstand
            ist der Stand vor jedem Migrationsschritt.
        db_path: Pfad zur Datenbankdatei.
        timestamp: Zeitstempel fuer den Dateinamen; Standard ist die aktuelle
            lokale Zeit. Tests setzen ihn, um deterministische Namen zu erhalten.

    Returns:
        Pfad der neu angelegten Sicherungsdatei.

    Raises:
        sqlite3.Error: Wenn die SQLite-Backup-API scheitert.
        OSError: Wenn der Zielordner nicht beschrieben werden kann.
    """
    stamp = (timestamp or datetime.now()).strftime(BACKUP_TIME_FORMAT)
    target = _unique_backup_target(Path(db_path), stamp)
    target_conn = sqlite3.connect(target)
    try:
        # Die Backup-API uebertraegt den committeten Stand, bei WAL inklusive der
        # darin gespeicherten Aenderungen, ohne die Quell-DB zu sperren.
        conn.backup(target_conn)
    except BaseException:
        # Ein unvollstaendiges Backup waere gefaehrlicher als keines.
        target_conn.close()
        target.unlink(missing_ok=True)
        raise
    target_conn.close()
    rotate_backups(Path(db_path))
    return target


def rotate_backups(db_path: Path, keep: int = MAX_BACKUPS) -> list[Path]:
    """Begrenzt die Zahl der Sicherungen und loescht die aeltesten.

    Die Namen tragen einen sortierfaehigen Zeitstempel, deshalb entspricht
    die Namenssortierung der zeitlichen Reihenfolge.

    Args:
        db_path: Pfad zur Datenbankdatei, deren Sicherungen geprueft werden.
        keep: Anzahl zu behaltender, neuester Sicherungen.

    Returns:
        Liste der geloeschten Sicherungspfade, aelteste zuerst.

    Raises:
        ValueError: Wenn ``keep`` negativ ist.
        OSError: Wenn eine Sicherungsdatei nicht geloescht werden kann.
    """
    if keep < 0:
        raise ValueError(f"keep darf nicht negativ sein: {keep}")
    db_path = Path(db_path)
    backups = sorted(db_path.parent.glob(backup_glob_pattern(db_path)))
    excess = len(backups) - keep
    if excess <= 0:
        return []
    removed: list[Path] = []
    for stale in backups[:excess]:
        stale.unlink()
        removed.append(stale)
    return removed


def backup_before_schema_upgrade(
    conn: sqlite3.Connection,
    db_path: Path,
    timestamp: datetime | None = None,
) -> Path | None:
    """Sichert eine veraltete Datenbank, bevor sie migriert wird.

    Der Aufruf ist der einzige Punkt, an dem Profildatenbanken vor einer
    Schema-Migration kopiert werden. Frische und aktuelle Datenbanken
    bleiben unangetastet.

    Args:
        conn: Aktive Verbindung auf der Profildatenbank vor der Migration.
        db_path: Pfad zur Profildatenbank.
        timestamp: Optionaler Zeitstempel fuer deterministische Namen.

    Returns:
        Pfad der angelegten Sicherung oder ``None``, wenn keine noetig war.

    Raises:
        sqlite3.Error: Wenn die Datenbank nicht lesbar oder die Kopie
            fehlgeschlagen ist.
    """
    if not schema_needs_backup(conn):
        return None
    return backup_database(conn, db_path, timestamp)
