"""Kanonische Speicher-Schema-Hilfen fuer JobCockpit; die aktuelle Version
steht in ``SCHEMA_VERSION`` (Versionsgeschichte unten).

Die DDL ist inhaltlich identisch zu init_db.py, aber bewusst unabhaengig vom
Wurzel-Skript, damit das Paket jobcockpit ohne Skripte auf Repository-Ebene
importierbar bleibt. Ein Konsistenztest (tests/test_storage_schema.py)
stellt sicher, dass beide Definitionen nicht auseinanderlaufen.

V3 erweitert job_sources um Pause pro Host, Herkunft, Freigabestatus und
Trefferstatistik (tasks/PHASE2.md, Quellenverwaltung). Bestehende V2-Daten
werden ueber jobcockpit.storage.migrations verlustfrei hochgezogen.

V4 ergaenzt die Tabelle seen_jobs: die Liste bereits gesehener Stellen aus
dem Excel-Blatt 'Stellenhistorie' (tasks/PHASE2.md, Excel-Import). Bestehende
V3-Datenbanken werden ueber migrate_seen_jobs_to_v4 verlustfrei hochgezogen.

V5 ergaenzt die Tabelle search_profiles: persistente Suchprofile/Filter
(tasks/PHASE2.md, Suchprofile). Bestehende V4-Datenbanken werden ueber
migrate_search_profiles_to_v5 verlustfrei hochgezogen.

V6 ergaenzt die Tabelle job_details: das aufbereitete Stellendetail einer
Bewerbung (Beschreibung, Anforderungen, Aufgaben, Ansprechpartner, Frist,
Bewerbungsweg) fuer das Detailfenster und den Bewerbungsordner
(tasks/PHASE3.md, T12). Bestehende V5-Datenbanken werden ueber
migrate_job_details_to_v6 verlustfrei hochgezogen. Die Anzeigentexte bleiben
dabei unveraendert als nicht vertrauenswuerdige Rohquelle in applications.

V7 ergaenzt die Tabellen mail_feedback und mail_state: Rueckmeldungs-
Vorschlaege aus Gmail-Klassifikation inkl. Extraktionsfeldern und
Bestaetigungsstatus sowie den Inkrementell-Pruefpunkt des Postfachabrufs
(tasks/PHASE3.md, T13). status_history erhaelt die Spalte 'source'
(manuell | excel | gmail) fuer die Verlaufsansicht mit Quellenfilter.
Bestehende V6-Datenbanken werden ueber migrate_mail_feedback_to_v7
verlustfrei hochgezogen; bestehende Historienzeilen behalten ihren
Default 'manuell'.

V8 ergaenzt die Tabelle events: Kalender-Termine mit Beginn/Ende als
Berliner Lokalzeit, Herkunft (manuell | Mail), Status
(vorgeschlagen | bestaetigt), optionale Erinnerung und optionale
Verknuepfung zu Bewerbung und Mail-Rueckmeldung (tasks/PHASE3.md, T14).
Bestehende V7-Datenbanken werden ueber migrate_events_to_v8 verlustfrei
hochgezogen.

V9 korrigiert die Quellentypen der drei vorbefuellten Seed-Quellen: Die
unbekannten Typen 'academictransfer', 'jobbnorge' und 'euraxess' werden auf
das bekannte Schema 'manuell' gesetzt (tasks/PHASE2.md, T33). Der Seed-
Upsert ist seit V9 create-only (ON CONFLICT DO NOTHING): einmal vom Nutzer
geaenderte URLs oder Typen werden bei keinem Start mehr ueberschrieben.
Bestehende Datenbanken werden ueber migrate_seed_source_types_to_v9
verlustfrei hochgezogen.

V10 ergaenzt die Tabelle job_sources um die Spalte 'endpoint': die technische
Abfrage-URL einer API- oder Feed-Quelle (Arbeitsagentur-JSON, SuccessFactors-
RSS, SmartRecruiters, Greenhouse, Ashby). base_url bleibt die lesbare
Karriereseite des Nutzers; endpoint enthaelt den eigentlichen Abfragepfad mit
optionalem Platzhalter {q} fuer den Abfragebegriff (tasks/PHASE2.md, T34).
Bestehende V9-Datenbanken werden ueber migrate_source_endpoints_to_v10
verlustfrei hochgezogen; bestehende Zeilen erhalten endpoint NULL.

V11 fuehrt den Status 'FOUND' (Neu gefunden, Sortierplatz 15) ein: Crawl-
Treffer werden nach jedem Quellenlauf dauerhaft als Bewerbungen uebernommen
(tasks/PHASE2.md, T35). Es aendert keine Tabellenstruktur, nur der
Status-Seed und die Schema-Version. Bestehende V10-Datenbanken werden ueber
migrate_status_found_to_v11 verlustfrei hochgezogen.

V12 ergaenzt die Tabelle job_sources um die Katalogfelder 'kategorie',
'hinweis' und 'search_url_template' sowie 'last_opened_at' fuer die manuelle
Linkliste: Der Quellenkatalog (quellen/katalog.json) bringt Kategorie, Hinweis
und eine Such-URL-Vorlage mit Platzhalter {q} mit, die beim Oeffnen einer
manuellen Quelle im Browser den kodierten Abfragebegriff einsetzt
(tasks/PHASE2.md, T36). Bestehende V11-Datenbanken werden ueber
migrate_source_catalog_fields_to_v12 verlustfrei hochgezogen; bestehende
Zeilen erhalten NULL in den neuen Spalten.

V13 ergaenzt die Tabelle llm_runs um die Spalten 'input_tokens' und
'output_tokens': Jede LLM-Ausfahrt (Fit-Analyse und Mail-Klassifikation)
zaehlt Token geschaetzt und schreibt sie in die Laufabrechnung, ohne
personenbezogene Volltexte zu speichern (tasks/PHASE3.md, T50). Bestehende
V12-Datenbanken werden ueber migrate_llm_run_tokens_to_v13 verlustfrei
hochgezogen; bestehende Laufzeilen erhalten NULL in den neuen Spalten.

Aufbau:
- create_schema: legt alle Tabellen und Indizes an (idempotent).
- create_triggers: legt die updated_at-Trigger an (idempotent).
- seed_reference_data: schreibt Status- und Source-Referenzdaten sowie den
  App-Namen (idempotent, UPSERT). Die Versionsmarke setzt der Seed nicht.
- set_schema_version: schreibt die Versionsmarke 'schema_version' in
  schema_meta. Nur am Ende einer abgeschlossenen, geprueften Kette aufrufen
  (ensure_schema fuer frische Datenbanken, upgrade_to_current_schema fuer
  Bestandsdatenbanken), damit die Marke nie fehlende Spalten verdeckt.
- ensure_schema: kombiniert alles und commitet (idempotent, nur fuer frische
  Datenbanken; migriert keine Bestandsdatenbanken).
- inspect_schema: prueft Tabellen und Pflichtspalten und wirft SchemaError
  mit benannten fehlenden Objekten.
- Migrationskette fuer Bestandsdatenbanken:
  jobcockpit.storage.migrations.upgrade_to_current_schema.
"""
from __future__ import annotations

