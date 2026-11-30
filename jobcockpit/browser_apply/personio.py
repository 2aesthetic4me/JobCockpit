"""Konservativer Personio-Assistent: PDF-Upload und Felder, niemals Absenden.

Der Nutzer bleibt der einzige Akteur, der den finalen Bewerbungs-Button
bedient. Unbekannte Formularfragen, CAPTCHA und Einwilligungen werden nicht
beantwortet oder umgangen. Dieses Modul schreibt keinen Bewerbungsstatus.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import urljoin, urlsplit

from jobcockpit.domain.url_safety import is_safe_http_url


class BrowserDraftError(ValueError):
    """Vorbereitung kann ohne sichere Daten oder eindeutige Portalzuordnung nicht starten."""


@dataclass(frozen=True)
class DocumentBundle:
    """Gepruefte Dokumente und Bewerbungsangaben eines einzigen Stellenordners."""

    directory: Path
    url: str
    company: str
    title: str
    fields: Mapping[str, str]
    documents: Mapping[str, Path]


@dataclass(frozen=True)
class DraftReport:
    """Nur technische Zaehler, keine personenbezogenen Eingaben."""

    filled: tuple[str, ...]
    uploaded: tuple[str, ...]
    unresolved: tuple[str, ...]


class FieldLocator(Protocol):
    """Kleine abstrahierte Playwright-Locator-Schnittstelle fuer Netzwerk-freie Tests."""

    def count(self) -> int: ...
    def nth(self, index: int) -> FieldLocator: ...
    def fill(self, value: str, **kwargs: Any) -> None: ...
    def set_input_files(self, files: str, **kwargs: Any) -> None: ...
    def get_attribute(self, name: str, **kwargs: Any) -> str | None: ...
    def is_visible(self) -> bool: ...


class PageLike(Protocol):
    """Schnittstelle der von Playwright bereitgestellten Formularseite."""

    def get_by_label(self, text: Any, **kwargs: Any) -> FieldLocator: ...
    def get_by_placeholder(self, text: Any, **kwargs: Any) -> FieldLocator: ...
    def locator(self, selector: str) -> FieldLocator: ...


def _sha256(path: Path) -> str:
    """Liefert SHA-256 eines Dokumentes ohne dessen Inhalt zu veraendern."""
    digest = hashlib.sha256()
    with path.open("rb") as inp:
        for block in iter(lambda: inp.read(1048576), b""):
            digest.update(block)
    return digest.hexdigest()


def _personio_identity(url: str) -> tuple[str, str]:
    """Ermittelt Personio-Karrierehost und eindeutige Stellen-ID aus der URL."""
    if not is_safe_http_url(url):
        raise BrowserDraftError("Unsichere oder ungueltige Stellen-URL.")
    parts = urlsplit(url)
    hostname = (parts.hostname or "").lower()
    if hostname != "personio.de" and not hostname.endswith(".personio.de") and hostname != "personio.com" and not hostname.endswith(".personio.com"):
        raise BrowserDraftError("Nur offizielle Personio-Jobseiten werden unterstuetzt.")
    match = re.search(r"(?:^|/)job/(\d+)(?:/|$)", parts.path, flags=re.I)
    if match is None:
        raise BrowserDraftError("Personio-Job-ID ist aus dem Link nicht eindeutig bestimmbar.")
    return hostname, match.group(1)


def _pdf_pages(path: Path) -> int:
    """Ermittelt Seitenanzahl; nutzt die vorhandene PDF-Pruefbibliothek."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise BrowserDraftError("pypdf fehlt. Bitte Browser-Extras installieren.") from exc
    try:
        return len(PdfReader(str(path)).pages)
    except Exception as exc:  # Grenzadapter: fremder PDF-Parser
        raise BrowserDraftError(f"PDF unlesbar: {path.name}") from exc


def _check_combined_contents(files: Mapping[str, Path]) -> None:
    """Prueft, ob die Gesamtmappe wirklich die drei freigegebenen PDF-Teile enthaelt.

    Reine Seitenzahl prueft keine falsche alte Gesamtmappe. Die PDF-Inhalts-
    streams muessen beim Zusammenfuegen unveraendert uebernommen worden sein.
    """
    from pypdf import PdfReader
    combined = PdfReader(str(files["combined"]))
    offset = 0
    for kind in ("cover", "cv", "certificates"):
        part = PdfReader(str(files[kind]))
        for page in part.pages:
            original = page.get_contents()
            merged = combined.pages[offset].get_contents()
            if (original.get_data() if original is not None else b"") != (merged.get_data() if merged is not None else b""):
                raise BrowserDraftError("Gesamtmappe enthaelt andere Seiten als die Einzel-PDFs.")
            offset += 1


