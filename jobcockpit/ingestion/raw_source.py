"""Validierte Rohquellen der netzwerkfreien Aufnahme (I03).

Eine RawSource haelt die unveraenderte Rohquelle, die exakte URL, den Anbieter,
die Abrufzeit mit Zeitzone und den SHA-256-Fingerprint des Rohbytes-Inhalts.
Rohquelle und Normalisierung bleiben getrennt (AGENTS.md: Produktsicherheit).

Es wird ausschliesslich das Dateisystem gelesen; Netzwerk ist nicht erlaubt.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobcockpit.ingestion.exceptions import RawFileError, SourceValidationError


class SourceKind(Enum):
    """Art der Aufnahmequelle.

    Werte:
        MANUAL: direkt im Programm eingegebene strukturierte Daten.
        HTML_FILE: lokal gespeicherte HTML-Seite.
        JSON_FILE: lokal gespeicherte JSON-Datei.
    """

    MANUAL = "MANUAL"
    HTML_FILE = "HTML_FILE"
    JSON_FILE = "JSON_FILE"


# Erlaubte Dateiendungen je Quellart (Kleinschreibung).
_ALLOWED_SUFFIXES: dict[SourceKind, frozenset[str]] = {
    SourceKind.HTML_FILE: frozenset({".html", ".htm"}),
    SourceKind.JSON_FILE: frozenset({".json"}),
}

#: Obergrenze fuer Rohquelldateien in Bytes (R07-Finding L4): verhindert,
#: dass ein versehentlicher Import geheimer grosser Dateien den Speicher
#: fuellt. 10 MB decken gespeicherte Webseiten im MVP deutlich ab.
_MAX_SOURCE_BYTES = 10 * 1024 * 1024

# Meta-Charset-Deklaration in den ersten Bytes einer HTML-Datei.
_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset=["']?\s*([A-Za-z0-9][A-Za-z0-9_:.+-]*)""",
    re.IGNORECASE,
)


def compute_fingerprint(raw: bytes) -> str:
    """Berechnet den SHA-256-Fingerprint der Roobytes als Hex-Kette.

    Args:
        raw: Unveraenderte Roobytes der Quelle.

    Returns:
        64-stellige Hex-Zeichenkette des SHA-256-Hashwerts.
    """
    return hashlib.sha256(raw).hexdigest()


def validate_http_url(url: str, field_name: str = "url") -> str:
    """Prueft, dass die URL http/https mit Host ist, und gibt sie unveraendert zurueck.

    Args:
        url: Zu pruefende URL.
        field_name: Feldname fuer die Fehlermeldung.

    Returns:
        Die unveraenderte, gueltige URL.

    Raises:
        SourceValidationError: Wenn Schema oder Host fehlen.
    """
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise SourceValidationError(
            f"Ungueltige URL in '{field_name}': http/https mit Host erforderlich",
            details=repr(url),
        )
    return url


def validate_retrieved_at(retrieved_at: datetime) -> datetime:
    """Prueft, dass die Abrufzeit eine Zeitzone traegt.

    Args:
        retrieved_at: Zu pruefender Abrufzeitpunkt.

    Returns:
        Der unveraenderte Zeitpunkt.

    Raises:
        SourceValidationError: Wenn die Zeitzone fehlt (naives datetime).
    """
    if retrieved_at.tzinfo is None or retrieved_at.tzinfo.utcoffset(retrieved_at) is None:
        raise SourceValidationError(
            "Abrufzeit benoetigt eine Zeitzone (tz-bewusstes datetime)",
            details=str(retrieved_at),
        )
    return retrieved_at


def default_retrieved_at() -> datetime:
    """Liefert den aktuellen UTC-Zeitpunkt als tz-bewusstes datetime."""
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RawSource:
    """Unveraenderte Rohquelle mit Herkunftsnachweis.

    Attribute:
        kind: Art der Quelle (MANUAL, HTML_FILE, JSON_FILE).
        content: Unveraenderter Quelltext der Rohquelle.
        url: Exakte URL der Quelle (leer bei manueller Quelle ohne URL).
        provider: Anbieter/Name der Quelle.
        retrieved_at: Abrufzeit mit Zeitzone.
        fingerprint: SHA-256 der Roobytes als Hex-Kette.
        encoding: Beim Dateiimport verwendete Dekodierung (sonst None).
        file_path: Importierter Dateipfad (sonst None).
        warnings: Aufnahme-Warnungen (z. B. Encoding-Ersatz).
    """

    kind: SourceKind
    content: str
    url: str
    provider: str
    retrieved_at: datetime
    fingerprint: str
    encoding: str | None = None
    file_path: str | None = None
    warnings: tuple[str, ...] = ()