import sqlite3

from jobcockpit.storage.exceptions import SchemaError

SCHEMA_VERSION = 13
APP_NAME = "JobCockpit"

# Referenz-Seed, identisch zu init_db.STATUSES. T35: 'FOUND' (Neu gefunden)
# erhaelt Sortierplatz 15 zwischen 'Neu' und 'Interessant'.
STATUSES: list[tuple[str, str, int]] = [
    ("NEW", "Neu", 10),
    ("FOUND", "Neu gefunden", 15),
    ("INTERESTING", "Interessant", 20),
    ("READY_TO_APPLY", "Bewerbung vorbereiten", 30),
    ("APPLIED", "Beworben", 40),
    ("INTERVIEW", "Vorstellungsgespräch", 50),
    ("OFFER", "Angebot", 60),
    ("REJECTED", "Abgelehnt", 70),
    ("NO_INTEREST", "Kein Interesse", 80),
    ("ARCHIVED", "Archiviert", 90),
]

# Statuscodes, die im Prozess final sind (identisch zu init_db).
TERMINAL_STATUS_CODES: frozenset[str] = frozenset(
    {"OFFER", "REJECTED", "NO_INTEREST", "ARCHIVED"}
)

# Referenz-Seed, identisch zu init_db.DEFAULT_JOB_SOURCES. T33: Die drei
# Startquellen erhalten den bekannten Quellentyp 'manuell' (die fruheren
# Typnamen academictransfer/jobbnorge/euraxess sind kein gueltiges Schema).
DEFAULT_JOB_SOURCES: list[tuple[str, str, str, int]] = [
    ("AcademicTransfer", "manuell", "https://www.academictransfer.com", 1),
    ("Jobbnorge", "manuell", "https://www.jobbnorge.no", 1),
    ("EURAXESS", "manuell", "https://euraxess.ec.europa.eu", 1),
]

