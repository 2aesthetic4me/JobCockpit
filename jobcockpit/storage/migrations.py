"""Verlustfreie Migrationen des Speicherschemas (V2 -> ... -> V12 -> V13).

V3 erweitert die bestehende Tabelle job_sources um sechs Spalten
(Pause pro Host, Herkunft, Freigabestatus, Trefferstatistik gemäss
tasks/PHASE2.md). Bestehende Zeilen bleiben unveraendert erhalten; die
neuen Spalten werden mit SQLite-Defaults gefüllt. Ein Tabellen-Neubau
über create_schema erfasst frische Datenbanken, dieses Modul erfasst
bestehende V2-Datenbanken (z. B. data/jobcockpit.db nach init_db.py).

V4 ergaenzt die Tabelle seen_jobs (Liste bereits gesehener Stellen,
tasks/PHASE2.md Excel-Import). migrate_seen_jobs_to_v4 legt sie
idempotent an, ohne bestehende Daten zu veraendern.

V5 ergaenzt die Tabelle search_profiles (persistente Suchprofile,
tasks/PHASE2.md Suchprofile). migrate_search_profiles_to_v5 legt sie
idempotent an, ohne bestehende Daten zu veraendern.

V6 ergaenzt die Tabelle job_details (aufbereitetes Stellendetail je
Bewerbung, tasks/PHASE3.md T12). migrate_job_details_to_v6 legt sie
idempotent an, ohne bestehende Daten zu veraendern.

V7 ergaenzt die Tabellen mail_feedback und mail_state sowie die Spalte
status_history.source (Gmail-Rueckmeldungen, tasks/PHASE3.md T13).
migrate_mail_feedback_to_v7 ergaenzt sie idempotent.

V8 ergaenzt die Tabelle events (Kalender-Termine, tasks/PHASE3.md T14).
migrate_events_to_v8 legt sie idempotent an, ohne bestehende Daten zu
veraendern.

V9 korrigiert nur Daten: Die drei Seed-Quellen mit den unbekannten Typen
'academictransfer', 'jobbnorge' und 'euraxess' erhalten den bekannten
Quellentyp 'manuell' (tasks/PHASE2.md, T33). Vom Nutzer gepflegte Typen
und URLs bleiben unveraendert.

V10 ergaenzt die Spalte job_sources.endpoint: die technische Abfrage-URL
einer API- oder Feed-Quelle (tasks/PHASE2.md, T34). base_url bleibt die
lesbare Karriereseite. migrate_source_endpoints_to_v10 ergaenzt die Spalte
idempotent per ALTER TABLE; bestehende Zeilen behalten endpoint NULL.

V11 fuehrt den Status 'FOUND' (Neu gefunden, Sortierplatz 15) ein: Crawl-
Treffer werden nach jedem Quellenlauf dauerhaft als Bewerbungen uebernommen
(tasks/PHASE2.md, T35). migrate_status_found_to_v11 schreibt die Statuszeile
idempotent per UPSERT; es aendert keine Tabellenstruktur.

V12 ergaenzt die Spalten job_sources.kategorie, .hinweis,
.search_url_template und .last_opened_at: Kategorie und Hinweis kommen aus
dem Quellenkatalog quellen/katalog.json, die Such-URL-Vorlage mit Platzhalter
{q} dient der manuellen Linkliste (tasks/PHASE2.md, T36).
migrate_source_catalog_fields_to_v12 ergaenzt die Spalten idempotent per
ALTER TABLE; bestehende Zeilen behalten NULL.

V13 ergaenzt die Spalten llm_runs.input_tokens und .output_tokens: Jede
LLM-Ausfahrt aus den Profileinstellungen (Fit-Analyse, Mail-Klassifikation)
zaehlt Token geschaetzt und schreibt sie in die Laufabrechnung
(tasks/PHASE3.md, T50). migrate_llm_run_tokens_to_v13 ergaenzt die Spalten
idempotent per ALTER TABLE; bestehende Laufzeilen behalten NULL.

Alle Funktionen arbeiten auf jeder SQLite-Verbindung, committen selbst
und werfen sqlite3.Error bei SQL-Problemen. Tests verwenden ausschliesslich
temporäre Datenbankdateien, niemals die produktive Datenbank.

Die Versionsmarke ist Sache der Kette: Keine ``migrate_*_to_v<N>``-Funktion
und kein Seed schreibt ``schema_meta.schema_version``. Sie faellt erst am Ende
von upgrade_to_current_schema, nachdem inspect_schema das Ergebnis bestaetigt
hat. Eine zu alte oder unvollstaendige Datenbank bleibt dadurch erkennbar und
wird vor dem naechsten Umzug gesichert (jobcockpit.storage.backup).

Eine einzige Kette: upgrade_to_current_schema ist der verbindliche
Einstiegspunkt fuer jede Datenbank (data/jobcockpit.db ueber init_db.py und
jede Profildatenbank ueber jobcockpit.profiles.workspace). Neue Migrationen
werden nur dort ergaenzt; init_db.py und workspace.py halten keine eigenen
Migrationsketten. Ein Introspektionstest
(tests/test_storage_migrations.py) erzwingt das, weil eine vergessene
V13-Migration sonst beim Login bestehender Profile scheitert.
"""
from __future__ import annotations

