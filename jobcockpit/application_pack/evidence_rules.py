"""Deterministische Belegpflicht-Pruefung fuer Anschreiben-Absaetze (T11, T49).

Jeder Absatz muss (1) Belege nennen, die auf einen existierenden
Master-JSON-Eintrag oder eine freigegebene Evidence-Ledger-ID verweisen,
und (2) darf nur Werkzeuge, Zahlen, Taetigkeiten, Abschluesse/Titel,
Arbeitgeber, Sprachen und Technologien nennen, die in der referenzierten
Evidenz (Master-JSON plus freigegebene Ledger-Aussagen) belegt sind. Die
Pruefung ist vollstaendig deterministisch: Zahlen werden direkt
abgeglichen, alle Begriffe ueber kuratierte Vokabulare, deren Treffer im
Deckungskorpus belegt sein muessen.

Grenze der Heuristik: Ein Eintrag ausserhalb der Vokabulare wird nicht
pruefbar erkannt; deshalb bleiben die Vokabulare explizit, erweiterbar und
hier dokumentiert. Ein LLM kann diese Pruefung nicht uebersteuern.
"""
from __future__ import annotations

import re
from typing import Protocol

from jobcockpit.application_pack.cover_letter import CoverLetterDraft
from jobcockpit.application_pack.exceptions import ClaimVerificationError
from jobcockpit.application_pack.master_profile import (
    CvMasterProfile,
    extract_numbers,
    normalize_text,
)


class SupportedEvidenceProtocol(Protocol):
    """Mindestvertrag fuer die Ledger-Seite der Belegpruefung.

    Der echte ``EvidenceLedger`` erfuellt diesen Vertrag; Tests koennen ein
    einfaches Double verwenden.
    """

    def is_supported(self, evidence_id: str) -> bool:
        """True nur bei bekanntem und freigegebenem Nachweis.

        Args:
            evidence_id: Zu pruefende Verweiskennung.

        Returns:
            True nur bei gedecktem, freigegebenem Nachweis.
        """
        ...

    def approved_statements(self) -> tuple[str, ...]:
        """Aussagetexte aller freigegebenen Nachweise (T49-Deckungskorpus).

        Returns:
            Tuple der Statement-Texte; nur freigegebene Eintraege.
        """
        ...

#: Kuratiertes Werkzeug-Vokabular (CAD/CAE/Programmierung, normalisiert).
#: Jeder Treffer in einem Absatz muss im Master-Korpus vorkommen.
TOOL_VOCABULARY: tuple[str, ...] = (
    "solidworks",
    "catia",
    "siemens nx",
    "ptc creo",
    "autodesk inventor",
    "solid edge",
    "fusion 360",
    "onshape",
    "autocad",
    "ansys",
    "abaqus",
    "nastran",
    "ls-dyna",
    "hypermesh",
    "fluent",
    "openfoam",
    "matlab",
    "simulink",
    "python",
    "labview",
    "teamcenter",
    "sap",
    "sql",
    "vba",
    "c++",
    "c#",
    "java",
    "kotlin",
    "scratch",
)

#: Kuratiertes Taetigkeits-Vokabular (Stammformen, normalisiert).
#: Jeder Treffer muss mit diesem Stamm im Master-Korpus belegt sein.
ACTIVITY_VOCABULARY: tuple[str, ...] = (
    "konstruier",
    "simulier",
    "berechn",
    "optimier",
    "entwickl",
    "validier",
    "verifizier",
    "inbetriebnahm",
    "fertig",
    "montier",
    "konzipier",
    "konfigurier",
    "automatisier",
    "programmier",
    "modellier",
    "toleranz",
    "bauteil",
    "baugruppe",
    "prototyp",
    "konstrukt",
    "calculat",
    "design",
    "manufactur",
    "assembl",
    "weld",
    "machin",
    "test",
)

#: Kuratiertes Abschluss-/Titel-Vokabular fuer T49. Jedes Element ist ein
#: Paar (Anzeigename, Regex auf normalisiertem Absatztext). Der Regex nutzt
#: Wortgrenzen, damit "diplomatie" oder "dr." in "Drei" keinen Abschluss
#: vortaeuscht. Jeder Treffer muss im Deckungskorpus belegt sein.
QUALIFICATION_VOCABULARY: tuple[tuple[str, str], ...] = (
    ("Diplom", r"diplom(?!atie|atisch)"),
    ("Masterabschluss", r"\bmaster\b"),
    ("Bachelor", r"\bbachelor\b"),
    ("Promotion", r"\bpromotion\b|\bdoktor\b|\bdr\."),
    ("Habilitation", r"habilitation"),
    ("Staatsexamen", r"staatsexamen"),
    ("Magister", r"\bmagister\b"),
)

