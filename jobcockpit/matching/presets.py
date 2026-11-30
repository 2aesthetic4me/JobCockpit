"""Voreingestellte Suchprofile zum Anlegen per Klick (T02, PHASE2.md).

Die beiden Voreinstellungen enthalten exakt die in tasks/PHASE2.md
genannten Begriffe. Sie sind auf zwei Begriffsgruppen aufgeteilt und
ODER-verknuepft (GroupCombination.ANY), damit die Wirkung der flachen
Begriffsliste aus PHASE2 erhalten bleibt: ein einziger Treffer aus
irgendeiner Gruppe laesst die Stelle passen. Der Nutzer kann danach
alles aendern; die Presets sind reine Fabrikfunktionen ohne Seiteneffekte.
"""
from __future__ import annotations

from jobcockpit.domain.search_profile import GroupCombination, SearchProfile, TermGroup

#: Name des Presets 'Konstrukteur / CAD' (PHASE2.md).
KONSTRUKTEUR_CAD_NAME = "Konstrukteur / CAD"

#: Name des Presets 'Berechnungsingenieur' (PHASE2.md).
BERECHNUNGSINGENIEUR_NAME = "Berechnungsingenieur"

#: Name des Presets 'PhD-Spur' (PHASE2.md).
PHD_SPUR_NAME = "PhD-Spur"


def konstrukteur_cad_profile() -> SearchProfile:
    """Erzeugt das Preset 'Konstrukteur / CAD'.

    Begriffe gemäss PHASE2.md: Konstrukteur, Konstruktionsingenieur, CAD,
    Creo, SolidWorks, Inventor, NX, CATIA, Entwicklungsingenieur Mechanik.

    Returns:
        Frisches, aktives SearchProfile mit ODER-verknuepften Gruppen.
    """
    return SearchProfile(
        name=KONSTRUKTEUR_CAD_NAME,
        term_groups=(
            TermGroup(
                label="Berufsbezeichnung",
                terms=(
                    "Konstrukteur",
                    "Konstruktionsingenieur",
                    "Entwicklungsingenieur Mechanik",
                ),
            ),
            TermGroup(
                label="CAD-Werkzeuge",
                terms=("CAD", "Creo", "SolidWorks", "Inventor", "NX", "CATIA"),
            ),
        ),
        group_combination=GroupCombination.ANY,
        active=True,
    )


def berechnungsingenieur_profile() -> SearchProfile:
    """Erzeugt das Preset 'Berechnungsingenieur'.

    Begriffe gemäss PHASE2.md: Berechnung, FEM, FEA, Simulation, Ansys,
    Abaqus, Festigkeit, Strukturmechanik. Zusaetzlich trifft der
    Profilname selbst ('Berechnungsingenieur'), weil Stellenanzeigen
    die Rolle oft genau so benennen.

    Returns:
        Frisches, aktives SearchProfile mit ODER-verknuepften Gruppen.
    """
    return SearchProfile(
        name=BERECHNUNGSINGENIEUR_NAME,
        term_groups=(
            TermGroup(
                label="Rolle und Fachgebiet",
                terms=(
                    "Berechnungsingenieur",
                    "Berechnung",
                    "Festigkeit",
                    "Strukturmechanik",
                ),
            ),
            TermGroup(
                label="Methoden und Tools",
                terms=("FEM", "FEA", "Simulation", "Ansys", "Abaqus"),
            ),
        ),
        group_combination=GroupCombination.ANY,
        active=True,
    )


def phd_spur_profile() -> SearchProfile:
    """Erzeugt das Preset 'PhD-Spur' (PHASE2.md).

    Die PhD-Spur ist ein getrenntes Suchprofil mit eigenen Themen: Robotik
    und Mechatronik, FEM/CFD/Multiphysik, Strukturmechanik, Dynamik und
    Ermuedung, Mehrkoerpersimulation, digitale Zwillinge und intelligente
    Fertigung. Das harte Gate ist dasselbe wie in den anderen Profilen.

    Returns:
        Frisches, aktives SearchProfile mit ODER-verknuepften Gruppen.
    """
    return SearchProfile(
        name=PHD_SPUR_NAME,
        term_groups=(
            TermGroup(
                label="Antrieb und Bewegung",
                terms=("Robotik", "Mechatronik", "Antriebstechnik"),
            ),
            TermGroup(
                label="Simulation",
                terms=("FEM", "CFD", "Multiphysik", "Mehrkörpersimulation"),
            ),
            TermGroup(
                label="Festigkeit und Dynamik",
                terms=("Strukturmechanik", "Dynamik", "Ermüdung", "Schwingung"),
            ),
            TermGroup(
                label="Moderne Methoden",
                terms=("digitaler Zwilling", "intelligente Fertigung"),
            ),
        ),
        group_combination=GroupCombination.ANY,
        active=True,
    )


