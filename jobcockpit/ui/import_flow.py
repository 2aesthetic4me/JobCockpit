"""GUI-freie Steuerung des Dateiimports im Bereich "Importieren" (T46).

Der Bereich "Importieren" schloss sich bisher nach jedem Klick auf
"Import starten" - auch bei Duplikat oder Fachfehler. Die Meldung war damit
weg, bevor der Benutzer sie lesen konnte, und die Eingabe war verloren.
Dieses Modul entscheidet rein funktional über das weitere Vorgehen, damit
genau diese Entscheidung ohne GUI testbar ist:

- Erfolg: der Bereich schliesst, die Jobliste zeigt die neue Stelle.
- Duplikat: der Bereich bleibt offen und zeigt, worüber das Duplikat
  erkannt wurde; die Eingabe bleibt korrigierbar.
- Fehler: der Bereich bleibt offen und zeigt die Fachmeldung samt Details.

Das Modul besitzt keine Widgets und keinen Netzwerkzugriff.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from jobcockpit.ingestion.duplicates import DuplicateReason
from jobcockpit.ui.presenter import ImportOutcome

#: Deutsch lesbare Labels der technischen Duplikatgruende (I03-Enumwerte).
DUPLICATE_REASON_LABELS: dict[str, str] = {
    "FINGERPRINT": "identischer Dateiinhalt",
    "EXTERNAL_ID": "gleiche externe Job-ID",
    "NORMALIZED_URL": "gleiche normalisierte Job-URL",
}


class ImportFlowKind(Enum):
    """Ausgangsart eines Dateiimports.

    Werte:
        SUCCESS: die Stelle wurde neu angelegt.
        DUPLICATE: die Stelle war bereits bekannt und wurde nicht erneut
            angelegt.
        ERROR: der Import ist an einer Fachmeldung gescheitert.
    """

    SUCCESS = "success"
    DUPLICATE = "duplicate"
    ERROR = "error"


@dataclass(frozen=True)
class FileImportDecision:
    """Entscheidung, was die Oberfläche nach einem Dateiimport tun darf.

    Args:
        kind: Ausgang des Imports.
        close_section: True, wenn sich der Importbereich schliessen darf;
            bei Duplikat und Fehler zwingend False.
        message: meldbarer Text (Erfolg, Duplikatgrund oder Fehlerursache).
        application_id: neu angelegte Bewerbung oder None.
    """

    kind: ImportFlowKind
    close_section: bool
    message: str
    application_id: int | None = None


def duplicate_reason_texts(reasons: tuple[DuplicateReason, ...]) -> str:
    """Übersetzt Duplikatgründe in eine lesbare Aufzählung.

    Args:
        reasons: Erkennungsgründe des Duplikats.

    Returns:
        Kommagetrennte Labels; unbekannte Gründe werden unverändert übernommen,
        damit nichts verschluckt wird.
    """
    return ", ".join(
        DUPLICATE_REASON_LABELS.get(reason.value, reason.value)
        for reason in reasons
    )


def decision_from_outcome(outcome: ImportOutcome) -> FileImportDecision:
    """Leitet die Bereichsentscheidung aus dem Presenter-Ergebnis ab.

    Args:
        outcome: Ergebnis von ``CockpitPresenter.import_local_file``.

    Returns:
        Erfolg entscheidet ``close_section=True``, ein Duplikat False.
    """
    if outcome.duplicate is not None:
        return FileImportDecision(
            kind=ImportFlowKind.DUPLICATE,
            close_section=False,
            message=(
                "Der Eintrag wurde bereits importiert und nicht erneut "
                "angelegt.\nErkannt über: "
                f"{duplicate_reason_texts(outcome.duplicate.reasons)}"
            ),
        )
    warnings = outcome.normalized.warnings
    notes = ""
    if warnings:
        notes = "\n\nHinweise:\n- " + "\n- ".join(warnings)
    return FileImportDecision(
        kind=ImportFlowKind.SUCCESS,
        close_section=True,
        message=(
            f"Importiert: {outcome.normalized.title}\n"
            f"Firma: {outcome.normalized.company or '—'}{notes}"
        ),
        application_id=outcome.application_id,
    )


def decision_from_error(exc: Exception) -> FileImportDecision:
    """Leitet die Bereichsentscheidung für eine fehlgeschlagene Aufnahme ab.

    Args:
        exc: Fachfehler des Imports; optionales Attribut ``details`` wird
            mit ausgegeben.

    Returns:
        Entscheidung mit ``close_section=False`` und der Fehlermeldung.
    """
    message = str(exc)
    details = getattr(exc, "details", None)
    if details:
        message = f"{message}\n\n{details}"
    return FileImportDecision(
        kind=ImportFlowKind.ERROR,
        close_section=False,
        message=message,
    )
