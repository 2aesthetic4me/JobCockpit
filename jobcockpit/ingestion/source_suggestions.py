"""Quellenvorschlaege und Ertragsstatistik (T05, tasks/PHASE2.md).

PHASE2.md verlangt zwei zusammengehoerige, aber klar getrennte Faehigkeiten:

1. **Quellenvorschlaege**: Aus der Firmenliste (importierte Bewerbungen,
   Wunschfirmen) und den Suchprofilen werden *deterministisch* Kandidaten fuer
   Karriereseiten erzeugt (Firmenname/Webseite + typische Pfade wie
   ``/karriere``, ``/jobs``) und mit Begruendung als ``vorgeschlagen``
   abgelegt. Ohne Netzwerk, ohne LLM, ohne Seiteneingabe.
2. **Ertragsstatistik**: Die bereits gespeicherten Source-Laeufe
   (Tabelle ``search_runs``) werden pro Quelle zu 'Treffer pro Lauf'
   verdichtet; schwache Quellen werden *sichtbar* gemacht und ihre
   Deaktivierung nur *vorgeschlagen*.

Eiserne Grenze aus PHASE2.md: "Das Programm fuegt nie selbststaendig Quellen
zum Crawl hinzu. Der Nutzer entscheidet." Vorschlaege landen immer im Status
``vorgeschlagen`` (nicht crawlbar); die Ertragsanalyse aendert keine Quelle,
sie liefert nur Begruendungen fuer eine moegliche Deaktivierung.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from jobcockpit.domain.models import Company, JobSource, SourceOrigin
from jobcockpit.domain.search_profile import SearchProfile
from jobcockpit.ingestion.source_service import SourceService
from jobcockpit.storage.repository import SourceRunRepository

#: Typische Karriereseiten-Pfade (Pfad, Namensbestandteil) in Vorschlagsreihen-
#: folge. Bewusst kurz und deutsch/englisch gemischt, weil PHASE2.md genau
#: diese Beispiele nennt.
CAREER_PATHS: tuple[tuple[str, str], ...] = (
    ("/karriere", "Karriere"),
    ("/jobs", "Jobs"),
    ("/career", "Career"),
)

#: Standardlaeufe, bevor eine Quelle als 'zu schwach' gelten kann.
DEFAULT_MIN_RUNS = 3

#: Ab diesem Durchschnitt an Profil-Treffern pro Lauf gilt eine Quelle als
#: ertragreich; darunter wird die Deaktivierung vorgeschlagen.
DEFAULT_WEAK_THRESHOLD = 0.5


@dataclass(frozen=True)
class SourceSuggestion:
    """Ein noch nicht gespeicherter Quellen-Kandidat mit Begruendung.

    Attribute:
        name: Vorgeschlagener, eindeutiger Quellenname.
        base_url: Kandidaten-URL der Karriereseite.
        source_type: Vorgeschlagener Quellentyp (Standard ``html_list``).
        reason: Nachvollziehbare Begruendung fuer den Nutzer.
        company_name: Firmenname, aus dem der Vorschlag stammt.
    """

    name: str
    base_url: str
    source_type: str
    reason: str
    company_name: str


def _slugify(name: str) -> str:
    """Wandelt einen Firmennamen in einen konservativen Domain-Slug um.

    Args:
        name: Firmenname, z. B. 'Acme GmbH & Co. KG'.

    Returns:
        Kleingeschriebener Slug mit Bindestrichen ('acme-gmbh-co-kg');
        leerer String, wenn der Name keine alphanumerischen Zeichen hat.
    """
    slug_chars: list[str] = []
    for char in name.lower():
        if char.isalnum():
            slug_chars.append(char)
        elif slug_chars and slug_chars[-1] != "-":
            slug_chars.append("-")
    return "".join(slug_chars).strip("-")


def _root_url(website: str) -> str | None:
    """Liefert das Schema+Host-Stueck einer Webseite oder None.

    Args:
        website: Webseiten-URL der Firma.

    Returns:
        'schema://host' ohne Pfad, oder None, wenn keine http/https-URL mit
        Host vorliegt.
    """
    parsed = urlparse(website.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


class SourceSuggestionGenerator:
    """Erzeugt deterministisch Karriereseiten-Kandidaten aus der Firmenliste.

    Der Generator arbeitet ohne Netzwerk und ohne LLM: er haengt nur typische
    Pfade an bekannte Webseiten bzw. Karriereseiten und vermoeglicht sonst eine
    klar als Vermutung gekennzeichnete Domain aus dem Firmennamen. Gespeicherte
    Vorschlaege sind immer ``vorgeschlagen`` und damit nicht crawlbar.
    """

    def __init__(self, source_service: SourceService) -> None:
        """Initialisiert den Generator auf einem Quellen-Service.

        Args:
            source_service: Service fuer die Tabelle job_sources; er erzwingt
                die Freigaberegel (Vorschlag bleibt nicht crawlbar).
        """
        self._service = source_service

    def candidates(
        self,
        companies: list[Company],
        profiles: list[SearchProfile] | None = None,
    ) -> list[SourceSuggestion]:
        """Berechnet Kandidaten ohne zu speichern (reine Funktion).

        Args:
            companies: Firmenliste (Name, Webseite, Karriereseite).
            profiles: Suchprofile; nur aktive erhaehen einen Hinweis in der
                Begruendung. Leer ist erlaubt.

        Returns:
          Kandidaten in Firmenreihenfolge, nach URL dedupliziert; Firmen ohne
          verwertbaren Namen oder ohne jegliche URL-Grundlage werden
          uebersprungen.
        """
        profile_note = self._profile_note(profiles or [])
        known_urls = {
            (source.base_url or "").rstrip("/").lower()
            for source in self._service.list_sources()
            if source.base_url
        }
        seen: set[str] = set()
        result: list[SourceSuggestion] = []
        for company in companies:
            for suggestion in self._candidates_for(company, profile_note):
                key = suggestion.base_url.rstrip("/").lower()
                if key in seen or key in known_urls:
                    continue
                seen.add(key)
                result.append(suggestion)
        return result

    def store_candidates(
        self,
        companies: list[Company],
        profiles: list[SearchProfile] | None = None,
    ) -> list[JobSource]:
        """Speichert Kandidaten als ``vorgeschlagene`` Quellen.

        Args:
            companies: Firmenliste.
            profiles: Suchprofile fuer die Begruendung.

        Returns:
            Die neu angelegten Quellen (Status ``vorgeschlagen``); bereits
            vorhandene URLs werden nicht erneut angelegt.
        """
        created: list[JobSource] = []
        for suggestion in self.candidates(companies, profiles):
            source = self._service.create_source(
                name=suggestion.name,
                base_url=suggestion.base_url,
                source_type=suggestion.source_type,
                origin=SourceOrigin.VORSCHLAG,
                notes=suggestion.reason,
            )
            created.append(source)
        return created

    def _candidates_for(
        self, company: Company, profile_note: str
    ) -> list[SourceSuggestion]:
        """Erzeugt die Kandidaten einer einzelnen Firma.

        Args:
            company: Die Firma.
            profile_note: Vorbereiteter Suchprofil-Hinweis fuer die Begruendung.

        Returns:
            Null bis zwei Kandidaten (Karriereseite, sonst Webseite+Pfad,
            sonst Domain-Vermutung); leer ohne verwertbaren Firmennamen.
        """
        name = company.name.strip()
        if not name:
            return []
        suggestions: list[SourceSuggestion] = []
        career_root = _root_url(company.career_url or "") if company.career_url else None
        if career_root is not None:
            url = (company.career_url or "").strip()
            suggestions.append(
                SourceSuggestion(
                    name=f"Karriere {name}",
                    base_url=url,
                    source_type="html_list",
                    reason=(
                        f"Karriereseite laut Firmenliste ({name})."
                        f"{profile_note}"
                    ),
                    company_name=name,
                )
            )
            return suggestions

        site_root = _root_url(company.website or "") if company.website else None
        if site_root is not None:
            for path, label in CAREER_PATHS[:2]:
                url = urljoin(site_root + "/", path.lstrip("/"))
                suggestions.append(
                    SourceSuggestion(
                        name=f"{label} {name}",
                        base_url=url,
                        source_type="html_list",
                        reason=(
                            f"Webseite {site_root} plus typischer Pfad {path} "
                            f"({name}).{profile_note}"
                        ),
                        company_name=name,
                    )
                )
            return suggestions

        slug = _slugify(name)
        if slug:
            url = f"https://www.{slug}.de/karriere"
            suggestions.append(
                SourceSuggestion(
                    name=f"Karriere {name}",
                    base_url=url,
                    source_type="html_list",
                    reason=(
                        f"Domain-Vermutung aus Firmenname '{name}' "
                        f"(keine Webseite hinterlegt).{profile_note}"
                    ),
                    company_name=name,
                )
            )
        return suggestions

    @staticmethod
    def _profile_note(profiles: list[SearchProfile]) -> str:
        """Formuliert den Suchprofil-Hinweis fuer die Begruendung.

        Args:
            profiles: Suchprofile.

        Returns:
            ' Passend zu aktivem Suchprofil ...' oder leerer String.
        """
        active = [profile.name for profile in profiles if profile.active]
        if not active:
            return ""
        return " Passend zu aktivem Suchprofil: " + ", ".join(active) + "."


@dataclass(frozen=True)
class SourceYield:
    """Ertragsbilanz einer Quelle ueber ihre gespeicherten Laeufe.

    Attribute:
        source_id: Primerschluessel der Quelle.
        runs: Anzahl der Laeufe insgesamt.
        successful_runs: Laeufe mit Erfolgsmarkierung.
        found_total: Gefundene Aufnahmen ueber alle Laeufe.
        new_total: Neue Aufnahmen ueber alle Laeufe.
        interesting_total: Profil-Treffer ueber alle Laeufe.
        avg_interesting: Profil-Treffer pro Lauf (2 Nachkommastellen).
        weak: True, wenn die Quelle auf Grundlage genugender Laeufe schwach
            wirkt und eine Deaktivierung vorgeschlagen werden soll.
        reason: Begruendung fuer die Einstufung.
    """

    source_id: int
    runs: int
    successful_runs: int
    found_total: int
    new_total: int
    interesting_total: int
    avg_interesting: float
    weak: bool
    reason: str


class SourceYieldAnalyzer:
    """Wertet 'Treffer pro Lauf' aus und schlaegt Deaktivierung nur vor.

    Der Analyzer liest ausschliesslich die ``search_runs``-Laeufe und aendert
    keine Quelle. Eine Quelle gilt als schwach, wenn sie genugende Laeufe hat
    und im Schnitt zu wenige Profil-Treffer liefert oder durchgaengig
    fehlschlaegt. Die Entscheidung trifft immer der Nutzer.
    """

    def __init__(
        self,
        run_store: SourceRunRepository,
        *,
        min_runs: int = DEFAULT_MIN_RUNS,
        weak_threshold: float = DEFAULT_WEAK_THRESHOLD,
    ) -> None:
        """Initialisiert den Analyzer mit Auswertungsschwellen.

        Args:
            run_store: Repository fuer die Tabelle search_runs.
            min_runs: Mindestanzahl Laeufe, bevor eine Bewertung erfolgt.
            weak_threshold: Durchschnittliche Profil-Treffer pro Lauf, ab denen
                eine Quelle als ausreichend gilt.

        Raises:
            ValueError: Wenn min_runs < 1 oder weak_threshold < 0 ist.
        """
        if min_runs < 1:
            raise ValueError("min_runs muss mindestens 1 sein")
        if weak_threshold < 0:
            raise ValueError("weak_threshold darf nicht negativ sein")
        self._run_store = run_store
        self._min_runs = min_runs
        self._weak_threshold = weak_threshold

    def evaluate(self, source_id: int) -> SourceYield:
        """Berechnet die Ertragsbilanz einer Quelle.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Die Ertragsbilanz; ohne Laeufe ist ``weak`` False (keine Basis).

        Raises:
            RepositoryError: Bei SQL-Fehlern im Repository.
        """
        runs = self._run_store.list_runs(source_id)
        total = len(runs)
        successful = sum(1 for run in runs if run.success)
        found = sum(run.found_total for run in runs)
        new = sum(run.new_total for run in runs)
        interesting = sum(run.interesting_total for run in runs)
        average = round(interesting / total, 2) if total else 0.0
        if total < self._min_runs:
            weak = False
            reason = (
                f"Erst {total} Lauf/Laeufe; Bewertung fruehestens ab "
                f"{self._min_runs} Laeufen."
            )
        elif successful == 0:
            weak = True
            reason = (
                f"Alle {total} Laeufe fehlgeschlagen; Deaktivierung erwaegen."
            )
        elif average < self._weak_threshold:
            weak = True
            reason = (
                f"Nur {average} Profil-Treffer pro Lauf ueber {total} Laeufe "
                f"(Schwelle {self._weak_threshold}); Deaktivierung erwaegen."
            )
        else:
            weak = False
            reason = (
                f"{average} Profil-Treffer pro Lauf ueber {total} Laeufe; "
                "Quelle wirkt ertragreich."
            )
        return SourceYield(
            source_id=source_id,
            runs=total,
            successful_runs=successful,
            found_total=found,
            new_total=new,
            interesting_total=interesting,
            avg_interesting=average,
            weak=weak,
            reason=reason,
        )

    def deactivation_suggestions(
        self, sources: list[JobSource]
    ) -> list[SourceYield]:
        """Liefert die Ertragsbilanzen schwacher Quellen (nur Vorschlag).

        Args:
            sources: Zu pruefende Quellen.

        Returns:
            Bilanzen der Quellen mit ``weak=True``, in Quellenreihenfolge. Es
            wird keine Quelle veraendert; der Nutzer entscheidet.

        Raises:
            RepositoryError: Bei SQL-Fehlern im Repository.
        """
        suggestions: list[SourceYield] = []
        for source in sources:
            if source.id is None:
                continue
            balance = self.evaluate(source.id)
            if balance.weak:
                suggestions.append(balance)
        return suggestions