import sqlite3

from jobcockpit.domain.models import KNOWN_SOURCE_TYPES
from jobcockpit.storage.schema import (
    DEFAULT_JOB_SOURCES,
    SCHEMA_VERSION,
    STATUSES,
    TERMINAL_STATUS_CODES,
    create_schema,
    create_triggers,
    inspect_schema,
    seed_reference_data,
    set_schema_version,
)

#: Handlungsanweisung fuer Nutzermeldungen, wenn eine Datenbank ein Schema-
#: Upgrade braucht (T43). Sie ersetzt den Hinweis auf ``init_db.py``: dieses
#: Skript bearbeitet ausschliesslich ``data/jobcockpit.db``, niemals die
#: Profildatenbanken. Der Weg fuer ein Profil ist der Login, weil dort
#: upgrade_to_current_schema laeuft und vorher eine Sicherung anlegt.
SCHEMA_UPGRADE_HINT: str = (
    "Bitte abmelden und neu anmelden: die Migration der Profildatenbank "
    "laeuft beim Login. Das Backup liegt im Profilordner "
    "(jobcockpit.db.bak_JJJJMMTT_HHMMSS)."
)

#: Neue V3-Spalten von job_sources als (Spaltenname, DDL-Fragment).
#: Die Reihenfolge ist die Reihenfolge der ALTER-TABLE-Schritte.
JOB_SOURCES_V3_COLUMNS: tuple[tuple[str, str], ...] = (
    (
        "request_pause_seconds",
        "REAL NOT NULL DEFAULT 3.0 CHECK (request_pause_seconds >= 2.0)",
    ),
    (
        "origin",
        "TEXT NOT NULL DEFAULT 'nutzer' CHECK (origin IN ('nutzer', 'vorschlag'))",
    ),
    (
        "approval_status",
        "TEXT NOT NULL DEFAULT 'freigegeben' CHECK (approval_status IN "
        "('vorgeschlagen', 'freigegeben', 'abgelehnt'))",
    ),
    ("found_total", "INTEGER NOT NULL DEFAULT 0"),
    ("new_total", "INTEGER NOT NULL DEFAULT 0"),
    ("interesting_total", "INTEGER NOT NULL DEFAULT 0"),
)


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Liest die gespeicherte Schema-Version aus schema_meta.

    Args:
        conn: Aktive SQLite-Verbindung.

    Returns:
        Die gespeicherte Version als Integer; 0, wenn schema_meta noch
        nicht existiert oder keinen Versionseintrag hat.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    if not _table_exists(conn, "schema_meta"):
        return 0
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        return 0
    return int(str(row[0]))


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Prueft, ob eine Nicht-Systemtabelle existiert.

    Args:
        conn: Aktive SQLite-Verbindung.
        table_name: Name der Tabelle.

    Returns:
        True, wenn die Tabelle existiert.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _column_names(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Liefert die Spaltennamen einer bestehenden Tabelle.

    Args:
        conn: Aktive SQLite-Verbindung.
        table_name: Name der Tabelle.

    Returns:
        Menge der Spaltennamen.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table_name}")')}