#: Kuratiertes Arbeitgeber-Vokabular fuer T49 (bekannte Firmen). Namen im
#: Absatz muessen im Deckungskorpus belegt sein; unbekannte Firmen bleiben
#: als Heuristikgrenze offen und sind im Moduldocstring dokumentiert.
EMPLOYER_VOCABULARY: tuple[tuple[str, str], ...] = (
    ("Bosch", r"\bbosch\b"),
    ("Siemens", r"\bsiemens\b"),
    ("Audi", r"\baudi\b"),
    ("BMW", r"\bbmw\b"),
    ("Mercedes", r"\bmercedes\b"),
    ("Volkswagen", r"\bvolkswagen\b"),
    ("Porsche", r"\bporsche\b"),
    ("Deutsche Bank", r"deutsche bank"),
    ("Telekom", r"\btelekom\b|\bt-systems\b"),
    ("IBM", r"\bibm\b"),
    ("Amazon", r"\bamazon\b"),
    ("Google", r"\bgoogle\b"),
    ("Microsoft", r"\bmicrosoft\b"),
    ("SAP", r"\bsap\b"),
)

#: Kuratiertes Sprach-Vokabular fuer T49. Jeder genannte Sprachname muss im
#: Deckungskorpus belegt sein (normalisierte Formen, z. B. 'franzoesisch').
LANGUAGE_VOCABULARY: tuple[tuple[str, str], ...] = (
    ("Englisch", r"englisch"),
    ("Franzoesisch", r"franzoesisch"),
    ("Spanisch", r"spanisch"),
    ("Italienisch", r"italienisch"),
    ("Japanisch", r"japanisch"),
    ("Chinesisch", r"chinesisch"),
    ("Russisch", r"russisch"),
    ("Tuerkisch", r"tuerkisch"),
    ("Arabisch", r"arabisch"),
    ("Polnisch", r"polnisch"),
    ("Niederlaendisch", r"niederlaendisch"),
    ("Portugiesisch", r"portugiesisch"),
    ("Schwedisch", r"schwedisch"),
    ("Koreanisch", r"koreanisch"),
)

#: Kuratiertes Technologie-Vokabular fuer T49 (IT-Plattformen und -Tools).
#: Wortgrenzen verhindern Fehltreffer wie 'java' in 'javascript'.
TECHNOLOGY_VOCABULARY: tuple[tuple[str, str], ...] = (
    ("Kubernetes", r"kubernetes"),
    ("Docker", r"\bdocker\b"),
    ("AWS", r"\baws\b"),
    ("Azure", r"\bazure\b"),
    ("Java", r"\bjava\b(?!script)"),
    ("JavaScript", r"javascript"),
    ("Python", r"\bpython\b"),
    ("React", r"\breact\b"),
    ("Angular", r"\bangular\b"),
    ("Vue", r"\bvue\b"),
    ("SQL", r"\bsql\b"),
    ("Linux", r"\blinux\b"),
    ("Android", r"\bandroid\b"),
    ("Kafka", r"\bkafka\b"),
    ("Terraform", r"\bterraform\b"),
    ("Jenkins", r"\bjenkins\b"),
    ("GitLab", r"\bgitlab\b"),
    ("Node.js", r"node\.js"),
)


def verify_cover_letter(
    draft: CoverLetterDraft,
    master: CvMasterProfile,
    *,
    ledger: SupportedEvidenceProtocol | None = None,
) -> None:
    """Prueft alle Absaetze gegen Belegpflicht und Master-Deckung.

    Args:
        draft: Validierter Anschreiben-Inhalt.
        master: Master-Profil als einzige Faktenbasis.
        ledger: Optionaler EvidenceLedger fuer Nicht-Master-Referenzen;
            ohne Ledger sind nur ``master:``-Referenzen zulaessig.

    Returns:
        None, wenn alle Absaetze belegt und gedeckt sind.

    Raises:
        ClaimVerificationError: Mindestens ein Absatz verletzt Belegpflicht,
            Zahlenabdeckung, Werkzeug-, Taetigkeits-, Abschluss-, Arbeitgeber-,
            Sprach- oder Technologievokabular. Alle Verstoesse werden
            gesammelt in einer Meldung ausgegeben.
    """
    problems: list[str] = []
    coverage_corpus = _coverage_corpus(master, ledger)
    for index, paragraph in enumerate(draft.paragraphs):
        problems.extend(
            f"Absatz {index}: {problem}"
            for problem in _check_paragraph(
                paragraph.text,
                paragraph.evidence_refs,
                master,
                ledger,
                coverage_corpus,
            )
        )
    if problems:
        raise ClaimVerificationError(
            "Belegpflicht verletzt", details="; ".join(problems)
        )


