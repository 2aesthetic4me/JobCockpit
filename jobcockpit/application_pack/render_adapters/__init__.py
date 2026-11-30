"""Adapter-Skripte fuer die Vorlagen-Renderer in ``templates/`` (T58).

Die Vorlagenskripte selbst bleiben unveraendert. Dieses Paket enthaelt pro
Lebenslauf-Vorlage ein kleines Startskript, das die Vorlage zur Laufzeit
laedt, personliche Pfade der Vorlage (Foto) auf die Dateien im
Vorlagenordner umstellt und den Druck mit absolutem Ausgabepfad aufruft.
Die Skripte werden vom Renderer-Unterprozess
(``jobcockpit.application_pack.renderer.render_pdf``) als
``python <adapter> data.json out.pdf`` gestartet und importieren deshalb
kein anderes Modul von JobCockpit.
"""