def migrate_job_sources_to_v3(conn: sqlite3.Connection) -> bool:
    """Ergaenzt fehlende V3-Spalten in job_sources ohne Datenverlust.

    Der Aufruf ist idempotent: Bereits vorhandene Spalten werden
    uebersprungen. Existiert die Tabelle noch nicht (frische Datenbank),
    tut diese Funktion nichts; create_schema legt dann die komplette
    V3-Struktur an. Die Funktion setzt die Versionsmarke
    ``schema_meta.schema_version`` nicht; das uebernimmt ausschliesslich
    ``upgrade_to_current_schema`` nach bestandenem ``inspect_schema``.

    Args:
        conn: Aktive SQLite-Verbindung auf einer V2- oder V3-Datenbank.

    Returns:
        True, wenn mindestens eine Spalte ergaenzt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn ein ALTER TABLE fehlschlaegt. Bestehende Zeilen
            bleiben in diesem Fall unveraendert, da die Transaktion nicht
            committet wird.
    """
    if not _table_exists(conn, "job_sources"):
        return False

    present = _column_names(conn, "job_sources")
    added = 0
    for column_name, ddl_fragment in JOB_SOURCES_V3_COLUMNS:
        if column_name in present:
            continue
        conn.execute(
            f"ALTER TABLE job_sources ADD COLUMN {column_name} {ddl_fragment}"
        )
        added += 1

    if added:
        conn.commit()
    return added > 0


#: DDL der V4-Tabelle seen_jobs samt Indizes; identisch zu create_schema.
SEEN_JOBS_V4_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS seen_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        match_key TEXT NOT NULL UNIQUE COLLATE NOCASE,
        company_name TEXT NOT NULL,
        title TEXT NOT NULL,
        location TEXT,
        url TEXT,
        source TEXT,
        fit_class TEXT,
        disposition TEXT,
        note TEXT,
        first_seen TEXT,
        last_seen TEXT,
        application_id INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (application_id) REFERENCES applications(id)
            ON UPDATE CASCADE ON DELETE SET NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_seen_jobs_url ON seen_jobs(url)",
    "CREATE INDEX IF NOT EXISTS idx_seen_jobs_application ON seen_jobs(application_id)",
)


