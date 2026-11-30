"""Neutral community PDF templates. No personal data, no AI calls, no sending.

Input JSON contains only user-approved facts and final letter text. The
separate community template does not modify personal original renderers.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether
from pypdf import PdfReader
from tools.merge_pdfs import merge

NAVY=colors.HexColor('#163D59')
INK=colors.HexColor('#202A32')
MUTED=colors.HexColor('#4C606D')
STYLES={
 'name': ParagraphStyle('name',fontName='Helvetica-Bold',fontSize=22,leading=26,textColor=NAVY,spaceAfter=5),
 'section': ParagraphStyle('section',fontName='Helvetica-Bold',fontSize=12,leading=15,textColor=NAVY,spaceBefore=13,spaceAfter=5,keepWithNext=True),
 'body': ParagraphStyle('body',fontName='Helvetica',fontSize=10.5,leading=15,textColor=INK,spaceAfter=8),
 'meta': ParagraphStyle('meta',fontName='Helvetica',fontSize=9,leading=12,textColor=MUTED,spaceAfter=4),
 'entry': ParagraphStyle('entry',fontName='Helvetica-Bold',fontSize=10.5,leading=14,textColor=INK,spaceBefore=5,spaceAfter=3),
}

def text(value, field='Text', maxlen=2500):
    if not isinstance(value,str) or not value.strip() or len(value)>maxlen or any(ord(c)<32 and c not in '\n\t' for c in value):
        raise ValueError(f'Ungültiges Feld: {field}')
    # Helvetica/WinAnsi cannot display arbitrary scripts. Fail rather than silently replace.
    try: value.encode('cp1252')
    except UnicodeEncodeError as e: raise ValueError(f'Nicht unterstützte Schriftzeichen in {field}') from e
    return value.strip()

def lines(values, field, limit=20):
    if not isinstance(values,list) or len(values)>limit: raise ValueError(f'Ungültige Liste: {field}')
    return [text(v,field) for v in values]

def p(value,style='body'):
    return Paragraph(escape(value).replace('\n','<br/>'),STYLES[style])

def frame(canvas, doc):
    w,h=A4; canvas.setStrokeColor(NAVY); canvas.setLineWidth(2)
    canvas.line(48,h-32,w-48,h-32)
    canvas.setFont('Helvetica',8); canvas.setFillColor(MUTED)
    canvas.drawRightString(w-48,26,str(doc.page))

def render(path, story, title, pages):
    doc=SimpleDocTemplate(str(path),pagesize=A4,leftMargin=48,rightMargin=48,topMargin=49,bottomMargin=45,title=title,author='')
    doc.build(story,onFirstPage=frame,onLaterPages=frame)
    reader=PdfReader(str(path)); n=len(reader.pages)
    if not 1<=n<=pages: raise ValueError(f'{title}: {n} Seiten, maximal {pages}. Texte kürzen.')
    return n

def build(profile, letter, certificates, output: Path):
    if output.exists(): raise ValueError('Neuen Ausgabeordner wählen; niemals überschreiben.')
    name=text(profile['name'],'name',100)
    contact=lines(profile['contact'],'contact',5)
    if not contact: raise ValueError('Kontakt fehlt')
    heading=[p(name,'name'),p(' | '.join(contact),'meta'),Spacer(1,12)]
    recipient=lines(letter['recipient_lines'],'recipient_lines',6)
    body=lines(letter['paragraphs'],'paragraphs',6)
    if not recipient or not body: raise ValueError('Empfänger und Absätze sind Pflicht')
    cover=heading+[p('\n'.join(recipient)),p(text(letter['date'],'date',50),'meta'),Spacer(1,8),p(text(letter['subject'],'subject',150),'section'),p(text(letter['greeting'],'greeting',120))]
    cover += [p(v) for v in body]+[p(text(letter['closing'],'closing',100)),p(name,'entry')]
    cv=[p(name,'name'),p(' | '.join(contact),'meta')]
    if profile.get('summary'): cv.extend([p('Profil','section'),p(text(profile['summary'],'summary',900))])
    for key,label in [('experience','Berufserfahrung'),('education','Ausbildung & Studium')]:
        entries=profile.get(key,[])
        if not isinstance(entries,list) or len(entries)>30: raise ValueError(f'Ungültige Einträge: {key}')
        if entries: cv.append(p(label,'section'))
        for entry in entries:
            block=[p(text(entry['title'],'title',180),'entry'),p(text(entry['period'],'period',80)+' | '+text(entry['organization'],'organization',180),'meta')]
            block += [p('• '+v) for v in lines(entry.get('details',[]),'details',10)]
            cv.append(KeepTogether(block))
    for key,label in [('skills','Kenntnisse'),('languages','Sprachen')]:
        values=lines(profile.get(key,[]),key,30)
        if values: cv.extend([p(label,'section'),p(' · '.join(values))])
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage=Path(tmp)/'documents';stage.mkdir()
        a=stage/'01_Anschreiben.pdf';b=stage/'02_Lebenslauf.pdf'
        render(a,cover,'Anschreiben',1); render(b,cv,'Lebenslauf',2)
        inputs=[a,b]
        if certificates:
            c=stage/'03_Nachweise.pdf';merge(certificates,c);inputs.append(c)
        n=merge(inputs,stage/'00_Bewerbungsmappe.pdf')
        # Atomic rename on the same filesystem; no preexisting output accepted.
        if output.exists(): raise ValueError('Ausgabeordner inzwischen vorhanden')
        stage.rename(output)
    return n

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',type=Path,required=True);parser.add_argument('--letter',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--certificates',type=Path,nargs='*',default=[])
    a=parser.parse_args()
    try: n=build(json.loads(a.profile.read_text(encoding='utf-8')),json.loads(a.letter.read_text(encoding='utf-8')),a.certificates,a.output)
    except (ValueError,KeyError,OSError,TypeError) as e: parser.exit(2,f'ABBRUCH: {e}\n')
    print(f'{n} Seiten in {a.output}; visuell prüfen; nichts versendet.')
    return 0
if __name__=='__main__': raise SystemExit(main())
