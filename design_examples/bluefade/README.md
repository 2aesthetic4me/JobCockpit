# BlueFade – Python-Designvorlagen

Personenfreie Ableitungen der ursprünglichen JobCockpit-Anschreiben- und Lebenslaufgeneratoren. Die bestehenden neutralen Community-Generatoren bleiben verfügbar. Diese Vorlagen sind separat ausführbar; eine GUI-Auswahl ist noch nicht integriert.

- `Anschreiben_BlueFade_Master.py`: ursprüngliche Farben, Verlauf, Typografie, Positionen und Umbruchregeln. Name und Kontakt aus JSON, optionale eigene Unterschrift über `signature_path`.
- `Lebenslauf_BlueFade_Master.py`: ursprüngliche Text- und Kartenfunktionen, Positionen und Farben; die PDF-Hintergrundgrafik ist neu aus Vektoren aufgebaut (kein Pixel-für-Pixel-Klon, keine Original-Icons, keine persönlichen PDF-Objekte). Eigenes Foto über `photo_path` optional.

## Ausführen

```bash
pip install reportlab PyMuPDF
python Anschreiben_BlueFade_Master.py anschreiben.example.json Anschreiben.pdf
python Lebenslauf_BlueFade_Master.py lebenslauf.example.json Lebenslauf.pdf
```

Die JSON-Beispiele sind fiktiv. Für eigene Bewerbungen in lokale Dateien kopieren, mit eigenen belegbaren Daten ausfüllen und PDF visuell prüfen. Eigene JSON-Dateien, Fotos, Signaturen und Ausgaben niemals ins Repository committen. Kein automatischer Versand.