# Alle siebzehn Tabellen des V11-Schemas (V11 aendert nur den Status-Seed).
REQUIRED_TABLES: tuple[str, ...] = (
    "schema_meta",
    "statuses",
    "companies",
    "applications",
    "contacts",
    "documents",
    "emails",
    "status_history",
    "llm_runs",
    "job_sources",
    "search_runs",
    "seen_jobs",
    "search_profiles",
    "job_details",
    "mail_feedback",
    "mail_state",
    "events",
)

# Pflichtspalten der geprueften Tabellen fuer inspect_schema (T43): neben den
# Kern-Tabellen auch die Nachweistabellen contacts, documents, emails,
# status_history und llm_runs. Die Listen leiten sich direkt aus der DDL in
# create_schema ab.
REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "statuses": ("id", "code", "label", "sort_order", "is_terminal"),
    "companies": (
        "id",
        "name",
        "website",
        "career_url",
        "location",
        "description",
        "notes",
        "created_at",
        "updated_at",
    ),
    "applications": (
        "id",
        "company_id",
        "title",
        "location",
        "url",
        "source",
        "external_job_id",
        "status_id",
        "discovered_at",
        "applied_at",
        "deadline",
        "job_text",
        "job_summary",
        "job_data_json",
        "match_score",
        "match_reason",
        "notes",
        "created_at",
        "updated_at",
    ),
    # T43: Die Nachweistabellen waren ungeprueft. Fehlten nach einer
    # teilweisen Migration Spalten in llm_runs, documents, contacts oder
    # emails, meldete inspect_schema 'Schema ok' und erst viel spaeter
    # scheiterte ein Schreibzugriff mit kryptischer SQL-Meldung.
    "contacts": (
        "id",
        "company_id",
        "application_id",
        "name",
        "role",
        "email",
        "phone",
        "linkedin_url",
        "notes",
        "created_at",
        "updated_at",
    ),
    "documents": (
        "id",
        "application_id",
        "document_type",
        "file_path",
        "file_name",
        "llm_provider",
        "llm_model",
        "created_at",
    ),
    "emails": (
        "id",
        "application_id",
        "gmail_message_id",
        "gmail_thread_id",
        "sender",
        "recipient",
        "subject",
        "received_at",
        "snippet",
        "classification",
        "classification_confidence",
        "created_at",
    ),
    # 'source' kam erst in V7 (Gmail-Rueckmeldungen) und ist der Grund,
    # warum Bestandsdatenbanken hier ueberhaupt pruefbar sein muessen.
    "status_history": (
        "id",
        "application_id",
        "old_status_id",
        "new_status_id",
        "changed_at",
        "note",
        "source",
    ),
    "llm_runs": (
        "id",
        "application_id",
        "task_type",
        "provider",
        "model",
        "prompt_version",
        "started_at",
        "finished_at",
        "duration_seconds",
        "success",
        "input_json",
        "output_json",
        "error_message",
        "input_tokens",
        "output_tokens",
    ),
    "job_sources": (
        "id",
        "name",
        "source_type",
        "base_url",
        "endpoint",
        "enabled",
        "request_pause_seconds",
        "origin",
        "approval_status",
        "found_total",
        "new_total",
        "interesting_total",
        "last_run_at",
        "notes",
        "kategorie",
        "hinweis",
        "search_url_template",
        "last_opened_at",
        "created_at",
        "updated_at",
    ),
    "seen_jobs": (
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
    ),
    "search_profiles": (
        "id",
        "name",
        "profile_json",
        "is_preset",
        "created_at",
        "updated_at",
    ),
    "job_details": (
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
    ),
    "mail_feedback": (
        "id",
        "message_id",
        "thread_id",
        "sender",
        "subject",
        "received_at",
        "excerpt",
        "application_id",
        "match_reason",
        "category",
        "confidence",
        "extracted_company",
        "extracted_job",
        "extracted_date",
        "extracted_time",
        "extracted_location",
        "extracted_deadline",
        "suggestion_status",
        "created_at",
        "updated_at",
    ),
    "mail_state": ("key", "value"),
    "events": (
        "id",
        "title",
        "start_local",
        "end_local",
        "timezone",
        "location",
        "link",
        "note",
        "application_id",
        "origin",
        "status",
        "reminder_minutes",
        "source_feedback_id",
        "created_at",
        "updated_at",
    ),
}


