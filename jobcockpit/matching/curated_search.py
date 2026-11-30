"""Konservative Vorfilter fuer die vier Jobsuche-Suchkategorien.

Die Suche ist nur Kandidatenfindung, keine abschliessende Eignungsfreigabe.
Das anschliessende EligibilityGate prueft Pflichtabschluesse, Erfahrung,
Quelle, Bewerbungskanal und die lokale Dublettenhistorie gesondert.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


CURATED_PROFILE_NAMES = frozenset({"GOOD FIT", "MIDDLE FIT", "STRETCH", "PROMOTIONEN"})

# Titelbezogen: die Beschreibung darf einen gesuchten Begriff enthalten,
# ohne dass es sich bei der ausgeschriebenen Rolle um diesen Beruf handelt.
_UNSUITABLE_TITLE = re.compile(
    r"(?<!\w)(?:praktikum|praktikant(?:in)?|internship|intern|"
    r"werkstudent(?:in)?|working student|duales studium|ausbildung|"
    r"apprentice(?:ship)?|bachelorarbeit|masterarbeit|abschlussarbeit|"
    r"studentische hilfskraft)(?!\w)", re.I
)
_SENIOR_TITLE = re.compile(
    r"(?<!\w)(?:senior|principal|head of|director|teamlead|teamleiter|"
    r"abteilungsleiter|bereichsleiter|lead engineer|chief engineer)(?!\w)", re.I
)
# Ein Praktikum im Beschreibungstext ist kein Praktikum der Stellenanzeige.
_SENIOR_REQUIREMENT = re.compile(
    r"(?:mindestens|mind\.?|min\.?|at least)\s*(?:3|4|5|6|7|8|9|10)\+?\s*"
    r"(?:jahre|jahren|years)\s*(?:einschlaegige\s+|relevante\s+|of\s+)?"
    r"(?:berufs|projekt|industry\s+)?(?:erfahrung|experience)|"
    r"(?:3|4|5|6|7|8|9|10)\+\s*(?:years|jahre)\s*(?:of\s+)?(?:experience|erfahrung)|"
    r"(?:mehrjaehrige|mehrjährige)\s+(?:einschlaegige\s+)?berufserfahrung",
    re.I,
)
_PHD_ROLE = re.compile(
    r"(?<!\w)(?:promotion|promotionsstelle|promovieren|doktorand(?:in)?|"
    r"ph\.?d\.?|doctoral|wissenschaftlich(?:er|e)? mitarbeiter(?:in)?|"
    r"research associate|research scientist)(?!\w)", re.I
)


@dataclass(frozen=True)
class CuratedDecision:
    """Ergebnis einer vorgezogenen Rollen-/Karrierestufenpruefung."""

    accepted: bool
    reason: str = ""


def assess_curated_role(profile_name: str, title: str, text: str) -> CuratedDecision:
    """Prueft eindeutige Rollenausschluesse, ohne einen Fit zu behaupten.

    Args:
        profile_name: Name eines der vier kuratierten Suchprofile.
        title: Tatsächlicher Titel der ausgeschriebenen Stelle.
        text: Beschreibung der Rolle einschliesslich Anforderungen.

    Returns:
        Entscheidung mit knappem Ablehnungsgrund; normale Rollen offen lassen.
    """
    if profile_name not in CURATED_PROFILE_NAMES:
        return CuratedDecision(True)
    if not title.strip():
        return CuratedDecision(False, "kein verifizierbarer Stellentitel")
    if _UNSUITABLE_TITLE.search(title):
        return CuratedDecision(False, "Praktikum, Werkstudium, Ausbildung oder Abschlussarbeit")
    if _SENIOR_TITLE.search(title):
        return CuratedDecision(False, "Senior- oder Fuehrungsrolle im Titel")
    if profile_name == "GOOD FIT" and _SENIOR_REQUIREMENT.search(text):
        return CuratedDecision(False, "mindestens drei Jahre relevante Berufserfahrung gefordert")
    if profile_name == "PROMOTIONEN" and not _PHD_ROLE.search(f"{title}\n{text}"):
        return CuratedDecision(False, "keine eindeutig promotionsbezogene Ausschreibung")
    if profile_name != "PROMOTIONEN" and _PHD_ROLE.search(title):
        return CuratedDecision(False, "Promotionsrolle in separatem Suchprofil")
    return CuratedDecision(True)