def decode_html_bytes(raw: bytes) -> tuple[str, str, list[str]]:
    """Dekodiert HTML-Roobytes moeglichst verlustfrei.

    Reihenfolge: UTF-8-BOM, deklariertes Meta-Charset, striktes UTF-8,
    Notrufschluessel cp1252 mit Warnung.

    Args:
        raw: Roobytes der HTML-Datei.

    Returns:
        Tuple aus Text, verwendetem Encoding und Warnungsliste.
    """
    warnings: list[str] = []
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig"), "utf-8-sig", warnings

    match = _META_CHARSET_RE.search(raw[:4096])
    if match is not None:
        declared = match.group(1).decode("ascii", errors="replace")
        try:
            return raw.decode(declared), declared, warnings
        except (LookupError, UnicodeDecodeError):
            warnings.append(
                f"dekliertes Encoding '{declared}' unbrauchbar; "
                "UTF-8-Ersatz mit Ersetzungszeichen"
            )
            return raw.decode("utf-8", errors="replace"), "utf-8", warnings

    try:
        return raw.decode("utf-8"), "utf-8", warnings
    except UnicodeDecodeError:
        warnings.append(
            "kein Encoding deklariert und UTF-8 fehlgeschlagen; cp1252-Ersatz"
        )
        return raw.decode("cp1252", errors="replace"), "cp1252", warnings


def _read_source_file(path: Path, kind: SourceKind) -> bytes:
    """Prueft Dateiexistenz, Endung und Nicht-Leere und liefert die Roobytes.

    Args:
        path: Pfad zur lokalen Quelldatei.
        kind: Erwartete Quellart (bestimmt erlaubte Endungen).

    Returns:
        Unveraenderte Roobytes der Datei.

    Raises:
        RawFileError: Wenn Datei fehlt, keine Datei ist, die falsche Endung
            hat, leer ist oder die Groessengrenze ueberschreitet.
    """
    if not path.is_file():
        raise RawFileError("Quelldatei existiert nicht", details=str(path))
    if path.suffix.lower() not in _ALLOWED_SUFFIXES[kind]:
        allowed = ", ".join(sorted(_ALLOWED_SUFFIXES[kind]))
        raise RawFileError(
            f"Dateiendung fuer {kind.value} nicht erlaubt (erlaubt: {allowed})",
            details=str(path),
        )
    size = path.stat().st_size
    if size > _MAX_SOURCE_BYTES:
        raise RawFileError(
            f"Quelldatei ueberschreitet {_MAX_SOURCE_BYTES} Bytes",
            details=f"{path} ({size} Bytes)",
        )
    raw = path.read_bytes()
    if not raw:
        raise RawFileError("Quelldatei ist leer", details=str(path))
    return raw


def manual_source(
    payload: dict[str, Any],
    url: str = "",
    provider: str = "",
    retrieved_at: datetime | None = None,
) -> RawSource:
    """Erzeugt eine RawSource aus manuell eingegebenen strukturierten Daten.

    Die Rohquelle ist die kanonische JSON-Serienisierung des Payloads
    (sortierte Schluessel), damit der Fingerprint reproduzierbar ist.

    Args:
        payload: Fachlicher Eingabe-Dict; muss nicht leer sein.
        url: Optionale exakte URL der manuellen Quelle.
        provider: Anbietername (Pflicht).
        retrieved_at: Abrufzeit; Default jetzt in UTC.

    Returns:
        Validierte, unveraenderte RawSource.

    Raises:
        SourceValidationError: Wenn payload leer, provider fehlt, URL ungueltig
            oder retrieved_at zeitzone-frei ist.
    """
    if not isinstance(payload, dict) or not payload:
        raise SourceValidationError(
            "manuelle Aufnahme benoetigt einen nicht-leeren Dict-Payload"
        )
    if not provider.strip():
        raise SourceValidationError("manuelle Aufnahme benoetigt einen Anbieter")
    moment = validate_retrieved_at(retrieved_at or default_retrieved_at())
    warnings: list[str] = []
    if url:
        validate_http_url(url)
    else:
        warnings.append("manuelle Quelle ohne URL erfasst")
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return RawSource(
        kind=SourceKind.MANUAL,
        content=content,
        url=url,
        provider=provider.strip(),
        retrieved_at=moment,
        fingerprint=compute_fingerprint(content.encode("utf-8")),
        warnings=tuple(warnings),
    )


