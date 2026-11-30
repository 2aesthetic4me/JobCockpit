"""Ein gemeinsamer, auditierbarer JobCockpit-Suchlauf fuer ChatGPT und Windows.

ChatGPT-Modus liest extern recherchierte CSV/JSON-Datensaetze; Lokal-Modus
verwendet ausschliesslich den bestehenden regelkonformen ATS-Crawler.
Beide Wege verwenden dieselbe Rollenpruefung, Validierung und SQLite-Bridge.
Standard ist Dry-run. Keine Bewerbungen oder Nachrichten werden versendet.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from tools.autonomous_search import Job, SOURCES, classify, collect, read_boards, _is_europe_eligible
from tools.chatgpt_bridge import (
    CSV_HEADERS, MAX_BYTES, MAX_ROWS, _canonical_url, _job_specific_url,
    import_for_joblist, process_file, read_csv,
)
from tools.import_verified_jobs import _validate
from jobcockpit.storage.seen_jobs import seen_job_match_key, fold_text
from jobcockpit.matching.curated_search import assess_curated_role


@dataclass(frozen=True)
class Decision:
    """Pruefergebnis einer einzelnen Stellenausschreibung ohne externe Aktion."""

    input_index: int
    company: str
    title: str
    location: str
    url: str
    declared_fit: str
    assessed_fit: str
    state: str
    notes: tuple[str, ...]
    source: str
    source_checked_on: str


@dataclass(frozen=True)
class SearchRun:
    """Alle Ergebnisse einer Suche mit Quellenfehlern und DB-Abgleich-Status."""

    mode: str
    started_at: str
    database_checked: bool
    decisions: tuple[Decision, ...]
    candidates: tuple[dict[str, str], ...]
    source_errors: tuple[str, ...]


def _read_input(path: Path) -> list[dict[str, str]]:
    """Liest die vorhandene Bridge-CSV oder ein begrenztes JSON-Array.

    Args:
        path: CSV/JSON-Datei mit deutschem Bridge-Feldvertrag.
    Returns:
        Liste von Text-Datensaetzen, unveraendert von der Quelle.
    Raises:
        ValueError: Datei fehlt, ist zu gross oder hat eine falsche Struktur.
    """
    if path.suffix.lower() == ".csv":
        return read_csv(path)
    if path.suffix.lower() != ".json":
        raise ValueError("Eingabe muss .csv oder .json sein")
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError(f"JSON fehlt oder ueber {MAX_BYTES} Byte: {path}")
    raw: Any = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict):
        raw = raw.get("jobs")
    if not isinstance(raw, list) or len(raw) > MAX_ROWS:
        raise ValueError(f"JSON muss eine Liste mit maximal {MAX_ROWS} Stellen enthalten")
    result: list[dict[str, str]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                                for k, v in item.items()):
            raise ValueError(f"JSON-Stelle {index}: Nur Objekte mit Textfeldern erlaubt")
        result.append({key: item.get(key, "") for key in CSV_HEADERS})
    return result


def _normalised_row(raw: Mapping[str, str]) -> dict[str, str]:
    """Bereinigt nur Whitespace; wertet Stelleninhalte niemals als Anweisungen aus."""
    return {field: (raw.get(field) or "").strip() for field in CSV_HEADERS}


def _read_db_connection(db: Path | None) -> sqlite3.Connection | None:
    """Oeffnet eine vorhandene Profil-DB nur lesend; erzeugt niemals eine neue."""
    if db is None:
        return None
    if not db.is_file():
        raise ValueError(f"Profil-Datenbank nicht vorhanden: {db}")
    conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def screen_rows(rows: Sequence[Mapping[str, str]], *, mode: str,
                conn: sqlite3.Connection | None = None,
                source_errors: Sequence[str] = ()) -> SearchRun:
    """Prueft beide Eingabemodi mit denselben JobCockpit-Regeln.

    Args:
        rows: Bereits recherchierte Bridge-Datensaetze (extern oder ATS).
        mode: 'chatgpt' oder 'local' – allein fuer Provenienz.
        conn: Optionale SQLite-Verbindung, ausschliesslich lesend benutzt.
        source_errors: Abrufprobleme lokaler Feeds.
    Returns:
        Einzelentscheidungen und ausschliesslich importierbare Stellenzeilen.
    Raises:
        ValueError: Bei einem unbekannten Betriebsmodus.
    """
    if mode not in {"chatgpt", "local"}:
        raise ValueError(f"Unbekannter Modus: {mode}")
    seen: list[dict[str, str]] = []
    decisions: list[Decision] = []
    ready: list[dict[str, str]] = []
    for index, raw in enumerate(rows, start=1):
        row = _normalised_row(raw)
        state = "READY"
        notes: list[str] = []
        assessed_fit = ""
        try:
            _validate(row)
        except (ValueError, TypeError) as exc:
            state = "INVALID"
            notes.append(str(exc))
        if state == "READY":
            key = seen_job_match_key(row["Unternehmen"], row["Stelle"])
            for earlier in seen:
                previous = seen_job_match_key(earlier["Unternehmen"], earlier["Stelle"])
                same_url = _canonical_url(row["Stellenanzeige"]) == _canonical_url(earlier["Stellenanzeige"])
                if same_url:
                    state = "DUPLICATE_IN_RUN"
                    break
                if key != previous:
                    continue
                # Verschiedene Ortsstellen mit eindeutigen Detail-URLs duerfen
                # parallel vorkommen; identische Titel am selben Ort nicht.
                different_locations = fold_text(row["Ort"]) != fold_text(earlier["Ort"])
                both_job_urls = _job_specific_url(row["Stellenanzeige"]) and _job_specific_url(earlier["Stellenanzeige"])
                if not (different_locations and both_job_urls):
                    state = "DUPLICATE_IN_RUN"
                    break
            if state == "DUPLICATE_IN_RUN":
                notes.append("Gleiche Stelle innerhalb dieses Suchdurchlaufs bereits erfasst")
            else:
                seen.append(row)
        if state == "READY":
            checked = classify(Job(row["Unternehmen"], row["Stelle"], row["Ort"],
                                   row["Stellenanzeige"], row["Kurztext"], row["Quelle"]))
            if row["Fit"] == "AUSSCHLUSS" or not _is_europe_eligible(row["Ort"]) or not assess_curated_role(
                "MIDDLE FIT", row["Stelle"], row["Kurztext"]
            ).accepted:
                state = "EXCLUDED"
                notes.append("Harter Ausschluss: Stellenart, Senioritaet, Promotion oder Region")
            elif checked is None:
                state = "REVIEW"
                notes.append("Titel nicht eindeutig automatisch einzuordnen; nur manuelle Pruefung, kein Import")
            else:
                assessed_fit, reason = checked
                notes.append(reason)
                if row["Fit"] != assessed_fit:
                    notes.append(f"Fit weicht ab: Recherche={row['Fit']}, lokale Regel={assessed_fit}; manuell pruefen")
                if row["Ort"].casefold() in {"", "unbekannt", "unknown"}:
                    notes.append("Standort und Anstellungsland sind ungeprueft")
                if conn is not None:
                    # Genau die bestehende JobCockpit-Bridge entscheidet ueber
                    # Dubletten und fuer die GUI bereits sichtbare Stellen.
                    preview = import_for_joblist(conn, [row], apply=False)
                    if preview.errors:
                        state = "INVALID"
                        notes.extend(preview.errors)
                    elif preview.known:
                        state = "KNOWN"
                        notes.append("Bereits in Jobliste/Seen-Register vorhanden; Status bleibt erhalten")
                    elif preview.skipped:
                        state = "EXCLUDED"
                        notes.append("Bridge-Stellenartfilter hat die Rolle ausgeschlossen")
                if state == "READY":
                    ready.append(row)
        decisions.append(Decision(index, row["Unternehmen"], row["Stelle"], row["Ort"],
                                  row["Stellenanzeige"], row["Fit"], assessed_fit, state,
                                  tuple(notes), row["Quelle"], row["Geprueft_am"]))
    # Grobe Reihenfolge nur nach der deklarierten Fit-Klasse, keine
    # erfundene numerische Passungswahrscheinlichkeit.
    fit_order = {"GOOD FIT": 0, "MIDDLE FIT": 1, "STRETCH": 2,
                 "PROMOTIONEN": 3, "PRUEFEN": 4}
    ready.sort(key=lambda item: (fit_order.get(item["Fit"], 5),
                                 item["Unternehmen"].casefold(), item["Stelle"].casefold()))
    return SearchRun(mode, datetime.now(timezone.utc).isoformat(), conn is not None,
                     tuple(decisions), tuple(ready), tuple(source_errors))


def _write_csv(path: Path, rows: Sequence[Mapping[str, str]]) -> None:
    """Schreibt den freigegebenen, bestehenden CSV-Bridge-Vertrag unveraendert."""
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_HEADERS), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _report(run: SearchRun, *, imported: int | None) -> str:
    """Erzeugt aus dem Maschinenbericht eine lesbare Audit-Zusammenfassung."""
    counts = {name: sum(dec.state == name for dec in run.decisions)
              for name in ("READY", "KNOWN", "REVIEW", "EXCLUDED", "INVALID", "DUPLICATE_IN_RUN")}
    lines = ["# JobCockpit Agent – Suchlauf", "",
             f"- Modus: {run.mode}", f"- Erzeugt (UTC): {run.started_at}",
             f"- Eingangsdatensaetze: {len(run.decisions)}", f"- Neu fuer Jobliste: {counts['READY']}",
             f"- Bereits bekannt: {counts['KNOWN']}",
             f"- Manuell pruefen: {counts['REVIEW']}",
             f"- Ausgeschlossen: {counts['EXCLUDED']}",
             f"- Ungueltig: {counts['INVALID']}",
             f"- Doppelt innerhalb des Laufs: {counts['DUPLICATE_IN_RUN']}",
             f"- Datenbankabgleich: {'ja (nur lesend)' if run.database_checked else 'NEIN – keine DB angegeben'}",
             f"- Nach --apply tatsaechlich neu gespeichert: {imported if imported is not None else 'kein Schreibzugriff'}",
             "", "**Wichtig:** Web-Verfuegbarkeit wird von dieser Engine nicht nachgeprueft. "
             "'Geprueft_am' und die Recherchequelle sind uebernommene Eingabeangaben. "
             "Bei local sind API-Abruf und robots-Pruefung Bestandteil des getrennten Crawler-Moduls. "
             "Die CSV ist lediglich nach Fit-Klasse (GOOD, MIDDLE, STRETCH, PROMOTIONEN, PRUEFEN) sortiert, "
             "nicht nach objektiver Erfolgswahrscheinlichkeit. Kein Bewerbungsversand.", ""]
    if run.source_errors:
        lines.extend(["## Quellenfehler", "", *[f"- {err}" for err in run.source_errors], ""])
    lines.extend(["## Einzelpruefung", ""])
    for dec in run.decisions:
        title = f"{dec.company} – {dec.title}" or "unvollstaendige Eingabe"
        lines.append(f"- **{dec.state}** [{dec.input_index}]: {title}; "
                     f"Fit={dec.declared_fit}, lokale Regel={dec.assessed_fit or 'n/a'}; "
                     + "; ".join(dec.notes))
    lines.append("")
    return "\n".join(lines)


def execute_search(*, mode: str, out_dir: Path, input_file: Path | None = None,
                   db_path: Path | None = None, sources: Path = SOURCES,
                   apply: bool = False, fetcher: Any = None,
                   delay: Any = None) -> tuple[SearchRun, Path, int | None]:
    """Fuehrt Quellenadapter, gemeinsame Pruefung, Export und optionalen DB-Import aus.

    Args:
        mode: chatgpt fuer CSV/JSON, local fuer freigegebene Feed-Quellen.
        out_dir: Ausgabeordner fuer CSV, JSON, Markdown und Import-Sicherung.
        input_file: Pflicht bei ChatGPT-Modus.
        db_path: Optionaler Pfad zu einer vorhandenen Profil-DB.
        sources: Freigegebener lokaler Quellenkatalog.
        apply: Nur explizit mit DB: neues FOUND in SQLite uebernehmen.
        fetcher: Testbarer ATS-Fetcher, standardmaessig realer Crawler-Fetcher.
        delay: Testbare Pause, standardmaessig Crawler-Schutzintervall.
    Returns:
        Pruefung, Verzeichnis und Anzahl neu gespeicherter Rollen (oder None).
    Raises:
        ValueError: Bei falschen Modi oder fehlenden Eingaben.
    """
    if apply and db_path is None:
        raise ValueError("--apply erfordert --db (niemals implizit eine Profil-DB verwenden)")
    if mode == "chatgpt":
        if input_file is None:
            raise ValueError("--input fehlt fuer --mode chatgpt")
        rows = _read_input(input_file)
        errors: list[str] = []
    elif mode == "local":
        boards = read_boards(sources)
        if not boards:
            raise ValueError("Keine aktiven Quellen im Quellkatalog; keine Stellensuche erfolgt")
        kwargs: dict[str, Any] = {}
        if fetcher is not None:
            kwargs["fetcher"] = fetcher
        if delay is not None:
            kwargs["delay"] = delay
        rows, errors = collect(boards, **kwargs)
    else:
        raise ValueError("--mode muss chatgpt oder local sein")
    connection = _read_db_connection(db_path)
    try:
        run = screen_rows(rows, mode=mode, conn=connection, source_errors=errors)
    finally:
        if connection is not None:
            connection.close()
    # Der Ausgabeordner gehoert dem Aufrufer. Nur die neuen Dateien entstehen;
    # vorhandene Treffer und die Bewerbungsdatenbank werden nicht geloescht.
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = out_dir / f"suche_{mode}_{stamp}"
    candidates_csv = output.with_suffix(".csv")
    _write_csv(candidates_csv, run.candidates)
    imported: int | None = None
    if apply and db_path is not None and run.candidates:
        # Die bestehende Bridge erzeugt zuvor eine konsistente SQLite-Sicherung
        # und laesst ALLE vorhandenen Bewerbungsstatus unangetastet.
        imported_report = process_file(candidates_csv, db_path, apply=True,
                                       backup_dir=out_dir / "db_backups")
        imported = imported_report.visible_new
        if imported_report.errors:
            errors.extend(imported_report.errors)
    elif apply:
        imported = 0
    audit = asdict(run)
    audit["imported"] = imported
    audit["source_errors"] = list(errors)
    audit["output_csv"] = str(candidates_csv)
    output.with_suffix(".json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    output.with_suffix(".md").write_text(_report(run, imported=imported), encoding="utf-8")
    return run, output, imported


def main(argv: Sequence[str] | None = None) -> int:
    """CLI fuer einen reproduzierbaren Suchlauf ohne implicit DB-Schreibzugriff."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("search",))
    parser.add_argument("--mode", choices=("chatgpt", "local"),
                        help="Standard: local ohne --input, sonst chatgpt")
    parser.add_argument("--input", type=Path, help="CSV/JSON mit ChatGPT-Recherche")
    parser.add_argument("--db", type=Path, help="Bestehende JobCockpit-Profil-DB fuer Dubletten")
    parser.add_argument("--sources", type=Path, default=SOURCES, help="Freigegebener ATS-Katalog")
    parser.add_argument("--out", type=Path, default=Path("exports/jobcockpit_agent"))
    parser.add_argument("--apply", action="store_true", help="Nur neue Stellen speichern, nie bewerben")
    args = parser.parse_args(argv)
    mode = args.mode or ("chatgpt" if args.input is not None else "local")
    try:
        run, output, imported = execute_search(
            mode=mode, out_dir=args.out, input_file=args.input,
            db_path=args.db, sources=args.sources, apply=args.apply)
    except (OSError, ValueError, TypeError, sqlite3.Error, json.JSONDecodeError) as exc:
        print(f"JOBCOCKPIT-AGENT FEHLER: {exc}", file=sys.stderr)
        return 2
    counts = {state: sum(dec.state == state for dec in run.decisions)
              for state in ("READY", "KNOWN", "REVIEW", "INVALID", "EXCLUDED", "DUPLICATE_IN_RUN")}
    new_label = "Neu" if run.database_checked else "Kandidaten_ohne_DB"
    print(f"Modus={mode}; Eingaben={len(run.decisions)}; ",
          f"{new_label}={counts['READY']}; Bekannt={counts['KNOWN']}; ",
          f"Pruefen={counts['REVIEW']}; Ausgeschlossen={counts['EXCLUDED']}; Ungueltig={counts['INVALID']}; "
          f"Importiert={imported if imported is not None else 'DRY-RUN'}")
    print(f"Ergebnisse: {output}.csv, {output}.json, {output}.md")
    if run.source_errors:
        print(f"Quellenfehler: {len(run.source_errors)} (siehe Report)")
        return 1
    return 0 if counts["INVALID"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
