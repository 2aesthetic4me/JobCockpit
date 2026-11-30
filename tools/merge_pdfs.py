"""Merge the user's existing PDFs locally, without changing input files."""
from pathlib import Path
import argparse
import tempfile
from pypdf import PdfReader, PdfWriter

def merge(paths: list[Path], output: Path) -> int:
    if not paths or output.exists() or output.resolve() in {p.resolve() for p in paths}:
        raise ValueError('Neue, noch nicht existierende Ausgabedatei waehlen.')
    if any(not p.is_file() for p in paths):
        raise FileNotFoundError('Eine Eingabe-PDF fehlt.')
    writer = PdfWriter()
    count=0
    for p in paths:
        reader=PdfReader(str(p))
        if reader.is_encrypted or not reader.pages:
            raise ValueError(f'PDF verschluesselt oder leer: {p.name}')
        count += len(reader.pages)
        writer.append(reader)
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        draft=Path(temp)/'merge.pdf'
        writer.write(str(draft))
        if len(PdfReader(str(draft)).pages)!=count:
            raise ValueError('Seitenzahlpruefung fehlgeschlagen.')
        # Exclusive create avoids overwriting a file even if created concurrently.
        with output.open('xb') as f: f.write(draft.read_bytes())
    return count

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('inputs', type=Path, nargs='+')
    a=p.parse_args(); print(f'{merge(a.inputs,a.output)} Seiten geschrieben: {a.output}'); return 0
if __name__=='__main__': raise SystemExit(main())