def html_file_source(
    path: Path,
    url: str,
    provider: str,
    retrieved_at: datetime | None = None,
) -> RawSource:
    """Liest eine lokale HTML-Datei als unveraenderte RawSource.

    Args:
        path: Pfad zur .html/.htm-Datei.
        url: Exakte URL, von der die Datei stammt (Pflicht).
        provider: Anbietername (Pflicht).
        retrieved_at: Abrufzeit; Default jetzt in UTC.

    Returns:
        RawSource mit Originaltext, Encoding und Aufnahme-Warnungen.

    Raises:
        RawFileError: Wenn Datei fehlt/leer/falsche Endung.
        SourceValidationError: Wenn URL oder Anbieter fehlen bzw. die
            Abrufzeit keine Zeitzone traegt.
    """
    if not url:
        raise SourceValidationError(
            "HTML-Import benoetigt die exakte Quell-URL"
        )
    validate_http_url(url)
    if not provider.strip():
        raise SourceValidationError("HTML-Import benoetigt einen Anbieter")
    moment = validate_retrieved_at(retrieved_at or default_retrieved_at())
    raw = _read_source_file(path, SourceKind.HTML_FILE)
    text, encoding, warnings = decode_html_bytes(raw)
    return RawSource(
        kind=SourceKind.HTML_FILE,
        content=text,
        url=url,
        provider=provider.strip(),
        retrieved_at=moment,
        fingerprint=compute_fingerprint(raw),
        encoding=encoding,
        file_path=str(path),
        warnings=tuple(warnings),
    )


def json_file_source(
    path: Path,
    url: str,
    provider: str,
    retrieved_at: datetime | None = None,
) -> RawSource:
    """Liest eine lokale JSON-Datei als unveraenderte RawSource.

    Der JSON-Text wird unveraendert gesichert; die Struktur wird nur auf
    Parsebarkeit geprueft, nicht umgeformt.

    Args:
        path: Pfad zur .json-Datei.
        url: Exakte URL, von der die Datei stammt (Pflicht).
        provider: Anbietername (Pflicht).
        retrieved_at: Abrufzeit; Default jetzt in UTC.

    Returns:
        RawSource mit Originaltext.

    Raises:
        RawFileError: Wenn Datei fehlt/leer/falsche Endung oder das JSON nicht
            parsebar ist.
        SourceValidationError: Wenn URL oder Anbieter fehlen bzw. die
            Abrufzeit keine Zeitzone traegt.
    """
    if not url:
        raise SourceValidationError("JSON-Import benoetigt die exakte Quell-URL")
    validate_http_url(url)
    if not provider.strip():
        raise SourceValidationError("JSON-Import benoetigt einen Anbieter")
    moment = validate_retrieved_at(retrieved_at or default_retrieved_at())
    raw = _read_source_file(path, SourceKind.JSON_FILE)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RawFileError(
            "JSON-Datei ist kein gueltiges UTF-8", details=f"{path}: {exc}"
        ) from exc
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        raise RawFileError(
            "JSON-Datei ist nicht parsebar",
            details=f"{path}: Zeile {exc.lineno}, Spalte {exc.colno}: {exc.msg}",
        ) from exc
    return RawSource(
        kind=SourceKind.JSON_FILE,
        content=text,
        url=url,
        provider=provider.strip(),
        retrieved_at=moment,
        fingerprint=compute_fingerprint(raw),
        encoding="utf-8",
        file_path=str(path),
    )