def create_schema(conn: sqlite3.Connection) -> None:
    """Legt alle Tabellen und Indizes des V9-Schemas an (idempotent).

    Args:
        conn: Aktive SQLite-Verbindung.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS statuses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            label TEXT NOT NULL UNIQUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_terminal INTEGER NOT NULL DEFAULT 0 CHECK (is_terminal IN (0, 1))
        );

        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            website TEXT,
            career_url TEXT,
            location TEXT,
            description TEXT,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            location TEXT,
            url TEXT,
            source TEXT,
            external_job_id TEXT,
            status_id INTEGER NOT NULL,
            discovered_at TEXT,
            applied_at TEXT,
            deadline TEXT,
            job_text TEXT,
            job_summary TEXT,
            job_data_json TEXT,
            match_score INTEGER CHECK (
                match_score IS NULL OR (match_score >= 0 AND match_score <= 100)
            ),
            match_reason TEXT,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (company_id) REFERENCES companies(id)
                ON UPDATE CASCADE ON DELETE RESTRICT,
            FOREIGN KEY (status_id) REFERENCES statuses(id)
                ON UPDATE CASCADE ON DELETE RESTRICT
        );

        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER,
            application_id INTEGER,
            name TEXT NOT NULL,
            role TEXT,
            email TEXT,
            phone TEXT,
            linkedin_url TEXT,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (company_id) REFERENCES companies(id)
                ON UPDATE CASCADE ON DELETE CASCADE,
            FOREIGN KEY (application_id) REFERENCES applications(id)
                ON UPDATE CASCADE ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            document_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_name TEXT,
            llm_provider TEXT,
            llm_model TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (application_id) REFERENCES applications(id)
                ON UPDATE CASCADE ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER,
            gmail_message_id TEXT NOT NULL UNIQUE,
            gmail_thread_id TEXT,
            sender TEXT,
            recipient TEXT,
            subject TEXT,
            received_at TEXT,
            snippet TEXT,
            classification TEXT,
            classification_confidence REAL CHECK (
                classification_confidence IS NULL OR
                (classification_confidence >= 0.0 AND classification_confidence <= 1.0)
            ),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (application_id) REFERENCES applications(id)
                ON UPDATE CASCADE ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            old_status_id INTEGER,
            new_status_id INTEGER NOT NULL,
            changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            note TEXT,
            source TEXT NOT NULL DEFAULT 'manuell' CHECK (source IN
                ('manuell', 'excel', 'gmail')),
            FOREIGN KEY (application_id) REFERENCES applications(id)
                ON UPDATE CASCADE ON DELETE CASCADE,
            FOREIGN KEY (old_status_id) REFERENCES statuses(id)
                ON UPDATE CASCADE ON DELETE RESTRICT,
            FOREIGN KEY (new_status_id) REFERENCES statuses(id)
                ON UPDATE CASCADE ON DELETE RESTRICT
        );

        CREATE TABLE IF NOT EXISTS llm_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER,
            task_type TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            prompt_version TEXT,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            duration_seconds REAL,
            success INTEGER NOT NULL DEFAULT 0 CHECK (success IN (0, 1)),
            input_json TEXT,
            output_json TEXT,
            error_message TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            FOREIGN KEY (application_id) REFERENCES applications(id)
                ON UPDATE CASCADE ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS job_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            source_type TEXT NOT NULL,
            base_url TEXT,
            endpoint TEXT,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            request_pause_seconds REAL NOT NULL DEFAULT 3.0
                CHECK (request_pause_seconds >= 2.0),
            origin TEXT NOT NULL DEFAULT 'nutzer'
                CHECK (origin IN ('nutzer', 'vorschlag')),
            approval_status TEXT NOT NULL DEFAULT 'freigegeben'
                CHECK (approval_status IN
                    ('vorgeschlagen', 'freigegeben', 'abgelehnt')),
            found_total INTEGER NOT NULL DEFAULT 0,
            new_total INTEGER NOT NULL DEFAULT 0,
            interesting_total INTEGER NOT NULL DEFAULT 0,
            last_run_at TEXT,
            notes TEXT,
            kategorie TEXT,
            hinweis TEXT,
            search_url_template TEXT,
            last_opened_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS search_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            found_total INTEGER NOT NULL DEFAULT 0,
            new_total INTEGER NOT NULL DEFAULT 0,
            interesting_total INTEGER NOT NULL DEFAULT 0,
            success INTEGER NOT NULL DEFAULT 0 CHECK (success IN (0, 1)),
            error_message TEXT,
            FOREIGN KEY (source_id) REFERENCES job_sources(id)
                ON UPDATE CASCADE ON DELETE SET NULL
        );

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
        );

        CREATE TABLE IF NOT EXISTS search_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            profile_json TEXT NOT NULL,
            is_preset INTEGER NOT NULL DEFAULT 0 CHECK (is_preset IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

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
        );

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
        );

        CREATE TABLE IF NOT EXISTS mail_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        );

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
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source_feedback
            ON events(source_feedback_id);
        CREATE INDEX IF NOT EXISTS idx_events_start_local
            ON events(start_local);
        CREATE INDEX IF NOT EXISTS idx_events_application
            ON events(application_id);

        CREATE INDEX IF NOT EXISTS idx_mail_feedback_application
            ON mail_feedback(application_id);

        CREATE INDEX IF NOT EXISTS idx_applications_status
            ON applications(status_id);
        CREATE INDEX IF NOT EXISTS idx_applications_company
            ON applications(company_id);
        CREATE INDEX IF NOT EXISTS idx_applications_discovered_at
            ON applications(discovered_at);
        CREATE INDEX IF NOT EXISTS idx_applications_external_job_id
            ON applications(external_job_id);
        CREATE INDEX IF NOT EXISTS idx_contacts_company
            ON contacts(company_id);
        CREATE INDEX IF NOT EXISTS idx_contacts_application
            ON contacts(application_id);
        CREATE INDEX IF NOT EXISTS idx_documents_application
            ON documents(application_id);
        CREATE INDEX IF NOT EXISTS idx_emails_application
            ON emails(application_id);
        CREATE INDEX IF NOT EXISTS idx_emails_received_at
            ON emails(received_at);
        CREATE INDEX IF NOT EXISTS idx_status_history_application
            ON status_history(application_id, changed_at);
        CREATE INDEX IF NOT EXISTS idx_llm_runs_application
            ON llm_runs(application_id, started_at);
        CREATE INDEX IF NOT EXISTS idx_search_runs_source
            ON search_runs(source_id, started_at);
        CREATE INDEX IF NOT EXISTS idx_seen_jobs_url
            ON seen_jobs(url);
        CREATE INDEX IF NOT EXISTS idx_seen_jobs_application
            ON seen_jobs(application_id);
        CREATE INDEX IF NOT EXISTS idx_job_details_deadline
            ON job_details(deadline);
        """
    )