def _coverage_corpus(
    master: CvMasterProfile,
    ledger: SupportedEvidenceProtocol | None,
) -> str:
    """Baut das normalisierte Deckungskorpus aus Master und Ledger (T49).

    Kandidatenaussagen gelten als gedeckt, wenn sie im Master-JSON oder in
    einem freigegebenen Ledger-Statement stehen. Nicht freigegebene Ledger-
    Eintraege gehoeren nie in das Korpus.

    Args:
        master: Master-Profil mit normalisiertem ``corpus_text``.
        ledger: Optionaler Ledger ueber ``approved_statements``.

    Returns:
        Normalisierter Gesamtext der Deckungsgrundlage.
    """
    parts = [master.corpus_text]
    if ledger is not None:
        parts.extend(normalize_text(s) for s in ledger.approved_statements())
    return " ".join(parts)


def _check_claim_vocabulary(
    normalized: str,
    coverage_corpus: str,
    vocabulary: tuple[tuple[str, str], ...],
    label: str,
) -> list[str]:
    """Prueft konkrete Kandidatenaussagen eines kuratierten Vokabulars (T49).

    Jeder Regex-Treffer im normalisierten Absatz muss im Deckungskorpus
    belegt sein; nicht gedeckte Begriffe werden mit ihrem Anzeigenamen
    gemeldet, damit die Fehlermeldung die erfundene Aussage nennt.

    Args:
        normalized: normalisierter Absatztext.
        coverage_corpus: normalisiertes Deckungskorpus aus Master und Ledger.
        vocabulary: Paare aus (Anzeigename, Regex auf normalisiertem Text).
        label: Fachliche Kategorie fuer die Meldung (z. B. 'Abschluss').

    Returns:
        Liste der Verstoesstexte (leer, wenn alles gedeckt ist).
    """
    problems: list[str] = []
    for display, pattern in vocabulary:
        if re.search(pattern, normalized) and not re.search(
            pattern, coverage_corpus
        ):
            problems.append(
                f"{label} '{display}' ist durch keine freigegebene Evidenz belegt"
            )
    return problems


def _check_paragraph(
    text: str,
    evidence_refs: tuple[str, ...],
    master: CvMasterProfile,
    ledger: SupportedEvidenceProtocol | None,
    coverage_corpus: str,
) -> list[str]:
    """Prueft einen einzelnen Absatz und sammelt alle Verstoesse.

    Args:
        text: Absatztext.
        evidence_refs: Belegreferenzen des Absatzes.
        master: Master-Profil.
        ledger: Optionaler Ledger ueber ``is_supported``.
        coverage_corpus: normalisiertes Deckungskorpus aus Master und
            freigegebenen Ledger-Statements (T49).

    Returns:
        Liste der Verstoesstexte (leer, wenn der Absatz in Ordnung ist).
    """
    problems: list[str] = []
    if not evidence_refs:
        problems.append("keine Belegreferenz genannt")
        return problems
    for ref in evidence_refs:
        if master.resolve_ref(ref):
            continue
        if ledger is not None and ledger.is_supported(ref):
            continue
        problems.append(f"Beleg unbekannt oder nicht freigegeben: {ref}")

    normalized = normalize_text(text)
    for number in sorted(extract_numbers(text)):
        if number not in master.corpus_numbers:
            problems.append(f"Zahl {number} ist im Master-JSON nicht belegt")
    for tool in TOOL_VOCABULARY:
        if tool in normalized and tool not in coverage_corpus:
            problems.append(f"Werkzeug '{tool}' ist im Master-JSON nicht belegt")
    for activity in ACTIVITY_VOCABULARY:
        if activity in normalized and activity not in coverage_corpus:
            problems.append(
                f"Taetigkeit '{activity}...' ist im Master-JSON nicht belegt"
            )
    problems.extend(
        _check_claim_vocabulary(
            normalized, coverage_corpus, QUALIFICATION_VOCABULARY, "Abschluss"
        )
    )
    problems.extend(
        _check_claim_vocabulary(
            normalized, coverage_corpus, EMPLOYER_VOCABULARY, "Arbeitgeber"
        )
    )
    problems.extend(
        _check_claim_vocabulary(
            normalized, coverage_corpus, LANGUAGE_VOCABULARY, "Sprache"
        )
    )
    problems.extend(
        _check_claim_vocabulary(
            normalized, coverage_corpus, TECHNOLOGY_VOCABULARY, "Technologie"
        )
    )
    return problems