def migrate_seen_jobs_to_v4(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Tabelle seen_jobs, falls sie fehlt (V3 -> V4).

    Der Aufruf ist idempotent: Existiert die Tabelle bereits (frische
    V4-Datenbank oder bereits migrierte V3-Datenbank), tut die Funktion
    nichts. Bestehende Tabellen und Zeilen werden nie veraendert. Die
    Versionsmarke bleibt unveraendert; sie faellt erst am Ende der Kette.

    Args:
        conn: Aktive SQLite-Verbindung auf einer V3- oder V4-Datenbank.

    Returns:
        True, wenn die Tabelle neu angelegt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn CREATE TABLE/INDEX fehlschlaegt; es wird nicht
            committet.
    """
    if _table_exists(conn, "seen_jobs"):
        return False

    for statement in SEEN_JOBS_V4_DDL:
        conn.execute(statement)

    conn.commit()
    return True


#: DDL der V5-Tabelle search_profiles; identisch zu create_schema.
SEARCH_PROFILES_V5_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS search_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        profile_json TEXT NOT NULL,
        is_preset INTEGER NOT NULL DEFAULT 0 CHECK (is_preset IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
)


def migrate_search_profiles_to_v5(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Tabelle search_profiles, falls sie fehlt (V4 -> V5).

    Der Aufruf ist idempotent: Existiert die Tabelle bereits (frische
    V5-Datenbank oder bereits migrierte V4-Datenbank), tut die Funktion
    nichts. Bestehende Tabellen und Zeilen werden nie veraendert. Die
    Versionsmarke bleibt unveraendert; sie faellt erst am Ende der Kette.

    Args:
        conn: Aktive SQLite-Verbindung auf einer V4- oder V5-Datenbank.

    Returns:
        True, wenn die Tabelle neu angelegt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn CREATE TABLE fehlschlaegt; es wird nicht
            committet.
    """
    if _table_exists(conn, "search_profiles"):
        return False

    for statement in SEARCH_PROFILES_V5_DDL:
        conn.execute(statement)

    conn.commit()
    return True


#: DDL der V6-Tabelle job_details; identisch zu create_schema/create_triggers.
JOB_DETAILS_V6_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS job_details (
        application_id INTEGER PRIMARY KEY,
        description TEXT NOT NULL DEFAULT '',
        requirements_json TEXT NOT NULL DEFAULT '[]',
        tasks TEXT NOT NULL DEFAULT '',
        contact TEXT NOT NULL DEFAULT '',
        deadline TEXT NOT NULL DEFAULT '',
        route TEXT NOT NULL DEFAULT '',
        source_kind TEXT NOT NULL DEFAULT '',
        warning_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (application_id) REFERENCES applications(id)
            ON UPDATE CASCADE ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_job_details_deadline
        ON job_details(deadline)
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_job_details_updated_at
    AFTER UPDATE ON job_details
    FOR EACH ROW
    WHEN NEW.updated_at = OLD.updated_at
    BEGIN
        UPDATE job_details
        SET updated_at = CURRENT_TIMESTAMP
        WHERE application_id = NEW.application_id;
    END
    """,
)


def migrate_job_details_to_v6(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Tabelle job_details, falls sie fehlt (V5 -> V6).

    Der Aufruf ist idempotent: Existiert die Tabelle bereits (frische
    V6-Datenbank oder bereits migrierte V5-Datenbank), tut die Funktion
    nichts. Bestehende Tabellen und Zeilen werden nie veraendert; die
    Bewerbungsdaten in applications bleiben unangetastet. Die Versionsmarke
    bleibt unveraendert; sie faellt erst am Ende der Kette.

    Args:
        conn: Aktive SQLite-Verbindung auf einer V5- oder V6-Datenbank.

    Returns:
        True, wenn die Tabelle neu angelegt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn CREATE TABLE/INDEX/TRIGGER fehlschlaegt; es wird
            nicht committet.
    """
    if _table_exists(conn, "job_details"):
        return False

    for statement in JOB_DETAILS_V6_DDL:
        conn.execute(statement)

    conn.commit()
    return True


#: Neue V7-Spalte von status_history als (Spaltenname, DDL-Fragment).
STATUS_HISTORY_V7_COLUMNS: tuple[tuple[str, str], ...] = (
    (
        "source",
        "TEXT NOT NULL DEFAULT 'manuell' CHECK (source IN "
        "('manuell', 'excel', 'gmail'))",
    ),
)

#: DDL der V7-Tabellen mail_feedback und mail_state; identisch zu
#: create_schema/create_triggers.
MAIL_FEEDBACK_V7_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS mail_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id TEXT NOT NULL UNIQUE,
        thread_id TEXT NOT NULL DEFAULT '',
        sender TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '',
        received_at TEXT NOT NULL DEFAULT '',
        excerpt TEXT NOT NULL DEFAULT '',
        application_id INTEGER,
        match_reason TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT 'sonstiges' CHECK (category IN
            ('eingangsbestaetigung', 'absage', 'einladung',
             'terminvorschlag', 'rueckfrage', 'angebot', 'sonstiges')),
        confidence REAL NOT NULL DEFAULT 0.0 CHECK (
            confidence >= 0.0 AND confidence <= 1.0
        ),
        extracted_company TEXT NOT NULL DEFAULT '',
        extracted_job TEXT NOT NULL DEFAULT '',
        extracted_date TEXT NOT NULL DEFAULT '',
        extracted_time TEXT NOT NULL DEFAULT '',
        extracted_location TEXT NOT NULL DEFAULT '',
        extracted_deadline TEXT NOT NULL DEFAULT '',
        suggestion_status TEXT NOT NULL DEFAULT 'vorgeschlagen' CHECK (
            suggestion_status IN ('vorgeschlagen', 'bestaetigt', 'verworfen')
        ),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (application_id) REFERENCES applications(id)
            ON UPDATE CASCADE ON DELETE SET NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_mail_feedback_application
        ON mail_feedback(application_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS mail_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_mail_feedback_updated_at
    AFTER UPDATE ON mail_feedback
    FOR EACH ROW
    WHEN NEW.updated_at = OLD.updated_at
    BEGIN
        UPDATE mail_feedback
        SET updated_at = CURRENT_TIMESTAMP
        WHERE id = NEW.id;
    END
    """,
)


def migrate_mail_feedback_to_v7(conn: sqlite3.Connection) -> bool:
    """Bringt eine bestehende Datenbank verlustfrei auf Schema V7.

    V7 ergaenzt die Tabellen mail_feedback (Gmail-Rueckmeldungen als
    Vorschlaege, tasks/PHASE3.md T13) und mail_state (inkrementeller
    Abrufstatus) sowie die Spalte status_history.source, die herkunft
    der Statusaenderung unterscheidbar macht ('manuell', 'excel',
    'gmail'). Bestehende status_history-Zeilen behalten 'manuell'.

    Der Aufruf ist idempotent: bereits vorhandene Tabellen, Spalten und
    Trigger werden uebersprungen.

    Args:
        conn: Aktive SQLite-Verbindung auf einer bestehenden Datenbank.

    Returns:
        True, wenn mindestens eine Aenderung durchgefuehrt wurde.

    Raises:
        sqlite3.Error: Wenn ALTER TABLE/CREATE TABLE/INDEX/TRIGGER
            fehlschlaegt; es wird nicht committet.
    """
    changed = False

    if _table_exists(conn, "status_history"):
        existing = _column_names(conn, "status_history")
        for name, ddl in STATUS_HISTORY_V7_COLUMNS:
            if name in existing:
                continue
            conn.execute(f'ALTER TABLE status_history ADD COLUMN "{name}" {ddl}')
            changed = True

    mail_feedback_existed = _table_exists(conn, "mail_feedback")
    mail_state_existed = _table_exists(conn, "mail_state")
    for statement in MAIL_FEEDBACK_V7_DDL:
        conn.execute(statement)
    if not mail_feedback_existed or not mail_state_existed:
        changed = True

    conn.commit()
    return changed


#: DDL der V8-Tabelle events samt Indexen und Trigger; identisch zu
#: create_schema/create_triggers.
EVENTS_V8_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        start_local TEXT NOT NULL,
        end_local TEXT NOT NULL,
        timezone TEXT NOT NULL DEFAULT 'Europe/Berlin',
        location TEXT NOT NULL DEFAULT '',
        link TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        application_id INTEGER,
        origin TEXT NOT NULL DEFAULT 'manuell' CHECK (origin IN
            ('manuell', 'mail')),
        status TEXT NOT NULL DEFAULT 'vorgeschlagen' CHECK (status IN
            ('vorgeschlagen', 'bestaetigt')),
        reminder_minutes INTEGER CHECK (
            reminder_minutes IS NULL OR reminder_minutes >= 0
        ),
        source_feedback_id INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (application_id) REFERENCES applications(id)
            ON UPDATE CASCADE ON DELETE SET NULL,
        FOREIGN KEY (source_feedback_id) REFERENCES mail_feedback(id)
            ON UPDATE CASCADE ON DELETE SET NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source_feedback
        ON events(source_feedback_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_events_start_local
        ON events(start_local)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_events_application
        ON events(application_id)
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_events_updated_at
    AFTER UPDATE ON events
    FOR EACH ROW
    WHEN NEW.updated_at = OLD.updated_at
    BEGIN
        UPDATE events
        SET updated_at = CURRENT_TIMESTAMP
        WHERE id = NEW.id;
    END
    """,
)


def migrate_events_to_v8(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Tabelle events, falls sie fehlt (V7 -> V8).

    V8 ergaenzt die Tabelle events fuer Kalender-Termine
    (tasks/PHASE3.md T14). Der Aufruf ist idempotent: Existiert die
    Tabelle bereits (frische V8-Datenbank oder bereits migrierte
    V7-Datenbank), tut die Funktion nichts. Bestehende Tabellen und
    Zeilen werden nie veraendert. Die Versionsmarke bleibt unveraendert; sie
    faellt erst am Ende der Kette.

    Args:
        conn: Aktive SQLite-Verbindung auf einer V7- oder V8-Datenbank.

    Returns:
        True, wenn die Tabelle neu angelegt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn CREATE TABLE/INDEX/TRIGGER fehlschlaegt; es wird
            nicht committet.
    """
    if _table_exists(conn, "events"):
        return False

    for statement in EVENTS_V8_DDL:
        conn.execute(statement)

    conn.commit()
    return True


#: Quellentyp der Seed-Quellen nach V9 (tasks/PHASE2.md, T33).
SEED_SOURCE_TYPE_V9 = "manuell"


def migrate_seed_source_types_to_v9(conn: sqlite3.Connection) -> bool:
    """Setzt unbekannte Quellentypen der Seed-Quellen auf 'manuell' (V8 -> V9).

    Die drei vorbefuellten Startquellen (AcademicTransfer, Jobbnorge,
    EURAXESS) trugen in Bestandsdatenbanken die Typen 'academictransfer',
    'jobbnorge' bzw. 'euraxess' — Werte ausserhalb des gueltigen
    Quellentyp-Schemas aus domain.models. Die Migration setzt genau diese
    Zeilen auf 'manuell'. Bereits korrekte oder vom Nutzer bewusst gesetzte
    Typen (z. B. 'rss') bleiben unveraendert; URLs werden nie angefasst.
    Der Aufruf ist idempotent: ein zweiter Lauf findet keine Treffer.

    Args:
        conn: Aktive SQLite-Verbindung mit bestehender Tabelle job_sources.

    Returns:
        True, wenn mindestens eine Zeile geaendert wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn das Update fehlschlaegt; es wird nicht committet.
    """
    if not _table_exists(conn, "job_sources"):
        return False

    seed_names = tuple(name for name, _, _, _ in DEFAULT_JOB_SOURCES)
    known_types = tuple(sorted(KNOWN_SOURCE_TYPES))
    name_marks = ", ".join("?" for _ in seed_names)
    type_marks = ", ".join("?" for _ in known_types)
    cursor = conn.execute(
        "UPDATE job_sources SET source_type = ? "
        f"WHERE name IN ({name_marks}) AND source_type NOT IN ({type_marks})",
        (SEED_SOURCE_TYPE_V9, *seed_names, *known_types),
    )
    changed = cursor.rowcount > 0

    conn.commit()
    return changed


#: Neue V10-Spalte von job_sources als (Spaltenname, DDL-Fragment).
JOB_SOURCES_V10_COLUMNS: tuple[tuple[str, str], ...] = (("endpoint", "TEXT"),)


def migrate_source_endpoints_to_v10(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Spalte job_sources.endpoint ohne Datenverlust (V9 -> V10).

    Die Spalte traegt die technische Abfrage-URL einer API- oder Feed-Quelle
    (Arbeitsagentur-JSON, SuccessFactors-RSS, SmartRecruiters, Greenhouse,
    Ashby); base_url bleibt die lesbare Karriereseite des Nutzers
    (tasks/PHASE2.md, T34). Der Aufruf ist idempotent: eine bereits vorhandene
    Spalte wird uebersprungen, bestehende Zeilen behalten endpoint NULL.
    Existiert die Tabelle noch nicht (frische Datenbank), tut die Funktion
    nichts; create_schema legt dann die komplette V10-Struktur an.

    Args:
        conn: Aktive SQLite-Verbindung mit moeglicher job_sources-Tabelle.

    Returns:
        True, wenn mindestens eine Spalte ergaenzt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn ALTER TABLE fehlschlaegt; es wird nicht committet.
    """
    if not _table_exists(conn, "job_sources"):
        return False

    present = _column_names(conn, "job_sources")
    added = 0
    for column_name, ddl_fragment in JOB_SOURCES_V10_COLUMNS:
        if column_name in present:
            continue
        conn.execute(
            f"ALTER TABLE job_sources ADD COLUMN {column_name} {ddl_fragment}"
        )
        added += 1

    conn.commit()
    return added > 0


#: Statuszeile (code, label, sort_order), die V11 neu einspielt. Sie wird aus
#: dem kanonischen STATUSES-Seed von schema.py abgeleitet, damit beide
#: Definitionen nicht auseinanderlaufen koennen.
STATUS_FOUND_V11: tuple[str, str, int] = next(
    (code, label, order) for code, label, order in STATUSES if code == "FOUND"
)


def migrate_status_found_to_v11(conn: sqlite3.Connection) -> bool:
    """Fuegt den Status 'FOUND' (Neu gefunden) ein (V10 -> V11).

    Aus Quellenlaeufen uebernommene Stellen erhalten den neuen Status
    'FOUND' mit dem Label 'Neu gefunden' und Sortierplatz 15 zwischen 'Neu'
    und 'Interessant' (tasks/PHASE2.md, T35). Die Funktion aendert keine
    Tabellenstruktur, sondern schreibt nur die Statuszeile per UPSERT. Die
    Versionsmarke bleibt unveraendert; sie faellt erst am Ende der Kette. Der
    Aufruf ist
    idempotent: eine vorhandene Zeile wird auf den Seed-Stand gebracht, ohne
    dass Bewerbungen ihren Status verlieren. Existiert die statuses-Tabelle
    noch nicht (frische Datenbank), tut die Funktion nichts; create_schema
    und seed_reference_data legen dann die komplette V11-Struktur an.

    Args:
        conn: Aktive SQLite-Verbindung mit moeglicher statuses-Tabelle.

    Returns:
        True, wenn die Statuszeile neu eingefuegt wurde, sonst False
        (bereits vorhanden oder Tabelle fehlt).

    Raises:
        sqlite3.Error: Wenn das Upsert fehlschlaegt; es wird nicht committet.
    """
    if not _table_exists(conn, "statuses"):
        return False

    code, label, order = STATUS_FOUND_V11
    cursor = conn.execute(
        "INSERT INTO statuses (code, label, sort_order, is_terminal) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(code) DO NOTHING",
        (code, label, order, int(code in TERMINAL_STATUS_CODES)),
    )
    inserted = cursor.rowcount > 0

    conn.commit()
    return inserted


#: Neue job_sources-Spalten fuer V12 (Name, DDL-Fragment). Die Katalogfelder
#: uebernehmen Kategorie und Hinweis aus quellen/katalog.json;
#: search_url_template traegt die Such-URL-Vorlage mit Platzhalter {q} fuer
#: die manuelle Linkliste und last_opened_at den Zeitpunkt des letzten
#: Oeffnens (tasks/PHASE2.md, T36).
JOB_SOURCES_V12_COLUMNS: tuple[tuple[str, str], ...] = (
    ("kategorie", "TEXT"),
    ("hinweis", "TEXT"),
    ("search_url_template", "TEXT"),
    ("last_opened_at", "TEXT"),
)


def migrate_source_catalog_fields_to_v12(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Katalogfelder von job_sources ohne Datenverlust (V11 -> V12).

    Die neuen Spalten tragen Kategorie und Hinweis aus dem Quellenkatalog,
    die Such-URL-Vorlage fuer die manuelle Linkliste und den Zeitpunkt des
    letzten Oeffnens (tasks/PHASE2.md, T36). Der Aufruf ist idempotent:
    bereits vorhandene Spalten werden uebersprungen, bestehende Zeilen
    behalten in den neuen Spalten NULL. Existiert die Tabelle noch nicht
    (frische Datenbank), tut die Funktion nichts; create_schema legt dann
    die komplette V12-Struktur an.

    Args:
        conn: Aktive SQLite-Verbindung mit moeglicher job_sources-Tabelle.

    Returns:
        True, wenn mindestens eine Spalte ergaenzt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn ALTER TABLE fehlschlaegt; es wird nicht committet.
    """
    if not _table_exists(conn, "job_sources"):
        return False

    present = _column_names(conn, "job_sources")
    added = 0
    for column_name, ddl_fragment in JOB_SOURCES_V12_COLUMNS:
        if column_name in present:
            continue
        conn.execute(
            f"ALTER TABLE job_sources ADD COLUMN {column_name} {ddl_fragment}"
        )
        added += 1

    conn.commit()
    return added > 0


def migrate_llm_run_tokens_to_v13(conn: sqlite3.Connection) -> bool:
    """Ergaenzt die Token-Zaehlung in llm_runs ohne Datenverlust (V12 -> V13).

    Die neuen Spalten 'input_tokens' und 'output_tokens' halten die geschaetzte
    Token-Menge jeder LLM-Ausfahrt fest und gehoren zur Laufabrechnung der
    Profil-Einstellungen (tasks/PHASE3.md, T50). Der Aufruf ist idempotent:
    bereits vorhandene Spalten werden uebersprungen, bestehende Laufzeilen
    behalten NULL. Existiert die Tabelle noch nicht (frische Datenbank), tut
    die Funktion nichts; create_schema legt dann die komplette V13-Struktur an.

    Args:
        conn: Aktive SQLite-Verbindung mit moeglicher llm_runs-Tabelle.

    Returns:
        True, wenn mindestens eine Spalte ergaenzt wurde, sonst False.

    Raises:
        sqlite3.Error: Wenn ALTER TABLE fehlschlaegt; es wird nicht committet.
    """
    if not _table_exists(conn, "llm_runs"):
        return False

    present = _column_names(conn, "llm_runs")
    added = 0
    for column_name in ("input_tokens", "output_tokens"):
        if column_name in present:
            continue
        conn.execute(
            f"ALTER TABLE llm_runs ADD COLUMN {column_name} INTEGER"
        )
        added += 1

    conn.commit()
    return added > 0


def upgrade_to_current_schema(conn: sqlite3.Connection) -> None:
    """Hebt eine frische oder bestehende Datenbank auf das aktuelle Schema.

    Einzige verbindliche Migrationskette fuer alle Datenbanken des Projekts.
    Reihenfolge: idempotenter Tabellenneubau (create_schema erfasst frische
    Datenbanken), danach jede einzelne Migration streng aufsteigend, danach
    Trigger, Referenz-Seed und abschliessend die Schema-Pruefung. Jeder
    Schritt ist idempotent und verlustfrei, laeuft also bei jedem Start
    erneut; bestehende Zeilen und vom Nutzer gepflegte Werte bleiben erhalten.

    Die Versionsmarke ``schema_meta.schema_version`` setzt ausschliesslich
    diese Funktion, und zwar erst nach bestandenem ``inspect_schema``. Keine
    einzelne Migration und kein Seed schreibt sie. Wirft die Pruefung, bleibt
    der bisher gespeicherte Stand unveraendert.

    Neue Migrationen muessen hier ergaenzt werden. Der Test
    ``test_jede_migration_steckt_in_der_kette`` in
    tests/test_storage_migrations.py prueft jede oeffentliche
    ``migrate_*_to_v<N>``-Funktion dieses Moduls gegen den Quelltext dieser
    Funktion; eine nicht eingetragene Migration laesst ihn fehlschlagen.

    Args:
        conn: Aktive SQLite-Verbindung zu einer frischen oder Bestands-DB.

    Raises:
        sqlite3.Error: Ein Migrationsschritt, das Seeding oder die Pruefung
            ist fehlgeschlagen.
        SchemaError: Das Ergebnis entspricht nicht dem aktuellen Schema;
            die Meldung nennt die fehlenden Tabellen und Spalten.
    """
    create_schema(conn)
    # V2 -> V3: sechs neue Spalten in job_sources (Quellenverwaltung).
    migrate_job_sources_to_v3(conn)
    # V3 -> V4: Tabelle seen_jobs (Excel-Import, Stellenhistorie).
    migrate_seen_jobs_to_v4(conn)
    # V4 -> V5: Tabelle search_profiles (persistente Suchprofile).
    migrate_search_profiles_to_v5(conn)
    # V5 -> V6: Tabelle job_details (aufbereitetes Stellendetail, T12).
    migrate_job_details_to_v6(conn)
    # V6 -> V7: mail_feedback/mail_state und status_history.source (T13).
    migrate_mail_feedback_to_v7(conn)
    # V7 -> V8: Tabelle events (Kalender, T14).
    migrate_events_to_v8(conn)
    # V8 -> V9: Bestandsquellen mit unbekannten Typen erhalten 'manuell' (T33).
    migrate_seed_source_types_to_v9(conn)
    # V9 -> V10: Spalte job_sources.endpoint fehlt in jeder V9-DB (T34).
    migrate_source_endpoints_to_v10(conn)
    # V10 -> V11: Status 'FOUND' (Neu gefunden) fuer Bestandsdatenbanken (T35).
    migrate_status_found_to_v11(conn)
    # V11 -> V12: Katalogfelder und last_opened_at in job_sources (T36).
    migrate_source_catalog_fields_to_v12(conn)
    # V12 -> V13: input_tokens/output_tokens in llm_runs (T50).
    migrate_llm_run_tokens_to_v13(conn)
    create_triggers(conn)
    seed_reference_data(conn)
    # Die Pruefung laeuft zuletzt: ein Fehler soll sichtbar bleiben, bevor
    # die Transaktion als erfolgreich gilt.
    inspect_schema(conn)
    # Die Versionsmarke faellt erst nach bestandenem inspect_schema. Scheitert
    # die Pruefung, bleibt der alte Stand erhalten und ein spaeterer Start
    # erkennt die Datenbank erneut als zu alt und sichert sie vorher.
    set_schema_version(conn)
    conn.commit()
