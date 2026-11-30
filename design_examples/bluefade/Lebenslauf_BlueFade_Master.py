#!/usr/bin/env python3
"""Personenfreie BlueFade-CV-Designreferenz, abgeleitet vom November-Master.
Originale Textfunktionen und Koordinaten; grafische Basis neu gezeichnet,
damit weder alte personenbezogene PDF-Objekte noch Foto eingebettet werden.
Eigenes Foto optional. Keine Original-PDF oder Hash-Sperre erforderlich.
"""
from pathlib import Path
import argparse, json
import fitz

DARK=(18/255,26/255,33/255)
BLUE=(14/255,79/255,128/255)
GREY=(87/255,99/255,110/255)
WHITE=(1,1,1)


def textwidth(t, fs, font):
    return fitz.get_text_length(t, fontname=font, fontsize=fs)


def put(page,x,base,t,fs=8.0,color=DARK,bold=False,max_width=None):
    font='hebo' if bold else 'helv'
    if max_width is not None and textwidth(t,fs,font)>max_width+0.2:
        raise RuntimeError(f'Zeile zu lang: {t!r}, {textwidth(t,fs,font):.1f} > {max_width:.1f}')
    page.insert_text((x,base),t,fontname=font,fontsize=fs,color=color,overlay=True)


def right(page,x,base,t,fs=7.8,color=GREY):
    put(page,x-textwidth(t,fs,'helv'),base,t,fs,color)


def wrap(text,fontsize,width,font='helv'):
    current=''; out=[]
    for w in text.split():
        trial=(current+' '+w).strip()
        if current and textwidth(trial,fontsize,font)>width:
            out.append(current);current=w
        else:
            current=trial
    if current: out.append(current)
    for line in out:
        if textwidth(line,fontsize,font)>width+0.5:raise RuntimeError('Wort zu lang: '+line)
    return out


def lines(page,x,baseline,t,fs=8.0,width=372,linegap=9.6,color=DARK):
    if isinstance(t,str): t=wrap(t,fs,width)
    for i,line in enumerate(t):put(page,x,baseline+i*linegap,line,fs,color,max_width=width)
    return baseline+len(t)*linegap


def bullet(page,x,baseline,t,fs=7.95,width=365,linegap=9.4):
    page.draw_circle((x-9.5,baseline-2.9),radius=1.35,color=DARK,fill=DARK,overlay=True)
    return lines(page,x,baseline,t,fs,width,linegap)


def entry(page,y,title,date,company,bullets):
    # y = Titel-Baseline; homogener Abstand bei den fünf Praxisstationen
    put(page,178,y,title,9.0,DARK,True,max_width=345)
    right(page,563,y,date,7.8)
    put(page,178,y+12.1,company,7.65,GREY,max_width=385)
    cursor=y+25.0
    for b in bullets:
        cursor=bullet(page,189,cursor,b,width=370,linegap=9.35)+3.0
    return cursor+3.0


def sidebar_bullets(page, x, bases, text):
    for y,t in zip(bases,text):
        put(page,x,y,t,7.2,max_width=112)


def card(page, c):
    x=c['x']; y=c['y']; width=236
    # Die Karte übernimmt die ursprüngliche Textgeometrie; Rahmen werden neu gezeichnet.
    put(page,x+21,y,c['title'],9.35,BLUE,True,max_width=width-15)
    # kurze Einstiegszeile, dann zwei Belege und kompakte Tools - nicht bloße Stichwortwiederholung
    yy=lines(page,x,y+12.8,c['intro'],fs=8.0,width=width,linegap=9.0)
    yy+=4
    for b in c['bullets']:
        yy=bullet(page,x+11,yy,b,fs=7.55,width=width-11,linegap=8.65)
        yy+=4.2
    tool_base=c['tools_y']
    if yy>tool_base-2:
        raise RuntimeError(f"Karte {c['title']} überfüllt ({yy:.1f} > {tool_base-2:.1f})")
    put(page,x,tool_base,'Tools:',7.0,GREY,True)
    put(page,x+23,tool_base,c['tools'],7.05,GREY,max_width=width-23)


PAGE=(595.2756,841.8898)
POSITIONS=[(42,119,202),(313.6,119,212),(42,246.5,320),(313.6,255,339),
           (42,365.5,439),(313.6,383,458),(42,484.5,567),(313.6,502,585)]

def section(page,x,y,label,end=563):
    put(page,x,y,label,8.2,BLUE,True,max_width=end-x)
    page.draw_line((x,y+5),(end,y+5),color=(.76,.83,.88),width=.6)

