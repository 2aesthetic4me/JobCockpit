"""Verstaendliche Rueckmeldung nach einem Crawl-Lauf (T52).

Der Nutzer sah nach dem Klick auf "Crawl starten" oft nur die kleine Zeile
"0 Quellen ok, 1 uebersprungen ..." im Fortschrittstext und wusste nicht,
wie es weitergeht. Dieses Modul haelt die reine, UI-freie und damit
deterministisch testbare Logik der Rueckmeldung:

* ``crawl_guidance`` uebersetzt Bericht und Quellenliste in handlungsfaehige
  Hinweise (Katalog importieren, Quellen freigeben, manuelle Linkliste bei
  blockierenden HTTP-Status, keine Quelle erfolgreich).
* ``crawl_result_notice`` baut daraus die mehrzeilige Zusammenfassung fuer
  den gut sichtbaren Hinweisbereich des Quellen-und-Crawl-Bereichs.

Es wird nichts erfunden und nichts geschrieben: die Funktionen werten nur
den vorhandenen ``CrawlRunReport``, die ``AdoptionOutcome``-Bilanz und die
Quellenliste aus.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from jobcockpit.domain.models import JobSource, SourceApproval
from jobcockpit.ingestion.crawl_adoption import AdoptionOutcome
from jobcockpit.ingestion.crawler.engine import CrawlRunReport, SourceStatus

#: HTTP-Status, die automatische Abrufe blockieren (T52: Hinweis auf manuell).
BLOCKING_HTTP_STATUSES: tuple[str, ...] = ("401", "403", "429")

#: Suchmuster fuer die Fehlermeldungen des Fetchers ("HTTP-Status 403 beim ...").
_BLOCKING_STATUS_RE = re.compile(
    r"HTTP-Status (?:%s)\b" % "|".join(BLOCKING_HTTP_STATUSES)
)

#: Hinweis, wenn ueberhaupt keine crawlbare Quelle existiert (T52-Schritt 1).
HINT_NO_CRAWLABLE_SOURCE: str = (
    "Es gibt keine crawlbare Quelle. Katalog importieren und automatische "
    "Quellen freigeben."
)

#: Hinweis, wenn Quellen im Status "vorgeschlagen" auf die Freigabe warten.
HINT_PROPOSED_SUFFIX: str = (
    "Quelle(n) warten auf die Freigabe ueber den Knopf "
    "'Alle automatischen Quellen freigeben'."
)

#: Hinweis bei blockierenden HTTP-Status (401/403/429) einer Quelle.
HINT_BLOCKED_SOURCE: str = (
    "Seite blockiert automatische Abrufe. Quelle auf 'manuell' stellen und "
    "über die Linkliste im Browser öffnen."
)

#: Hinweis, wenn der Lauf keine einzige Quelle erfolgreich abrief.
HINT_NO_SOURCE_OK: str = (
    "Keine Quelle konnte erfolgreich abgerufen werden. Die Gründe stehen "
    "in der Tabelle pro Quelle; häufig fehlen eine Freigabe oder der "
    "Katalog-Import."
)

#: Hinweis darauf, wo neu uebernommene Stellen zu finden sind (T52-Schritt 2).
HINT_FILTER_NEU_GEFUNDEN: str = (
    "Neu übernommene Stellen sind über den Filter 'Neu gefunden' erreichbar."
)


def _report_texts(report: CrawlRunReport) -> list[str]:
    """Sammelt alle Freitexte (Skip-Gründe und Warnungen) des Berichts.

    Args:
        report: Bericht eines abgeschlossenen Crawl-Laufs.

    Returns:
        Liste nicht leerer Textfragmente in Quellenreihenfolge.
    """
    texts: list[str] = []
    for source_report in report.reports:
        if source_report.skip_reason:
            texts.append(source_report.skip_reason)
        texts.extend(source_report.warnings)
    return texts


def crawl_guidance(
    report: CrawlRunReport, sources: Sequence[JobSource]
) -> list[str]:
    """Uebersetzt den Crawl-Lauf in handlungsfaehige Hinweise (T52).

    Regeln:
    * Keine aktive, freigegebene, crawlbare Quelle: Katalog-Hinweis.
    * Quellen im Status "vorgeschlagen": Anzahl plus Verweis auf den
      Freigabe-Knopf.
    * Der Bericht meldet HTTP 401, 403 oder 429: Hinweis auf den manuellen
      Weg ueber die Linkliste.
    * Der Lauf hat Quellen, aber keine einzige endete erfolgreich: deutlicher
      Hinweis — nur wenn nicht schon der Blockier-Hinweis greift.

    Ein Bericht mit erfolgreichen Quellen und Treffern erzeugt keine Warn-
    hinweise.

    Args:
        report: Bericht des (abgeschlossenen oder leeren) Crawl-Laufs.
        sources: Alle Quellen der Liste, nicht nur die crawlbaren.

    Returns:
        Liste der Hinweise in Reihenfolge ihrer Regeln; leer bei normalem
        Erfolg.
    """
    hints: list[str] = []
    if not any(source.is_crawlable for source in sources):
        hints.append(HINT_NO_CRAWLABLE_SOURCE)
    proposed = sum(
        1
        for source in sources
        if source.approval_status is SourceApproval.VORGESCHLAGEN
    )
    if proposed:
        hints.append(f"{proposed} {HINT_PROPOSED_SUFFIX}")
    blocked = any(
        _BLOCKING_STATUS_RE.search(text) for text in _report_texts(report)
    )
    if blocked:
        hints.append(HINT_BLOCKED_SOURCE)
    elif report.reports and not any(
        source_report.status is SourceStatus.OK for source_report in report.reports
    ):
        hints.append(HINT_NO_SOURCE_OK)
    return hints


def crawl_result_notice(
    report: CrawlRunReport,
    adoption: AdoptionOutcome | None,
    guidance: Sequence[str],
) -> list[str]:
    """Baut die mehrzeilige Ergebnis-Zusammenfassung fuer den Hinweisbereich.

    Der erste Block zaehlt die Uebernahme auf (x neu uebernommen, y bekannt,
    z nicht passend) und verweist bei neu uebernommenen Stellen auf den
    Filter "Neu gefunden". Stellen, die wegen ihrer Stellenart (Praktikum,
    Ausbildung, Duales Studium) nicht uebernommen wurden, kommen als
    eigener Teil dazu. Danach folgen die Hinweise aus ``crawl_guidance``.

    Args:
        report: Bericht des abgeschlossenen Crawl-Laufs.
        adoption: Uebernahme-Bilanz des Presenters oder None (z. B. nach
            einem Lauf ohne jede Quelle).
        guidance: Hinweise aus ``crawl_guidance``.

    Returns:
        Zeilen fur den Hinweisbereich; mindestens eine Zeile.
    """
    lines: list[str] = []
    if adoption is not None:
        parts = [
            f"{adoption.created} neu übernommen",
            f"{adoption.known} bekannt",
            f"{adoption.unmatched} nicht passend",
        ]
        if adoption.excluded:
            parts.append(f"{adoption.excluded} ausgeschlossen (Stellenart)")
        lines.append(", ".join(parts) + ".")
        if adoption.created > 0:
            lines.append(HINT_FILTER_NEU_GEFUNDEN)
    elif report.reports:
        lines.append(
            f"{report.found_total} Stellen gefunden; Übernahme-Bilanz nicht "
            "verfügbar."
        )
    lines.extend(guidance)
    if not lines:
        lines.append("Crawl-Lauf beendet; keine Quelle hat Ergebnisse geliefert.")
    return lines