# Die vier Profile bilden die laufenden Jobsuche-Kategorien ab. Begriffe
# beschreiben Rollen, nicht nur allgemeine Technologien im Anzeigentext.
def good_fit_profile() -> SearchProfile:
    """Berufseinstiegsnahe Maschinenbau-, CAE- und Integrationsstellen."""
    return SearchProfile(
        name="GOOD FIT",
        term_groups=(TermGroup("Passende Einstiegsrollen", (
            "Konstrukteur", "Konstruktionsingenieur", "Entwicklungsingenieur",
            "Berechnungsingenieur", "Versuchsingenieur", "Testingenieur",
            "Validierungsingenieur", "Mechanical Engineer", "Design Engineer",
            "Simulation Engineer", "CAE Engineer", "Robotikingenieur",
            "Automatisierungsingenieur", "Projektingenieur", "Systemingenieur",
            "Applikationsingenieur", "Application Engineer", "Junior Engineer",
            "Junior Konstrukteur", "Trainee", "Ingenieur Versorgungstechnik",
        )),),
        group_combination=GroupCombination.ANY,
        query_terms=(
            "Junior Entwicklungsingenieur", "Konstruktionsingenieur",
            "Berechnungsingenieur FEM", "Testingenieur Maschinenbau",
            "Robotik Ingenieur", "Simulation Engineer", "Projektingenieur Maschinenbau",
            "Validierungsingenieur", "Ingenieur Anlagenplanung",
        ),
        active=True,
    )


def middle_fit_profile() -> SearchProfile:
    """Technische Stellen mit moderaten Erfahrungs- und Branchenluecken."""
    return SearchProfile(
        name="MIDDLE FIT",
        term_groups=(TermGroup("Entwicklung und angrenzende Disziplinen", (
            "Entwicklungsingenieur", "Berechnungsingenieur", "Projektingenieur",
            "Konstruktionsingenieur", "Versuchsingenieur", "Testingenieur",
            "Systemingenieur", "Systems Engineer", "Mechanical Engineer",
            "Simulation Engineer", "CFD Engineer", "CAE Engineer",
            "Automatisierungsingenieur", "Automation Engineer", "Mechatronikingenieur",
            "Integrationsingenieur", "Application Engineer", "Prozessingenieur",
            "Ingenieur Versorgungstechnik", "Netzplaner", "Planungsingenieur",
            "Inbetriebnahmeingenieur", "Commissioning Engineer",
            "CAD Consultant", "NX Consultant", "Technischer Berater CAD",
        )),),
        group_combination=GroupCombination.ANY,
        query_terms=(
            "Projektingenieur Anlagenbau", "Simulation Engineer Digital Twin",
            "CAE Engineer", "Systems Engineer", "Automatisierungsingenieur",
            "Prozessingenieur Fertigung", "Inbetriebnahmeingenieur",
            "Ingenieur Versorgungstechnik", "Technische Gebäudeausrüstung Ingenieur",
            "CAD Consultant Siemens NX", "CAD Consultant",
        ),
        active=True,
    )


def stretch_profile() -> SearchProfile:
    """Ingenieurrollen mit fachlichem Transfer zu Software/AI/Industrie."""
    return SearchProfile(
        name="STRETCH",
        term_groups=(TermGroup("Technologische Querschnittsrollen", (
            "Robotics Engineer", "Robot Service Engineer", "Computer Vision Engineer",
            "Machine Vision Engineer", "Automation Engineer", "Integration Engineer",
            "System Integration Engineer", "Solutions Engineer", "Process Engineer",
            "Industrial Engineer", "Industrial AI Engineer", "MES Engineer",
            "Digital Twin Engineer", "Simulation Engineer", "Field Application Engineer",
            "Application Engineer", "Validierungsingenieur", "Systemingenieur",
            "Prozessingenieur", "Qualitätsingenieur", "Versuchsingenieur",
            "Projektingenieur", "Technischer Projektmanager",
            "Mechatronikingenieur", "Robotikingenieur", "Fertigungsingenieur",
            "Inbetriebnahmeingenieur", "Quereinsteiger Ingenieur",
            "CAD Consultant", "Engineering Consultant",
        )),),
        group_combination=GroupCombination.ANY,
        query_terms=(
            "Robotics Engineer", "Industrial AI Engineer", "Computer Vision Engineer",
            "MES Integration Engineer", "Digital Twin Engineer", "Solutions Engineer",
            "System Integration Engineer", "Automation Engineer", "Prozessingenieur",
            "Fertigungsingenieur", "Field Application Engineer",
        ),
        active=True,
    )


def promotionen_profile() -> SearchProfile:
    """Bezahlte Industrie- und Forschungs-Promotionen in Engineering."""
    return SearchProfile(
        name="PROMOTIONEN",
        term_groups=(TermGroup("Promotionsbezeichnungen", (
            "Doktorand", "Doktorandin", "Promotionsstelle", "Promotion",
            "PhD", "Ph.D.", "Doctoral Researcher", "Doctoral Candidate",
            "Wissenschaftlicher Mitarbeiter", "Wissenschaftliche Mitarbeiterin",
            "Research Associate", "Research Scientist",
        )),),
        group_combination=GroupCombination.ANY,
        query_terms=(
            "Industriepromotion Maschinenbau", "Doktorand Simulation FEM",
            "Promotion CFD", "Doktorand Robotik", "PhD Industrial AI",
            "Wissenschaftlicher Mitarbeiter Digital Twin",
            "Doktorand Automatisierung Fertigung", "Industriepromotion Strukturmechanik",
        ),
        active=True,
    )