def render_cv(data, output):
    if len(data.get('cards',[]))>8: raise ValueError('Maximal acht Kompetenzkarten')
    doc=fitz.open(); p=doc.new_page(width=PAGE[0],height=PAGE[1])
    # Cleanly generated vector background, no copied PDF assets.
    for i in range(120):
        t=i/119
        col=(.72+.25*t,.88+.10*t,.96+.04*t)
        p.draw_rect(fitz.Rect(i*158/120,0,(i+1)*158/120+.75,PAGE[1]),color=None,fill=col)
    photo=fitz.Rect(21,59,135,200)
    if data.get('photo_path'):
        p.insert_image(photo,filename=data['photo_path'],keep_proportion=True)
    else:
        p.draw_rect(photo,color=(.70,.80,.85),fill=(.88,.93,.95),width=.6)
        put(p,45,130,'Eigenes Foto',8,GREY)
    for y,label,key,limit in [(221,'KONTAKT','contact',4),(296,'KURZPROFIL','short_profile',5),(387,'SPRACHEN','languages',3),(443,'ARBEITSWEISE','workstyle',5)]:
        put(p,24,y,label,8.2,BLUE,True)
        values=data.get(key,[])
        if len(values)>limit: raise ValueError(f'Zu viele Zeilen: {key}')
        sidebar_bullets(p,24,[y+18+i*11.3 for i in range(len(values))],values)
    put(p,178,53,data['name'],23,DARK,True,max_width=385)
    put(p,178,78,data['headline'],12,BLUE,max_width=384)
    put(p,178,98,data['tagline'],8.55,DARK,True,max_width=385)
    p.draw_line((178,110),(563,110),color=(.74,.81,.86),width=2)
    section(p,178,131,'PROFIL')
    end=lines(p,178,151,data['profile'],fs=8.6,width=384,linegap=10.8)
    if end>226: raise ValueError('Profil zu lang')
    section(p,178,241,'PRAXIS & PROJEKTE')
    y=260
    for e in data.get('experience',[]):
        y=entry(p,y,e['title'],e['period'],e['organization'],e.get('details',[]))
    if y>595: raise ValueError('Praxisabschnitt zu lang')
    p.draw_line((178,600),(563,600),color=(.76,.83,.88),width=.6)
    section(p,178,619,'STUDIUM & QUALIFIKATION')
    y=638
    for e in data.get('education',[]):
        put(p,178,y,e['organization'],8.8,DARK,True,max_width=260)
        right(p,563,y,e['period'],7.6)
        put(p,178,y+12,e['title'],8,max_width=385)
        y=lines(p,178,y+23,e.get('details',[]),fs=7.5,width=385,linegap=8.8,color=GREY)+15
        if y>812: raise ValueError('Ausbildungsabschnitt zu lang')
    right(p,563,822,'Curriculum Vitae',6.8)
    p2=doc.new_page(width=PAGE[0],height=PAGE[1])
    p2.draw_rect(fitz.Rect(0,0,PAGE[0],63),color=None,fill=(.92,.96,.98))
    put(p2,32,31,data['name'],15,DARK,True,max_width=360)
    put(p2,32,47,'Technisches Kompetenzprofil',9.5,BLUE)
    right(p2,563,47,'2/2',7.4)
    section(p2,32,86,'METHODISCHE KOMPETENZ')
    for (x,y,tools_y),c in zip(POSITIONS,data.get('cards',[])):
        rect=fitz.Rect(x-10,y-14,x+249,tools_y+15)
        p2.draw_rect(rect,color=(.78,.85,.89),fill=(248/255,250/255,252/255),width=.65)
        card(p2,dict(c,x=x,y=y,tools_y=tools_y))
    section(p2,32,635,'SOFTWARE & TOOLCHAINS')
    y=655
    for e in data.get('toolchains',[]):
        put(p2,32,y,e['category'],7.5,BLUE,True,max_width=125)
        put(p2,162,y,e['tools'],7.4,DARK,max_width=400)
        y+=14
        if y>811: raise ValueError('Toolchain-Abschnitt zu lang')
    right(p2,563,822,'Curriculum Vitae',6.8)
    doc.set_metadata({'title':'Curriculum Vitae','author':'','subject':'BlueFade CV'})
    output=Path(output); output.parent.mkdir(parents=True,exist_ok=True)
    doc.save(output,garbage=4,deflate=True);doc.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path);parser.add_argument('output',type=Path)
    a=parser.parse_args(); render_cv(json.loads(a.input.read_text(encoding='utf-8')),a.output)

if __name__=='__main__':main()