def create_triggers(conn: sqlite3.Connection) -> None:
    """Legt die updated_at-Trigger des V4-Schemas an (idempotent).

    Args:
        conn: Aktive SQLite-Verbindung.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    conn.executescript(
        """
        CREATE TRIGGER IF NOT EXISTS trg_companies_updated_at
        AFTER UPDATE ON companies
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE companies SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_applications_updated_at
        AFTER UPDATE ON applications
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE applications SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_contacts_updated_at
        AFTER UPDATE ON contacts
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE contacts SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_job_sources_updated_at
        AFTER UPDATE ON job_sources
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE job_sources SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_seen_jobs_updated_at
        AFTER UPDATE ON seen_jobs
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE seen_jobs SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_search_profiles_updated_at
        AFTER UPDATE ON search_profiles
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE search_profiles
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_job_details_updated_at
        AFTER UPDATE ON job_details
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE job_details
            SET updated_at = CURRENT_TIMESTAMP
            WHERE application_id = NEW.application_id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_mail_feedback_updated_at
        AFTER UPDATE ON mail_feedback
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE mail_feedback
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_events_updated_at
        AFTER UPDATE ON events
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE events
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END;
        """
    )


def set_schema_version(
    conn: sqlite3.Connection, version: int = SCHEMA_VERSION
) -> None:
    """Schreibt die Schema-Versionsmarke in ``schema_meta`` (idempotent).

    Die Marke ist eine Aussage darueber, dass die Datenbank dem aktuellen
    Schema entspricht. Sie darf deshalb erst gesetzt werden, nachdem die
    Strukturpruefung (``inspect_schema``) bestanden hat. Ein frueheres Setzen
    — etwa durch eine einzelne Migration oder durch den Seed — laesst eine
    Datenbank mit fehlenden Spalten aktuell erscheinen und verdeckt den
    Fehler beim naechsten Login.

    Args:
        conn: Aktive SQLite-Verbindung; ``schema_meta`` muss existieren.
        version: Zu schreibende Versionszahl; Standard ist ``SCHEMA_VERSION``.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern, insbesondere wenn
            ``schema_meta`` noch nicht angelegt ist.
    """
    conn.execute(
        """
        INSERT INTO schema_meta (key, value)
        VALUES ('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(version),),
    )