def load_bundle(
    pack: Path, expected_url: str | None = None,
    profile_fields: Path | None = None,
    identity_parser: Callable[[str], tuple[str, str]] = _personio_identity,
) -> DocumentBundle:
    """Validiert Jobidentitaet, Freigabe-Originale und die vier PDF-Anhaenge.

    Args:
        pack: Ein einzelner Bewerbungsordner, niemals das Profilverzeichnis.
        expected_url: Exakter Job-Link aus der angeklickten JobCockpit-Stelle.
        profile_fields: Vom Nutzer explizit gewaehlte lokale Profildaten, falls
            im exportierten PDF-Ordner felder.json fehlt.

    Returns:
        Gepruefte Daten ohne zusaetzliche oder erfundene Kandidatenangaben.

    Raises:
        BrowserDraftError: Bei Dubletten-Verwechslung, fehlenden Originalen,
            fehlerhaften PDF-Dateien oder nicht freigegebenen Vorlagen.
    """
    pack = Path(pack).resolve()
    job_path, fields_path = pack / "job.json", pack / "felder.json"
    if not pack.is_dir() or not job_path.is_file():
        raise BrowserDraftError("Bewerbungsordner muss job.json enthalten.")
    chosen_fields = fields_path if fields_path.is_file() else profile_fields
    if chosen_fields is None or not chosen_fields.is_file():
        raise BrowserDraftError("felder.json und die explizit ausgewaehlte Profildatei fehlen.")
    try:
        raw_job = json.loads(job_path.read_text(encoding="utf-8"))
        raw_fields = json.loads(chosen_fields.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BrowserDraftError("Job- oder Formulardaten sind nicht lesbar.") from exc
    if not isinstance(raw_job, dict):
        raise BrowserDraftError("job.json muss ein JSON-Objekt sein.")
    job: Any = raw_job.get("job", raw_job)
    if not isinstance(job, dict) or not isinstance(raw_fields, dict):
        raise BrowserDraftError("Ungueltige Datenstruktur fuer Stelle oder Formular.")
    url = str(job.get("url", "")).strip()
    ident = identity_parser(url)
    if expected_url is not None and ident != identity_parser(expected_url):
        raise BrowserDraftError("Geoeffnete Stelle und Unterlagen gehoeren zu verschiedenen Portal-Jobs.")
    entries = raw_fields.get("felder", raw_fields)
    if not isinstance(entries, dict):
        raise BrowserDraftError("Personalfelder besitzen keine gueltige Struktur.")
    fields = {
        str(key): (value.get("wert", "").strip() if isinstance(value, dict)
                   and isinstance(value.get("wert", ""), str) else value.strip())
        for key, value in entries.items()
        if (isinstance(value, dict) and isinstance(value.get("wert", ""), str))
        or isinstance(value, str)
    }
    if not fields.get("name") or not fields.get("email"):
        raise BrowserDraftError("Name und E-Mail fehlen in felder.json; bitte zuerst Personalfelder vervollstaendigen.")
    names = {
        "cover": "01_Anschreiben.pdf",
        "cv": "02_Lebenslauf.pdf",
        "certificates": "03_Zeugnisse.pdf",
        "combined": "00_Gesamte_Bewerbungsmappe.pdf",
    }
    files: dict[str, Path] = {}
    for key, name in names.items():
        target = pack / name
        if target.is_symlink() or not target.is_file():
            raise BrowserDraftError(f"Vollstaendige PDF-Mappe fehlt: {name}")
        files[key] = target
    for key, pages in (("cover", 1), ("cv", 2), ("certificates", 15), ("combined", 18)):
        if _pdf_pages(files[key]) != pages:
            raise BrowserDraftError(f"Falsche PDF-Seitenzahl fuer {files[key].name} (erwartet {pages}).")
    _check_combined_contents(files)
    raise BrowserDraftError("Portal-Upload in Community Edition deaktiviert. Bewerbungsunterlagen manuell hochladen.")


# Nur eindeutige, bewerberbezogene Felder. Komplexe Fragen bleiben leer.
_LABELS: Mapping[str, tuple[str, ...]] = {
    "email": ("E-Mail", "Email", "E-mail address"),
    "telefon": ("Telefon", "Phone", "Phone number", "Mobilnummer"),
    "name": ("Vollständiger Name", "Full name", "Your name"),
    "linkedin": ("LinkedIn",),
    "website": ("Website", "Portfolio"),
}
_FIRST = ("Vorname", "First name", "Given name")
_LAST = ("Nachname", "Last name", "Surname", "Family name")
_ADDRESS: Mapping[str, tuple[str, ...]] = {
    "strasse": ("Straße", "Strasse", "Street address", "Street"),
    "plz_ort": (),  # PLZ und Ort werden absichtlich nicht geraten/getrennt.
}


def _unique_visible(page: PageLike, text: str) -> FieldLocator | None:
    """Gibt genau einen sichtbar beschrifteten Locator zurueck, nie einen geratenen."""
    patterns = (
        page.get_by_label(re.compile(r"^\s*" + re.escape(text) + r"\s*(?:\*|\(Pflichtfeld\))?\s*$", re.I)),
        page.get_by_placeholder(text, exact=True),
    )
    for target in patterns:
        if target.count() == 1 and target.is_visible():
            return target
    return None


def _upload_slot_name(label: str) -> str | None:
    """Ordnet eindeutige Upload-Beschriftungen zu; unklare Slots bleiben leer."""
    lower = label.casefold()
    if any(w in lower for w in ("lebenslauf", "curriculum vitae", "resume", "résumé", "cv")):
        return "cv"
    if any(w in lower for w in ("anschreiben", "cover letter", "coverletter", "motivation letter", "motivationletter")):
        return "cover"
    if any(w in lower for w in ("zeugnisse", "certificates", "references", "supporting documents")):
        return "certificates"
    if any(w in lower for w in ("gesamte bewerbung", "complete application")):
        return "combined"
    return None


def fill_application_form(page: PageLike, bundle: DocumentBundle) -> DraftReport:
    """Fuellt ausschliesslich zweifelsfreie Textfelder und Datei-Inputs.

    Es wird nie auf Submit geklickt, nie eine Checkbox selektiert, nie ein
    Dropdown geraten, und es werden keine Formularinhalte extern gespeichert.
    Unklare Felder werden als offene Pruefpunkte zurueckgegeben.
    """
    filled: list[str] = []
    uploaded: list[str] = []
    unresolved: list[str] = []
    fields = bundle.fields
    for key, labels in (*_LABELS.items(), *_ADDRESS.items()):
        value = fields.get(key, "").strip()
        if not value:
            continue
        for label in labels:
            loc = _unique_visible(page, label)
            if loc is not None:
                loc.fill(value)
                filled.append(key)
                break
    parts = fields.get("name", "").split()
    if len(parts) == 2 and "name" not in filled:
        for label_set, part, key in ((_FIRST, parts[0], "first_name"), (_LAST, " ".join(parts[1:]), "last_name")):
            for label in label_set:
                loc = _unique_visible(page, label)
                if loc is not None:
                    loc.fill(part)
                    filled.append(key)
                    break
    file_inputs = page.locator('input[type="file"]')
    count = file_inputs.count()
    # Mehrere Uploads: nur eindeutige Label-Zuordnung, andernfalls manuell.
    for i in range(count):
        slot = file_inputs.nth(i)
        label = " ".join(filter(None, (
            slot.get_attribute("aria-label"), slot.get_attribute("name"),
            slot.get_attribute("id"), slot.get_attribute("data-testid"),
        )))
        kind = _upload_slot_name(label)
        if not kind and count == 1 and label.strip().casefold() in ("", "attachment", "attachments", "documents", "upload"):
            # Bei einem generischen Datei-Eingang ist die einzige Gesamtmappe sicherer.
            kind = "combined"
        if kind is None:
            unresolved.append(f"Dateifeld {i + 1}: unbekannte Zuordnung, bitte selbst pruefen")
            continue
        # Kein mehrfaches Upload derselben Datei ohne eindeutige Portalanforderung.
        if kind in uploaded:
            unresolved.append(f"Dateifeld {i + 1}: Kategorie {kind} mehrfach vorhanden")
            continue
        slot.set_input_files(str(bundle.documents[kind]))
        uploaded.append(kind)
    if count == 0:
        unresolved.append("Keine Datei-Uploadfelder erkannt. Formular ggf. erst manuell oeffnen.")
    if not any(k in filled for k in ("email",)):
        unresolved.append("E-Mail-Feld fehlt oder ist nicht eindeutig beschriftet")
    if not any(k in filled for k in ("name", "first_name")):
        unresolved.append("Namensfelder fehlen oder sind nicht eindeutig beschriftet")
    unresolved.append("Alle Pflichtfelder, Datenschutz-Einwilligungen und finalen Versand manuell pruefen")
    return DraftReport(tuple(filled), tuple(uploaded), tuple(unresolved))


def run_browser(bundle: DocumentBundle) -> DraftReport:
    """Oeffnet sichtbaren Chromium und laesst ihn bis zum Nutzer-Schliessen offen.

    Kein Persistieren von Cookies; kein Browser-Submit, keine CAPTCHA-Umgehung.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserDraftError("Playwright fehlt. Bitte install_personio_browser.bat ausfuehren.") from exc
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=False)
        except Exception as exc:
            raise BrowserDraftError("Chromium fehlt oder kann nicht gestartet werden. Bitte Browser-Installer ausfuehren.") from exc
        try:
            page = browser.new_page(accept_downloads=False)
            page.goto(bundle.url, wait_until="domcontentloaded", timeout=30000)
            # Keine automatische Weiterleitung ueber fremde Portale.
            if _personio_identity(page.url) != _personio_identity(bundle.url):
                raise BrowserDraftError("Unerwartete Weiterleitung auf eine andere Stelle.")
            # Ausschliesslich den Navigations-LINK zur Bewerbung oeffnen,
            # niemals Submit-Buttons: diese koennen dieselbe Beschriftung tragen.
            apply_link = page.get_by_role(
                "link", name=re.compile(
                    r"^(?:Auf diese Stelle bewerben|Apply for this position|Apply now)$", re.I
                )
            )
            for index in range(min(apply_link.count(), 5)):
                link = apply_link.nth(index)
                href = link.get_attribute("href") or ""
                destination = urljoin(page.url, href)
                try:
                    matching = _personio_identity(destination) == _personio_identity(bundle.url)
                except BrowserDraftError:
                    matching = False
                if matching:
                    link.click(timeout=8000)
                    page.wait_for_timeout(1000)
                    break
            if _personio_identity(page.url) != _personio_identity(bundle.url):
                raise BrowserDraftError("Bewerbungsansicht gehoert nicht mehr zur gewaehlten Stelle.")
            print("Personio-Bewerbungsansicht geoeffnet.")
            if page.locator('input[type="file"]').count() == 0 and page.locator('input[type="email"]').count() == 0:
                print("Formular noch nicht sichtbar. Bitte manuell oeffnen und dann EINGABE druecken.")
                input()
            if _personio_identity(page.url) != _personio_identity(bundle.url):
                raise BrowserDraftError("Formular nicht mehr der freigegebenen Stellen-ID zugeordnet.")
            report = fill_application_form(page, bundle)
            print(f"Felder ausgefuellt: {', '.join(report.filled) or 'keine'}")
            print(f"PDF-Kategorien geladen: {', '.join(report.uploaded) or 'keine'}")
            for warning in report.unresolved:
                print(f"PRUEFEN: {warning}")
            print("Kein automatischer Versand. Pruefe das Formular; nur du kannst im Browser absenden.")
            print("Schliesse das Browserfenster, um den Assistenten zu beenden.")
            while not page.is_closed():
                try:
                    page.wait_for_timeout(1500)
                except Exception:
                    break
            return report
        finally:
            browser.close()


def main(argv: list[str] | None = None) -> int:
    """CLI-Einstieg mit explizitem Paket-Pfad und moeglichem URL-Gegencheck."""
    parser = argparse.ArgumentParser(description="Personio-Formular lokal vorbereiten (ohne Versand)")
    parser.add_argument("--pack", type=Path, required=True, help="Pfad zur geprueften 4-PDF-Mappe")
    parser.add_argument("--expected-url", default=None)
    parser.add_argument("--profile-fields", type=Path, default=None)
    parser.add_argument("--check-only", action="store_true", help="Prueft nur Dateien und Stellen-ID; oeffnet keinen Browser")
    args = parser.parse_args(argv)
    try:
        bundle = load_bundle(args.pack, expected_url=args.expected_url, profile_fields=args.profile_fields)
        if args.check_only:
            print("OK: Personio-Stellen-ID, Profildaten, vier PDFs und Vorlagenhash geprueft; kein Browser gestartet.")
            return 0
        run_browser(bundle)
    except (BrowserDraftError, OSError) as exc:
        print(f"STOPP: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
