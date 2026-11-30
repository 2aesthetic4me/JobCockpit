"""Matching-Schicht: harte, deterministische Filter ohne LLM-Anteil.

Module:
- profile_filter: Normalisierung, Wortgrenzen-Matching und die
  Suchprofil-Filterfunktion mit Treffererklaerung.
- presets: Voreinstellungen 'Konstrukteur / CAD', 'Berechnungsingenieur'
  und 'PhD-Spur'.
- verification: Status verifiziert | nicht verifiziert mit Nachweis-Regeln.
- application_route: Bewerbungsroute anhand URL und Seitenstruktur.
- eligibility_gate: hartes Gate mit sieben Ausschlussgruenden und
  Pruef-Vermerken bei Mehrdeutigkeit.
- fit_classes: Kernmatch, sinnvolle Dehnung und Fernkandidat mit
  Pflicht- und Wunschanforderungen.
- screening: Sieblauf Gate vor Fit vor optionaler LLM-Begruendung.
"""
