"""Hartes Eignungs-Gate vor jeder Bewertung (T06, tasks/PHASE2.md).

Das Gate entscheidet ueber genau sieben Ausschlussgruende, jeweils mit Grund
und Textstelle:

1. ``NICHT_VERIFIZIERT``: die exakte Anzeige ist nicht aktuell verifiziert.
2. ``FEHLENDER_NACHWEIS``: ein heute noch fehlender Abschluss oder Nachweis
   wird ausdruecklich verlangt (z. B. abgeschlossener Master).
3. ``FACHFREMDE_DISZIPLIN``: der Kern der Stelle ist eine fachfremde
   Disziplin (Schluesselwort-Gewichte sind konfigurierbare Daten).
4. ``SENIORITAET``: ausdruecklich 3+ Jahre Berufserfahrung, "mehrjaehrige
   Berufserfahrung" oder Senior/Principal/Expert verlangt wird, ausser der
   Text laesst Berufseinsteiger ausdruecklich zu. Jahreszahlen zaehlen nur,
   wenn in der Nahe ein Erfahrungsbegriff steht (kein Ausschluss bei
   "seit 30 Jahren am Markt" oder "auf 3 Jahre befristet").
5. ``BEREITS_BEKANNT``: die Stelle ist bereits gesehen, vorgemerkt, beworben,
   abgelehnt oder pausiert (Dublette per kanonischer URL, dann Firma plus
   normalisierter Titel; Spiegelungen zaehlen als dieselbe Stelle).
6. ``ROUTE_UNNUETZBAR``: die Bewerbungsroute ist defekt, abgelaufen oder nur
   eine generische Karriereseite.
7. ``ARBEITGEBER_AUSGESCHLOSSEN``: der Arbeitgeber steht auf der vom Nutzer
   gepflegten Ausschlussliste.

Mehrdeutige Formulierungen ("Master wuenschenswert", "bevorzugt") sind kein
Ausschluss, sondern erzeuen einen Pruef-Vermerk. Das Gate ist eine
deterministische Funktion ohne LLM-Anteil: ein LLM kann diese Entscheidung
niemals ueberstimmen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Optional, Protocol

from jobcockpit.domain.candidate_profile import CandidateProfile, fold
from jobcockpit.matching.application_route import (
    ApplicationRoute,
    RouteDetection,
    detect_route,
)
from jobcockpit.matching.profile_filter import normalize_text
from jobcockpit.matching.verification import (
    VerificationAssessment,
    assess_verification,
)

#: Normalisierungstabelle nach casefold() (wie in profile_filter).
_UMLAUT_FOLD = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
    }
)

#: Satzgrenzen fuer die Kontextbewertung von Pflicht und Wunsch.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")

#: "mindestens 3 Jahre", "3+ Jahre", "mehr als 3 Jahre", "mehrjaehrig".
_YEARS_RE = re.compile(
    r"(?:(?:mindestens|mehr(?: als)?|ueber|mind)\s+)?(\d{1,2})\s*\+?\s*"
    r"(?:jahre|jahren|jaehrig|jahrige)"
)

#: Erfahrungsbegriffe, die eine Jahresangabe als Anforderung ausweisen.
#: Der normalisierte Text ist gebruechlich (casefold + Umlautfaltung).
#: "erfahrung" wird ohne linke Wortgrenze gesucht, damit die deutschen
#: Komposita ("Berufserfahrung", "Praxiserfahrung", "Erfahrung") getroffen
#: werden; die rechte Grenze verhindert Teilwoerter wie "Erfahrungslevel".
#: Englische Anzeigen treffen ueber "experience" mit vollen Wortgrenzen.
_EXPERIENCE_KEYWORD_RE = re.compile(r"erfahrung(?!\w)|(?<!\w)experience(?!\w)")

#: Radius in Zeichen, in dem ein Erfahrungsbegriff eine Jahresangabe als
#: Erfahrungsforderung ausweist. Begruendung (T30): Jahreszahlen kommen in
#: Anzeigen vielfach ohne Erfahrungsbezug vor ("seit 30 Jahren am Markt",
#: "auf 3 Jahre befristet", "in den letzten 5 Jahren gewachsen"). Ohne ein
#: nahe Wort wie "Erfahrung" ist die Zahl keine Senioritaets-Anforderung,
#: und das Gate wuerde passende Stellen zu Unrecht ausschliessen.
_EXPERIENCE_CONTEXT_WINDOW = 40

#: Rechtsform-Suffixe, die bei Firmennamen den Kern verdecken (T30).
#: Der Arbeitgeber-Ausschluss vergleicht Namen ohne diese Suffixe, damit
#: "Siemens AG" gegen die Ausschlussliste "Siemens" trifft und ein blosses
#: "AG" nie eine ganze Firma ausschliesst.
_LEGAL_FORM_SUFFIXES = frozenset(
    {
        "ag",
        "gmbh",
        "mbh",
        "ug",
        "kg",
        "kgaa",
        "gbr",
        "e",
        "se",
        "stv",
        "eg",
        "ohg",
        "partg",
        "aktiengesellschaft",
        "kommanditgesellschaft",
        "haftungsbeschraenkt",
    }
)

#: Maximale Laenge einer Textstelle.
_MAX_EVIDENCE_CHARS = 400


class GateReason(Enum):
    """Die sieben Ausschlussgruende des harten Gates (PHASE2.md).

    Die Deklarationsreihenfolge ist die Pruefreihenfolge.
    """

    NICHT_VERIFIZIERT = "nicht verifiziert"
    FEHLENDER_NACHWEIS = "fehlender Abschluss oder Nachweis"
    FACHFREMDE_DISZIPLIN = "fachfremde Disziplin"
    SENIORITAET = "zu viel verlangte Berufserfahrung"
    BEREITS_BEKANNT = "bereits bekannt"
    ROUTE_UNNUETZBAR = "Bewerbungsroute unbrauchbar"
    ARBEITGEBER_AUSGESCHLOSSEN = "ausgeschlossener Arbeitgeber"


@dataclass(frozen=True)
class GateTerm:
    """Ein konfigurierbarer Schluesselwort-Begriff mit Gewicht.

    Attribute:
        term: Begriff (Wortgrenzen-Matching; Grosse, Kleinschreibung und
            Umlautschreibweise sind egal).
        weight: Gewicht fuer die Gewichtungssumme des Gates.
    """

    term: str
    weight: int = 1


@dataclass(frozen=True)
class KnownJobMatch:
    """Treffer in der Liste bereits bekannter Stellen.

    Attribute:
        matched_by: 'URL' bei kanonischer URL-Dublette, 'TITEL' bei Firma
            plus normalisiertem Titel.
        detail: Zusatzangabe, z. B. die gespeicherte Disposition.
    """

    matched_by: str
    detail: str = ""


class KnownJobLookup(Protocol):
    """Grenze zu bereits gesehenen, vorgemerkten oder beworbenen Stellen.

    Die Implementierung liegt ausserhalb dieses Moduls (adaptert auf die
    Tabelle ``seen_jobs``), damit das Gate speicherfrei bleibt.
    """

    def find_known(
        self, company: str, title: str, url: Optional[str]
    ) -> Optional[KnownJobMatch]:
        """Sucht die Stelle in der Liste bekannter Stellen.

        Args:
            company: Firmenname der Stelle.
            title: Stellentitel.
            url: Anzeige-URL oder None.

        Returns:
            KnownJobMatch bei einem Treffer, sonst None.
        """
        ...


@dataclass(frozen=True)
class GateRules:
    """Konfigurierbare Daten des harten Gates (PHASE2.md: nicht verdrahtet).

    Attribute:
        foreign_discipline_terms: Fachfremde Begriffe mit Gewicht.
        foreign_discipline_threshold: Ab dieser Gewichtssumme schliesst das
            Gate aus; ein Titel-Treffer zaehlt doppelt.
        degree_terms: Begriffe, die einen Abschluss bezeichnen.
        credential_terms: Begriffe, die einen Nachweis oder ein Zertifikat
            bezeichnen.
        completion_markers: Formulierungen, die einen abgeschlossenen
            Abschluss verlangen.
        mandatory_markers: Formulierungen einer ausdruecklichen Pflicht.
        optional_markers: Formulierungen einer bloessen Praeferenz; sie
            erzeuen nur einen Pruef-Vermerk.
        seniority_terms: Begriffe fuer Senioritaet oder mehrjaehrige
            Erfahrung.
        entry_level_terms: Formulierungen, die Berufseinsteiger ausdruecklich
            zulassen.
        min_required_experience_years: Ab dieser verlangten Jahreszahl greift
            der Senioritaets-Ausschluss.
        verification_max_age_hours: Maximale Alter einer Live-Verifikation.
    """

    foreign_discipline_terms: tuple[GateTerm, ...] = ()
    foreign_discipline_threshold: int = 4
    degree_terms: tuple[str, ...] = ()
    credential_terms: tuple[str, ...] = ()
    completion_markers: tuple[str, ...] = ()
    mandatory_markers: tuple[str, ...] = ()
    optional_markers: tuple[str, ...] = ()
    seniority_terms: tuple[str, ...] = ()
    entry_level_terms: tuple[str, ...] = ()
    min_required_experience_years: float = 3.0
    verification_max_age_hours: int = 72


def default_gate_rules() -> GateRules:
    """Liefert die voreingestellten Gate-Daten aus PHASE2.md.

    Returns:
        GateRules mit den dort genannten Begriffen und Gewichten. Jeder Wert
        ist konfigurierbar, indem ein eigenes GateRules-Objekt uebergeben
        wird.
    """
    return GateRules(
        foreign_discipline_terms=(
            GateTerm("Elektrotechnik", 3),
            GateTerm("Elektronik", 3),
            GateTerm("Leiterplatte", 3),
            GateTerm("Leiterplatten", 3),
            GateTerm("Embedded-Hardware", 3),
            GateTerm("Embedded", 2),
            GateTerm("HF-Technik", 2),
            GateTerm("Hochfrequenz", 2),
            GateTerm("Leistungselektronik", 3),
            GateTerm("Schaltplan", 2),
            GateTerm("Mikrocontroller", 3),
            GateTerm("PCB", 3),
        ),
        foreign_discipline_threshold=4,
        degree_terms=(
            "Master",
            "Masterarbeit",
            "Diplom",
            "Promotion",
            "PhD",
            "Doktor",
        ),
        credential_terms=("Pflichtzertifikat", "Zertifikat", "Sachkundenachweis"),
        completion_markers=(
            "abgeschlossen",
            "abgeschlossener",
            "abgeschlossene",
            "abschliessen",
            "erfolgreich beendet",
            "mit abschluss",
            "zum abschluss",
        ),
        mandatory_markers=(
            "zwingend",
            "voraussetzung",
            "erforderlich",
            "erforderlichen",
            "unbedingt",
            "unverzichtbar",
            "pflicht",
            "sie bringen mit",
            "benoetigen wir",
            "muss",
        ),
        optional_markers=(
            "wuenschenswert",
            "wünschenswert",
            "bevorzugt",
            "von vorteil",
            "idealerweise",
            "gerne",
            "plus",
            "willkommen",
            "von nutzen",
            "nicht zwingend",
            "auch ohne",
            "ideal",
        ),
        seniority_terms=(
            "mehrjaehrige Berufserfahrung",
            "mehrjährige Berufserfahrung",
            "Senior",
            "Principal",
            "Expert",
            "Lead",
        ),
        entry_level_terms=(
            "Berufseinsteiger",
            "Berufsanfaenger",
            "Entry-Level",
            "Absolvent",
            "Praktikant",
            "Trainee",
            "auch ohne Erfahrung",
            "erste Berufserfahrung",
        ),
        min_required_experience_years=3.0,
        verification_max_age_hours=72,
    )


@dataclass(frozen=True)
class GateInput:
    """Die zu pruefende Stelle in Rohtext-Form.

    Attribute:
        company: Arbeitgeber der Anzeige.
        title: Exakter Stellentitel.
        location: Einsatzort oder None.
        url: Anzeige-URL oder None.
        text: Gespeicherter, bereinigter Anzeigentext (untrusted).
        source_name: Name der Entdeckungsquelle oder None.
        verified_at: Letzte Live-Verifikation oder None.
        deadline: Bewerbungsfrist oder None.
        now: Referenzzeitpunkt fuer Verifikation und Frist (wird gesetzt,
            nicht 'jetzt' gelesen, damit das Ergebnis reproduzierbar ist).
    """

    company: str
    title: str
    location: Optional[str] = None
    url: Optional[str] = None
    text: str = ""
    source_name: Optional[str] = None
    verified_at: Optional[datetime] = None
    deadline: Optional[datetime] = None
    now: Optional[datetime] = None


@dataclass(frozen=True)
class GateFinding:
    """Ein festgestellter Ausschlussgrund mit Textstelle.

    Attribute:
        reason: Ausschlussgrund des Gates.
        message: Menschenlesbare Begruendung.
        evidence: Textstelle, URL oder Quellenangabe als Beleg.
    """

    reason: GateReason
    message: str
    evidence: str


@dataclass(frozen=True)
class ReviewFlag:
    """Ein Pruef-Vermerk fuer mehrdeutige Formulierungen.

    Attribute:
        topic: Worum es geht, z. B. 'Master'.
        message: Warum nur 'pruefen' und kein Ausschluss.
        evidence: Textstelle als Beleg.
    """

    topic: str
    message: str
    evidence: str


@dataclass(frozen=True)
class GateDecision:
    """Ergebnis des harten Gates.

    Attribute:
        passed: True nur ohne jeden Ausschlussgrund.
        findings: Alle gefundenen Ausschlussgruende in Pruefreihenfolge.
        review_flags: Pruef-Vermerke fuer mehrdeutige Formulierungen.
        verification: Bewertung der Live-Verifikation.
        route: Erkannte Bewerbungsroute.
    """

    passed: bool
    findings: tuple[GateFinding, ...]
    review_flags: tuple[ReviewFlag, ...] = ()
    verification: VerificationAssessment | None = None
    route: RouteDetection | None = None

    @property
    def exclusion_reason(self) -> str | None:
        """Der erste Ausschlussgrund als Text oder None bei bestandenem Gate."""
        if not self.findings:
            return None
        finding = self.findings[0]
        return f"{finding.reason.value}: {finding.message}"


class _AnalyzedText:
    """Normalisierter Anzeigentext mit Rueckabbildung auf den Rohtext.

    Die Normalisierung (casefold plus Umlautfaltung) kann Zeichenzahlen
    veraendern ('ae' statt 'aet'). Damit gefundene Positionen trotzdem als
    Original-Textstelle ausgegeben werden koennen, merkt diese Klasse fuer
    jedes normalisierte Zeichen den Index im Rohtext.
    """

    def __init__(self, original: str) -> None:
        """Baut die Normalisierung und die Positionsabbildung auf.

        Args:
            original: Rohtext der Anzeige.
        """
        self.original = original
        chars: list[str] = []
        positions: list[int] = []
        for index, char in enumerate(original):
            folded = char.casefold().translate(_UMLAUT_FOLD)
            for out_char in folded:
                chars.append(out_char)
                positions.append(index)
        self.normalized = "".join(chars)
        self._positions: tuple[int, ...] = tuple(positions)

    def find_term(self, term: str) -> Optional[re.Match[str]]:
        """Findet einen Begriff mit Wortgrenze im normalisierten Text.

        Args:
            term: Suchbegriff.

        Returns:
            Match oder None bei keinem Treffer.
        """
        parts = normalize_text(term).split()
        if not parts:
            return None
        body = r"\s+".join(re.escape(part) for part in parts)
        return re.search(rf"(?<!\w){body}(?!\w)", self.normalized)

    def find_marker(self, markers: tuple[str, ...]) -> tuple[str, int] | None:
        """Findet den ersten Marker im normalisierten Text.

        Args:
            markers: Kandidaten in fester Reihenfolge.

        Returns:
            Tuple aus Marker und Position im normalisierten Text oder None.
        """
        for marker in markers:
            needle = normalize_text(marker).strip()
            if not needle:
                continue
            position = self.normalized.find(needle)
            if position != -1:
                return marker, position
        return None

    def sentence_at(self, position: int) -> str:
        """Liefert die Original-Satzstelle um eine normalisierte Position.

        Args:
            position: Position im normalisierten Text.

        Returns:
            Der Satz aus dem Rohtext, auf maximal 400 Zeichen gekuerzt.
        """
        if not self._positions:
            return ""
        safe_position = max(0, min(position, len(self._positions) - 1))
        start = 0
        for match in _SENTENCE_SPLIT.finditer(self.normalized):
            if match.start() > safe_position:
                return self._slice_original(start, match.start())
            start = match.end()
        return self._slice_original(start, len(self.normalized))

    def _slice_original(self, norm_start: int, norm_end: int) -> str:
        """Uebersetzt ein normalisiertes Intervall in Rohtext.

        Args:
            norm_start: Anfangsposition im normalisierten Text.
            norm_end: Endposition (ausschliesslich) im normalisierten Text.

        Returns:
            Der entsprechende Rohtext, leer bei leerem Intervall.
        """
        if not self._positions or norm_end <= norm_start:
            return ""
        clamped_start = max(0, min(norm_start, len(self._positions) - 1))
        clamped_end = max(0, min(norm_end, len(self._positions)))
        original_start = self._positions[clamped_start]
        original_end = (
            self._positions[clamped_end - 1] + 1
            if clamped_end <= len(self._positions)
            else len(self.original)
        )
        return self.original[original_start:original_end].strip()[:_MAX_EVIDENCE_CHARS]


@dataclass(frozen=True)
class _YearsRequirement:
    """Gefundene Erfahrungsjahreszahl im Anzeigentext.

    Attribute:
        years: Verlangte Jahre.
        evidence: Original-Textstelle der Angabe.
    """

    years: float
    evidence: str


class EligibilityGate:
    """Deterministisches Eignungs-Gate mit sieben Ausschlussgruenden."""

    def __init__(
        self,
        rules: GateRules | None = None,
        known_lookup: KnownJobLookup | None = None,
    ) -> None:
        """Initialisiert das Gate mit Regeln und optionaler Bekanntliste.

        Args:
            rules: Gate-Daten; None verwendet ``default_gate_rules()``.
            known_lookup: Grenze zu bereits bekannten Stellen; None prueft
                nichts und schliesst ueber Grund 5 nie aus.
        """
        self._rules = rules if rules is not None else default_gate_rules()
        self._known_lookup = known_lookup

    @property
    def rules(self) -> GateRules:
        """Die aktiven Gate-Daten."""
        return self._rules

    def evaluate(
        self, job: GateInput, profile: CandidateProfile
    ) -> GateDecision:
        """Prueft eine Stelle gegen das harte Gate.

        Alle sieben Gruende werden gesammelt geprueft, damit die Meldung alle
        Probleme zeigt. Das Ergebnis haengt ausschliesslich von den Eingaben
        ab: kein LLM, kein Netzwerk, kein Zufall.

        Args:
            job: Die zu pruefende Stelle.
            profile: Kandidatenprofil mit Abschluessen, Erfahrung und
                ausgeschlossenen Arbeitgebern.

        Returns:
            GateDecision mit Ausschlussgruenden, Pruef-Vermerken sowie
            Verifikations- und Routenbewertung.
        """
        analyzed = _AnalyzedText(job.text)
        findings: list[GateFinding] = []
        review_flags: list[ReviewFlag] = []

        verification = assess_verification(
            url=job.url,
            source_name=job.source_name,
            verified_at=job.verified_at,
            now=job.now,
            max_age_hours=self._rules.verification_max_age_hours,
        )
        route = detect_route(url=job.url, page_text=job.text, deadline=job.deadline,
                             now=job.now)

        findings.extend(self._check_verification(verification))
        credential_findings, credential_flags = self._check_credentials(
            job, profile, analyzed
        )
        findings.extend(credential_findings)
        review_flags.extend(credential_flags)
        findings.extend(self._check_foreign_discipline(job, analyzed))
        seniority_findings, seniority_flags = self._check_seniority(
            job, profile, analyzed
        )
        findings.extend(seniority_findings)
        review_flags.extend(seniority_flags)
        findings.extend(self._check_already_known(job))
        findings.extend(self._check_route(route))
        findings.extend(self._check_excluded_employer(job, profile, analyzed))

        return GateDecision(
            passed=not findings,
            findings=tuple(findings),
            review_flags=tuple(review_flags),
            verification=verification,
            route=route,
        )

    def _check_verification(
        self, verification: VerificationAssessment
    ) -> tuple[GateFinding, ...]:
        """Grund 1: Anzeige ist nicht aktuell verifiziert.

        Args:
            verification: Bewertung der Live-Verifikation.

        Returns:
            Ein Finding bei fehlender Verifikation, sonst leer.
        """
        if verification.is_verified:
            return ()
        return (
            GateFinding(
                reason=GateReason.NICHT_VERIFIZIERT,
                message=verification.reason,
                evidence=verification.proof_url or "keine Nachweis-URL",
            ),
        )

    def _check_credentials(
        self, job: GateInput, profile: CandidateProfile, analyzed: _AnalyzedText
    ) -> tuple[tuple[GateFinding, ...], tuple[ReviewFlag, ...]]:
        """Grund 2: heute fehlender Abschluss oder Nachweis als Pflicht.

        Args:
            job: Die zu pruefende Stelle.
            profile: Das Kandidatenprofil.
            analyzed: Normalisierter Anzeigentext mit Positionsabbildung.

        Returns:
            Tuple aus Ausschlussgruenden und Pruef-Vermerken.
        """
        findings: list[GateFinding] = []
        flags: list[ReviewFlag] = []
        terms = tuple(self._rules.degree_terms) + tuple(self._rules.credential_terms)
        for term in terms:
            match = analyzed.find_term(term)
            if match is None:
                continue
            sentence = analyzed.sentence_at(match.start())
            if analyzed.find_marker(self._rules.optional_markers) is not None and (
                self._marker_in_sentence(analyzed, self._rules.optional_markers,
                                         match.start())
            ):
                flags.append(
                    ReviewFlag(
                        topic=term,
                        message=(
                            f"'{term}' ist nur wuenschenwert formuliert; "
                            "kein Ausschluss, aber pruefen"
                        ),
                        evidence=sentence,
                    )
                )
                continue
            is_hard = (
                self._marker_in_sentence(analyzed, self._rules.mandatory_markers,
                                         match.start())
                is not None
                or self._marker_in_sentence(analyzed, self._rules.completion_markers,
                                            match.start())
                is not None
            )
            if not is_hard:
                flags.append(
                    ReviewFlag(
                        topic=term,
                        message=(
                            f"'{term}' wird nicht ausdruecklich verlangt; "
                            "kein Ausschluss, aber pruefen"
                        ),
                        evidence=sentence,
                    )
                )
                continue
            if term in self._rules.degree_terms:
                satisfied = profile.has_completed_degree(
                    term, as_of=_reference_date(job.now)
                )
                kind = "Abschluss"
            else:
                satisfied = profile.holds_credential(term)
                kind = "Nachweis"
            if not satisfied:
                findings.append(
                    GateFinding(
                        reason=GateReason.FEHLENDER_NACHWEIS,
                        message=(
                            f"{kind} '{term}' wird ausdruecklich verlangt und "
                            "liegt heute nicht vor"
                        ),
                        evidence=sentence,
                    )
                )
        return tuple(findings), tuple(flags)

    @staticmethod
    def _marker_in_sentence(
        analyzed: _AnalyzedText, markers: tuple[str, ...], term_position: int
    ) -> str | None:
        """Findet einen Marker im selben Satz wie die Trefferposition.

        Args:
            analyzed: Normalisierter Anzeigentext.
            markers: Zu suchende Marker in fester Reihenfolge.
            term_position: Position des Abschluss- oder Nachweistreffers.

        Returns:
            Der erste im selben Satz gefundene Marker oder None.
        """
        sentence_start, sentence_end = _sentence_bounds(
            analyzed.normalized, term_position
        )
        sentence = analyzed.normalized[sentence_start:sentence_end]
        for marker in markers:
            needle = normalize_text(marker).strip()
            if needle and needle in sentence:
                return marker
        return None

    def _check_foreign_discipline(
        self, job: GateInput, analyzed: _AnalyzedText
    ) -> tuple[GateFinding, ...]:
        """Grund 3: fachfremde Disziplin anhand konfigurierbarer Gewichte.

        Args:
            job: Die zu pruefende Stelle.
            analyzed: Normalisierter Anzeigentext.

        Returns:
            Ein Finding bei erreichter Gewichtsschwelle, sonst leer.
        """
        title_hits: list[str] = []
        text_hits: list[str] = []
        score = 0
        for gate_term in self._rules.foreign_discipline_terms:
            match = analyzed.find_term(gate_term.term)
            if match is None:
                continue
            evidence = analyzed.sentence_at(match.start())
            in_title = _term_in(job.title, gate_term.term)
            score += gate_term.weight * (2 if in_title else 1)
            label = (
                f"{gate_term.term} (Titel, Gewicht {gate_term.weight * 2}): "
                f"{evidence}"
                if in_title
                else f"{gate_term.term} (Gewicht {gate_term.weight}): {evidence}"
            )
            if in_title:
                title_hits.append(label)
            else:
                text_hits.append(label)
        if score < self._rules.foreign_discipline_threshold:
            return ()
        return (
            GateFinding(
                reason=GateReason.FACHFREMDE_DISZIPLIN,
                message=(
                    f"Gewichtssumme {score} erreicht Schwelle "
                    f"{self._rules.foreign_discipline_threshold}"
                ),
                evidence=" | ".join(title_hits + text_hits),
            ),
        )

    def _check_seniority(
        self, job: GateInput, profile: CandidateProfile, analyzed: _AnalyzedText
    ) -> tuple[tuple[GateFinding, ...], tuple[ReviewFlag, ...]]:
        """Grund 4: ausdruecklich verlangte Senioritaet oder 3+ Jahre.

        Args:
            job: Die zu pruefende Stelle.
            profile: Das Kandidatenprofil mit Erfahrungsjahren.
            analyzed: Normalisierter Anzeigentext.

        Returns:
            Tuple aus Ausschlussgruenden und Pruef-Vermerken.
        """
        flags: list[ReviewFlag] = []
        entry_hit = analyzed.find_marker(self._rules.entry_level_terms)
        if entry_hit is not None:
            flags.append(
                ReviewFlag(
                    topic="Berufseinsteiger",
                    message=(
                        "Text laesst Berufseinsteiger ausdruecklich zu "
                        f"('{entry_hit[0]}')"
                    ),
                    evidence=analyzed.sentence_at(entry_hit[1]),
                )
            )

        findings: list[GateFinding] = []
        required = self._required_experience_years(analyzed)
        if (
            required is not None
            and required.years >= self._rules.min_required_experience_years
            and entry_hit is None
            and profile.experience_years < required.years
        ):
            findings.append(
                GateFinding(
                    reason=GateReason.SENIORITAET,
                    message=(
                        f"verlangt {required.years:g} Jahre Berufserfahrung, "
                        f"Profil hat {profile.experience_years:g}"
                    ),
                    evidence=required.evidence,
                )
            )
            return tuple(findings), tuple(flags)

        senior_hit = analyzed.find_marker(self._rules.seniority_terms)
        if (
            senior_hit is not None
            and entry_hit is None
            and profile.experience_years < self._rules.min_required_experience_years
        ):
            findings.append(
                GateFinding(
                    reason=GateReason.SENIORITAET,
                    message=(
                        f"Senioritaets-Anforderung '{senior_hit[0]}'; Profil "
                        f"hat nur {profile.experience_years:g} Jahre"
                    ),
                    evidence=analyzed.sentence_at(senior_hit[1]),
                )
            )
        return tuple(findings), tuple(flags)

    @staticmethod
    def _required_experience_years(analyzed: _AnalyzedText) -> _YearsRequirement | None:
        """Hoechste im Text verlangte Erfahrungsjahreszahl.

        Zaehlt nur Jahresangaben, deren normalisierter Treffer innerhalb von
        ``_EXPERIENCE_CONTEXT_WINDOW`` Zeichen einen Erfahrungsbegriff
        ("erfahrung"/"experience") hat. Begruendung: Zahlen wie "seit 30
        Jahren am Markt" oder "auf 3 Jahre befristet" sind keine
        Senioritaets-Anforderungen und duerfen nicht ausschliessen (T30).

        Args:
            analyzed: Normalisierter Anzeigentext.

        Returns:
            _YearsRequirement mit Jahreszahl und Textstelle oder None, wenn
            keine Jahresangabe als Erfahrungsforderung erkennbar ist.
        """
        best: re.Match[str] | None = None
        for match in _YEARS_RE.finditer(analyzed.normalized):
            if not EligibilityGate._has_experience_context(analyzed, match):
                continue
            if best is None or float(match.group(1)) > float(best.group(1)):
                best = match
        if best is None:
            return None
        return _YearsRequirement(
            years=float(best.group(1)),
            evidence=analyzed.sentence_at(best.start()),
        )

    @staticmethod
    def _has_experience_context(
        analyzed: _AnalyzedText, match: re.Match[str]
    ) -> bool:
        """Prueft, ob ein Erfahrungsbegriff die Jahresangabe als Forderung ausweist.

        Args:
            analyzed: Normalisierter Anzeigentext.
            match: Treffer von ``_YEARS_RE`` im normalisierten Text.

        Returns:
            True, wenn innerhalb des Kontextfensters um den Treffer ein
            Erfahrungsbegriff steht, sonst False.
        """
        window_start = max(0, match.start() - _EXPERIENCE_CONTEXT_WINDOW)
        window_end = match.end() + _EXPERIENCE_CONTEXT_WINDOW
        return (
            _EXPERIENCE_KEYWORD_RE.search(
                analyzed.normalized[window_start:window_end]
            )
            is not None
        )

    def _check_already_known(self, job: GateInput) -> tuple[GateFinding, ...]:
        """Grund 5: Stelle ist bereits gesehen, beworben oder pausiert.

        Args:
            job: Die zu pruefende Stelle.

        Returns:
            Ein Finding bei einem Bekannt-Treffer, sonst leer.
        """
        if self._known_lookup is None:
            return ()
        match = self._known_lookup.find_known(job.company, job.title, job.url)
        if match is None:
            return ()
        detail = f" ({match.detail})" if match.detail else ""
        return (
            GateFinding(
                reason=GateReason.BEREITS_BEKANNT,
                message=f"Stelle bereits bekannt ueber {match.matched_by}{detail}",
                evidence=f"{job.company} - {job.title}",
            ),
        )

    @staticmethod
    def _check_route(route: RouteDetection) -> tuple[GateFinding, ...]:
        """Grund 6: Bewerbungsroute defekt, abgelaufen oder generisch.

        Args:
            route: Erkannte Bewerbungsroute.

        Returns:
            Ein Finding bei unbrauchbarer Route, sonst leer.
        """
        if route.route is ApplicationRoute.DEFEKT or route.is_broken:
            return (
                GateFinding(
                    reason=GateReason.ROUTE_UNNUETZBAR,
                    message="Bewerbungsroute ist defekt oder abgelaufen",
                    evidence=route.evidence,
                ),
            )
        if route.is_generic_career_page:
            return (
                GateFinding(
                    reason=GateReason.ROUTE_UNNUETZBAR,
                    message="URL zeigt nur eine generische Karriereseite",
                    evidence=route.evidence,
                ),
            )
        return ()

    def _check_excluded_employer(
        self, job: GateInput, profile: CandidateProfile, analyzed: _AnalyzedText
    ) -> tuple[GateFinding, ...]:
        """Grund 7: Arbeitgeber auf der vom Nutzer gepflegten Ausschlussliste.

        Der Vergleich (T30) erfolgt ueber normalisierte Firmennamen
        (``_normalized_company_name``): Gleichheit nach casefold,
        Umlautfaltung und ohne Rechtsform-Suffixe. Leere Firmennamen und
        blosse Rechtsformen wie "AG" schliessen nie aus; ein Teilstring-
        Vergleich wie frueher traf genau diese Faelle zu Unrecht.

        Args:
            job: Die zu pruefende Stelle.
            profile: Das Kandidatenprofil mit Ausschlussliste.
            analyzed: Normalisierter Anzeigentext.

        Returns:
            Ein Finding bei einem Ausschluss, sonst leer.
        """
        company = _normalized_company_name(job.company)
        for employer in profile.excluded_employers:
            needle = _normalized_company_name(employer)
            if not needle or not company:
                continue
            if needle == company:
                return (
                    GateFinding(
                        reason=GateReason.ARBEITGEBER_AUSGESCHLOSSEN,
                        message=(
                            f"Arbeitgeber '{employer}' steht auf der "
                            "Ausschlussliste des Profils"
                        ),
                        evidence=f"Firma: {job.company}",
                    ),
                )
            # Nur bei echtem Firmennamen darf eine bloesse Texterwaehnung
            # ausschliessen; eine Rechtsform als Listeintrag waere Treffer-
            # Lawine ("ag" in jedem Text).
            if needle in _LEGAL_FORM_SUFFIXES:
                continue
            match = analyzed.find_term(employer)
            if match is not None:
                return (
                    GateFinding(
                        reason=GateReason.ARBEITGEBER_AUSGESCHLOSSEN,
                        message=f"Text nennt den ausgeschlossenen Arbeitgeber "
                        f"'{employer}'",
                        evidence=analyzed.sentence_at(match.start()),
                    ),
                )
        return ()


def _reference_date(now: Optional[datetime]) -> date:
    """Liefert das Referenzdatum fuer Abschlussbewertungen.

    Args:
        now: Referenzzeitpunkt oder None.

    Returns:
        Das Datum von ``now``; bei None das heutige Datum.
    """
    return now.date() if now is not None else date.today()


def _normalized_company_name(name: str) -> str:
    """Normalisiert einen Firmennamen fuer den Arbeitgeber-Ausschluss (T30).

    casefold plus Umlautfaltung wie ``fold``, danach werden Interpunktion
    und abgesetzte Rechtsform-Suffixe (GmbH, AG, SE, ...) entfernt, damit
    "Siemens AG" und der Listeintrag "Siemens" denselben Kern ergeben.

    Args:
        name: Roher Firmenname oder Listeintrag der Ausschlussliste.

    Returns:
        Normalisierter Name; leer, wenn der Name nur aus Rechtsformen oder
        Sonderzeichen bestand (solche Namen schliessen nie aus).
    """
    without_punctuation = re.sub(r"[^\w\s]", " ", fold(name))
    tokens = without_punctuation.split()
    while tokens and tokens[-1] in _LEGAL_FORM_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _term_in(title: str, term: str) -> bool:
    """Prueft einen Begriff in einem kurzen Feld mit Wortgrenze.

    Args:
        title: Zu pruefender Kurztext (Stellentitel).
        term: Begriff.

    Returns:
        True bei mindestens einem Treffer.
    """
    parts = normalize_text(term).split()
    if not parts:
        return False
    body = r"\s+".join(re.escape(part) for part in parts)
    return re.search(rf"(?<!\w){body}(?!\w)", normalize_text(title)) is not None


def _sentence_bounds(normalized: str, position: int) -> tuple[int, int]:
    """Grenzen des Satzes im normalisierten Text.

    Args:
        normalized: Normalisierter Text.
        position: Position im normalisierten Text.

    Returns:
        Tuple (start, ende_ausschliesslich) des Satzes.
    """
    if not normalized:
        return 0, 0
    safe_position = max(0, min(position, len(normalized) - 1))
    start = 0
    for match in _SENTENCE_SPLIT.finditer(normalized):
        if match.start() > safe_position:
            return start, match.start()
        start = match.end()
    return start, len(normalized)