def seed_reference_data(conn: sqlite3.Connection) -> None:
    """Schreibt Status-, Source- und App-Referenzdaten (idempotent).

    Die Versionsmarke ``schema_version`` wird bewusst **nicht** gesetzt: Sie
    gehoert an das Ende einer abgeschlossenen Schema-Kette
    (``set_schema_version``), damit ein halbfertig migriertes Schema nicht
    als aktuell gilt.

    Args:
        conn: Aktive SQLite-Verbindung; Tabellen müssen bereits existieren.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    conn.executemany(
        """
        INSERT INTO statuses (code, label, sort_order, is_terminal)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            label = excluded.label,
            sort_order = excluded.sort_order,
            is_terminal = excluded.is_terminal
        """,
        [
            (code, label, order, int(code in TERMINAL_STATUS_CODES))
            for code, label, order in STATUSES
        ],
    )

    # T33: create-only. Existiert eine Seed-Quelle bereits, bleiben ihre
    # vom Nutzer gepflegten Werte (URL, Typ) erhalten.
    conn.executemany(
        """
        INSERT INTO job_sources (name, source_type, base_url, enabled)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(name) DO NOTHING
        """,
        DEFAULT_JOB_SOURCES,
    )

    conn.execute(
        """
        INSERT INTO schema_meta (key, value)
        VALUES ('app_name', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (APP_NAME,),
    )


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Stellt das aktuelle Schema inklusive Seed her und committet.

    Nur fuer frische Datenbanken gedacht: Der Aufruf legt fehlende Tabellen
    und Referenzdaten an, fuehrt aber keine einzige Migration aus. Eine
    Bestandsdatenbank, der Spalten oder Tabellen neuerer Stufen fehlen, bleibt
    danach unvollstaendig und scheitert an ``inspect_schema``. Fuer Bestands-
    datenbanken (``data/jobcockpit.db`` und jede Profildatenbank) ist
    ``jobcockpit.storage.migrations.upgrade_to_current_schema`` der richtige
    Einstiegspunkt.

    Der Aufruf ist idempotent: Bereits vorhandene Strukturen und Referenz-
    daten werden unveraendert bestaetigt, nicht dupliziert. Am Ende wird die
    Versionsmarke auf ``SCHEMA_VERSION`` gesetzt, weil eine frisch gebaute
    Datenbank dem aktuellen Schema entspricht.

    Args:
        conn: Aktive SQLite-Verbindung.

    Raises:
        sqlite3.Error: Bei SQL- oder Verbindungsfehlern.
    """
    create_schema(conn)
    create_triggers(conn)
    seed_reference_data(conn)
    set_schema_version(conn)
    conn.commit()


def inspect_schema(conn: sqlite3.Connection) -> None:
    """Prueft das Schema gegen die Erwartungen der aktuellen Stufe.

    Geprueft werden alle siebzehn Tabellen des Schemas sowie die Pflichtspalten
    von statuses, companies, applications, contacts, documents, emails,
    status_history, llm_runs, job_sources, seen_jobs, search_profiles,
    job_details, mail_feedback, mail_state und events. T43 ergaenzt contacts,
    documents, emails, status_history inklusive 'source' und llm_runs;
    ``schema_meta`` und ``search_runs`` werden weiterhin nur als Tabelle
    geprueft. Die Pruefung ist der
    Abschluss von
    ``jobcockpit.storage.migrations.upgrade_to_current_schema``.

    Args:
        conn: Aktive SQLite-Verbindung.

    Raises:
        SchemaError: Wenn Tabellen oder Pflichtspalten fehlen. Die Meldung
            nennt alle fehlenden Objekte; Tabellen als Namen, Spalten im
            Format 'tabelle.spalte'.
    """
    existing_tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }

    missing_tables = sorted(set(REQUIRED_TABLES) - existing_tables)

    missing_columns: list[str] = []
    for table in sorted(REQUIRED_COLUMNS):
        if table not in existing_tables:
            continue
        present_columns = {
            str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')
        }
        missing_columns.extend(
            f"{table}.{column}"
            for column in REQUIRED_COLUMNS[table]
            if column not in present_columns
        )

    if missing_tables or missing_columns:
        parts: list[str] = []
        if missing_tables:
            parts.append("fehlende Tabellen: " + ", ".join(missing_tables))
        if missing_columns:
            parts.append("fehlende Spalten: " + ", ".join(sorted(missing_columns)))
        raise SchemaError(
            f"Datenbankschema entspricht nicht V{SCHEMA_VERSION} ("
            + "; ".join(parts)
            + ")",
            missing_tables + missing_columns,
        )
