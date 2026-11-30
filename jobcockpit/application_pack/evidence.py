"""Evidence Ledger fuer Kandidatenaussagen (I04).

Kandidatenaussagen existieren nur mit Quelle und Freigabestatus. Eine
Stellenanzeige darf Suchpraferenzen und Formulierungsbedarf beeinflussen,
wird aber niemals zur Quelle fuer Kandidatenerfahrung: Eintraege mit
Quellenart JOB_POSTING werden abgelehnt.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from jobcockpit.application_pack.exceptions import EvidenceError
from jobcockpit.domain.candidate_profile import CandidateProfile, Degree, DegreeStatus
from jobcockpit.llm.models import CandidateEvidence


class EvidenceSourceKind(Enum):
    """Erlaubte Nachweisarten fuer Kandidatenaussagen.

    Werte:
        CV: Aussage aus dem Lebenslauf des Kandidaten.
        CERTIFICATE: Zeugnis oder Zertifikat.
        REFERENCE: Referenz/Arbeitszeugnis Dritter.
        MANUAL: manuell bestaetigte Aussage des Kandidaten.
        JOB_POSTING: Referenz auf eine Stellenanzeige; als Kandidaten-
            evidenz verboten und wird beim Anlegen abgelehnt.
    """

    CV = "CV"
    CERTIFICATE = "CERTIFICATE"
    REFERENCE = "REFERENCE"
    MANUAL = "MANUAL"
    JOB_POSTING = "JOB_POSTING"


@dataclass(frozen=True)
class EvidenceEntry:
    """Ein Nachweis im Ledger.

    Attribute:
        evidence_id: Stabiler, eindeutiger Verweis (z. B. 'cv-phd').
        statement: Die belegte Kandidatenaussage.
        source_kind: Art des Nachweises.
        source_label: Menschenlesbarer Verweis (z. B. 'CV, S. 2').
        approved: True nur nach Freigabe durch den Nutzer.
    """

    evidence_id: str
    statement: str
    source_kind: EvidenceSourceKind
    source_label: str
    approved: bool = True


class EvidenceLedger:
    """Lokaler, deterministischer Ledger belegter Kandidatenaussagen."""

    def __init__(self) -> None:
        """Initialisiert einen leeren Ledger."""
        self._entries: dict[str, EvidenceEntry] = {}

    def __len__(self) -> int:
        """Anzahl der Ledger-Eintraege."""
        return len(self._entries)

    def add(self, entry: EvidenceEntry) -> None:
        """Nimmt einen Nachweis auf.

        Args:
            entry: Der neue Ledger-Eintrag.

        Raises:
            EvidenceError: Wenn ID oder Statement leer sind, die ID bereits
                existiert oder die Quellenart JOB_POSTING ist.
        """
        if not entry.evidence_id.strip() or not entry.statement.strip():
            raise EvidenceError(
                "Evidence-Eintrag ohne evidence_id oder statement",
                details=entry.evidence_id or "<leer>",
            )
        if entry.source_kind is EvidenceSourceKind.JOB_POSTING:
            raise EvidenceError(
                "Stellenanzeigen sind niemals Kandidatenevidenz",
                details=entry.evidence_id,
            )
        if entry.evidence_id in self._entries:
            raise EvidenceError(
                "duplizierte Evidence-ID", details=entry.evidence_id
            )
        self._entries[entry.evidence_id] = entry

    def get(self, evidence_id: str) -> EvidenceEntry | None:
        """Liefert den Eintrag oder None.

        Args:
            evidence_id: Gesuchte Verweiskennung.

        Returns:
            EvidenceEntry oder None.
        """
        return self._entries.get(evidence_id)

    def is_supported(self, evidence_id: str) -> bool:
        """True, wenn die ID existiert und freigegeben ist.

        Args:
            evidence_id: Zu pruefende Verweiskennung.

        Returns:
            True nur bei bekanntem und freigegebenem Nachweis.
        """
        entry = self._entries.get(evidence_id)
        return entry is not None and entry.approved

    def approved_entries(self) -> tuple[CandidateEvidence, ...]:
        """Liefert alle freigegebenen Eintraege als Request-Evidenz.

        Returns:
            Tuple von CandidateEvidence fuer FitAnalysisRequest.
        """
        return tuple(
            CandidateEvidence(
                evidence_id=entry.evidence_id,
                statement=entry.statement,
                source_label=entry.source_label,
                approved=True,
            )
            for entry in self._entries.values()
            if entry.approved
        )

    def approved_statements(self) -> tuple[str, ...]:
        """Liefert die Aussagetexte aller freigegebenen Nachweise (T49).

        Die Belegpruefung der Anschreiben-Absaetze baut daraus zusammen mit
        dem Master-JSON ihr Deckungskorpus. Nicht freigegebene Eintraege
        fehlen immer.

        Returns:
            Tuple der Statement-Texte in Einfuegereihenfolge.
        """
        return tuple(
            entry.statement for entry in self._entries.values() if entry.approved
        )


#: Praefix aller Ledger-IDs, die aus dem Kandidatenprofil stammen (T50).
PROFILE_ID_PREFIX = "profile"


def _years_text(value: float) -> str:
    """Formatiert Erfahrungsjahre ohne uefluessige Dezimalnullen.

    Args:
        value: Erfahrungsjahre aus dem Kandidatenprofil.

    Returns:
        Ganzzahliger Text bei ganzzahligen Jahren, sonst eine Nachkommastelle.
    """
    number = float(value)
    return str(int(number)) if number.is_integer() else str(round(number, 1))


def _degree_statement(degree: Degree) -> str:
    """Formuliert den Abschluss eines Profils als Kandidatenaussage.

    Args:
        degree: Abschluss aus dem Kandidatenprofil.

    Returns:
        Einzeilige Aussage inklusive Status; ein erwarteter Abschluss nennt
        den erwarteten Monat, damit die Aussage nicht als fertig gilt.
    """
    if degree.status is DegreeStatus.ERWARTET:
        return (
            f"Abschluss: {degree.name} ({degree.status.value} bis "
            f"{degree.expected_by})"
        )
    return f"Abschluss: {degree.name} ({degree.status.value})"


def ledger_from_profile(profile: CandidateProfile | None) -> EvidenceLedger:
    """Baut die Nachweisliste aus dem Kandidatenprofil (T50).

    Die Eignungsanalyse und die Bewerbungsordner duerfen Kandidatenaussagen
    nur belegen, wenn eine Quelle sie traegt. Diese Funktion uebertraegt die
    vom Nutzer gepflegten Profilangaben in den Ledger; jede Aussage traegt
    das Profil als Quelle und ist damit nachvollziehbar.

    Datenschutz: `name` und `notes` des Profils werden niemals uebernommen.
    Der Name ist ein grundsaetzlich verbotenes Feld, und freie Notizen sind
    nicht auf ihren Inhalt geprueft. Regionen und ausgeschlossene Arbeitgeber
    sind Matching-Praeferenzen, keine Qualifikationsnachweise, und fehlen
    deshalb ebenfalls.

    Args:
        profile: das gelesene Kandidatenprofil oder None.

    Returns:
        Ledger mit den freigegebenen Profilangaben; leer ohne Profil oder bei
        einem Profil ohne Angaben.

    Raises:
        EvidenceError: Ein Profilwert ist als Ledger-Eintrag ungueltig (leerer
            Text oder doppelte ID); das deutet auf ein defektes Profil hin.
    """
    ledger = EvidenceLedger()
    if profile is None:
        return ledger
    groups: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
        ("tool", "Werkzeug", "Werkzeuge", profile.tools),
        ("skill", "Faehigkeit", "Faehigkeiten", profile.skills),
        ("credential", "Nachweis", "Nachweise", profile.credentials),
        ("target-role", "Zielrolle", "Zielrollen", profile.target_roles),
    )
    for index, degree in enumerate(profile.degrees, start=1):
        ledger.add(
            EvidenceEntry(
                evidence_id=f"{PROFILE_ID_PREFIX}-degree-{index}",
                statement=_degree_statement(degree),
                source_kind=EvidenceSourceKind.CV,
                source_label="Kandidatenprofil: Abschluesse",
                approved=True,
            )
        )
    for kind, label, source_label, values in groups:
        for index, value in enumerate(values, start=1):
            if not value.strip():
                continue
            ledger.add(
                EvidenceEntry(
                    evidence_id=f"{PROFILE_ID_PREFIX}-{kind}-{index}",
                    statement=f"{label}: {value.strip()}",
                    source_kind=EvidenceSourceKind.CV,
                    source_label=f"Kandidatenprofil: {source_label}",
                    approved=True,
                )
            )
    if profile.experience_years > 0:
        ledger.add(
            EvidenceEntry(
                evidence_id=f"{PROFILE_ID_PREFIX}-experience-years",
                statement=f"Berufserfahrung: {_years_text(profile.experience_years)} Jahre",
                source_kind=EvidenceSourceKind.CV,
                source_label="Kandidatenprofil: Berufserfahrung",
                approved=True,
            )
        )
    return ledger
