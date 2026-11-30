"""JobCockpit: breadth-first discovery -> one SQLite read-only match -> persistent review queue.

INVARIANTS:
 * No application submission, email, file upload, or write to canonical SQLite.
 * Official, explicitly approved, publicly readable feeds only; no LinkedIn/Indeed scraping.
 * SQL matching is location + employer + role aware and job-id aware.
 * Candidate scoring is triage, NEVER a Good-Fit approval.
 * All access is HTTPS with certificate validation and bounded responses/timeouts.

Run: python discover_batch_pipeline.py --db canonical.db --queue queue.db --config sources.json --output report.json
Offline: ... --input-json leads.json --no-network
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_RESPONSE = 7_000_000
MAX_PER_SOURCE = 200
SLUG = re.compile(r'^[a-z0-9][a-z0-9-]{1,80}$', re.I)
GOOD_ROLE = re.compile(r'(ingenieur|engineer|konstrukteur|entwickler|design|mechanic|mechanical|robot|simulation|\bfem\b|\bcae\b|test|validier|mechatron|manufactur|fertigung|\bcfd\b|\bversuch)', re.I)
BAD_ROLE = re.compile(r'(\b(senior|lead|principal|director|head of|internship|werkstudent|praktikant|apprentice|ausbildung)\b|\bphd\b|\bdoctoral\b)',re.I)
TECH_ROLE = re.compile(r'(konstruk|design|mechanic|maschinenbau|robot|mechatron|structur|\bfem\b|\bcae\b|\bcfd\b|versuch|validier|manufactur|fertigung|pruef|prüf)',re.I)


def norm(value: Any) -> str:
    s = unicodedata.normalize('NFKD', str(value or '').casefold())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^a-z0-9]+',' ',s).split())


def clean_text(v: Any) -> str:
    return re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',str(v or '')))).strip()[:12000]


def clean_url(v: Any) -> str:
    """Stable URL identity; retain nontracking parameters only for unknown providers."""
    p=urllib.parse.urlsplit(str(v or ''))
    if p.scheme.lower()!='https' or not p.hostname or p.username or p.password or p.port:
        return ''
    if p.hostname in {'localhost'} or p.hostname.endswith(('.local','.internal','.localhost')):
        return ''
    q=urllib.parse.parse_qsl(p.query,keep_blank_values=True)
    q=[(k,val) for k,val in q if not (k.lower().startswith('utm_') or k.lower() in {'source','ref','referrer','tracking','trackingid','gh_src','language','lang','fbclid','gclid','jobdbpvid','lever-source'})]
    query=urllib.parse.urlencode(sorted(q))
    return urllib.parse.urlunsplit(('https',p.netloc.lower(),p.path.rstrip('/'),query,''))


def official_identity(v: Any) -> str:
    url=clean_url(v)
    if not url:return ''
    u=urllib.parse.urlsplit(url)
    h=u.hostname.lower(); path=u.path
    m=None
    if h.endswith(('.personio.de','.personio.com')):
        m=re.search(r'/job/(\d+)(?:/|$)',path,re.I)
        if m:return f'personio:{h}:{m.group(1)}'
    if h in {'join.com','www.join.com'}:
        m=re.fullmatch(r'/companies/([\w-]+)/(\d+)(?:-[^/]*)?',path,re.I)
        if m:return f'join:{m.group(1).lower()}:{m.group(2)}'
    if h in {'boards.greenhouse.io','job-boards.greenhouse.io','boards-api.greenhouse.io'}:
        m=re.search(r'(?:/jobs/|/)(\d+)(?:/|$)',path)
        if m:return f'greenhouse:{m.group(1)}'
    if h=='www.arbeitsagentur.de' and '/jobdetail/' in path:
        return 'ba:'+path.rsplit('/',1)[-1]
    if h.endswith('smartrecruiters.com'):
        m=re.search(r'/(\d{5,})(?:-|/|$)',path)
        if m:return 'smartrecruiters:'+m.group(1)
    if h in {'jobs.lever.co','api.lever.co'}:
        m=re.search(r'/([0-9a-f-]{32,36})(?:/|$)',path,re.I)
        if m:return 'lever:'+m.group(1).lower()
    return 'url:'+url


def sha(v: str) -> str:return hashlib.sha256(v.encode('utf-8')).hexdigest()[:24]


def pick(v: dict, *keys: str, default: str='') -> str:
    for k in keys:
        if v.get(k) is not None and v[k]!='':return str(v[k])
    return default


@dataclass
class Lead:
    company: str
    title: str
    location: str
    url: str
    source: str
    description: str = ''
    external_id: str = ''
    track: str = ''
    def key(self) -> str:
        ident=official_identity(self.url)
        # URL identity can change across sources, fallback maps broad duplicates later.
        return sha(ident if ident else '|'.join([norm(self.company),norm(self.title),norm(self.location)]))


def parse_lead(item: dict, source: str='import') -> Lead | None:
    if not isinstance(item,dict):return None
    location=item.get('location','')
    if isinstance(location,dict):location=', '.join(str(location.get(k,'')) for k in ('city','country') if location.get(k))
    lead=Lead(company=pick(item,'company','employer','arbeitgeber','firma'),
              title=pick(item,'title','titel','name'),location=str(location or ''),
              url=clean_url(pick(item,'url','job_url','absolute_url','postingUrl')),
              source=pick(item,'source',default=source),
              description=clean_text(pick(item,'description','text','content')),
              external_id=pick(item,'external_id','job_id','refnr'),track=pick(item,'track'))
    return lead if lead.company and lead.title and lead.url else None


class Reader:
    def __init__(self,timeout: int=12):self.timeout=timeout
    def get(self, url: str, headers: dict|None=None) -> bytes:
        if not clean_url(url):raise ValueError('Only public HTTPS endpoints allowed')
        req=urllib.request.Request(url,headers={'User-Agent':'JobCockpitResearch/1.0 (read-only)','Accept':'application/json,application/xml,text/xml,application/rss+xml,*/*',**(headers or {})},method='GET')
        with urllib.request.urlopen(req,timeout=self.timeout) as res:
            length=res.headers.get('Content-Length')
            if length and int(length)>MAX_RESPONSE:raise ValueError('Response over size limit')
            body=res.read(MAX_RESPONSE+1)
            if len(body)>MAX_RESPONSE:raise ValueError('Response over size limit')
            return body


def collect_ba(reader: Reader, terms: list[str], cities: list[str], max_queries=8) -> list[Lead]:
    """BA interface is community documented, not an official stable public API."""
    out=[];idx=0
    for term in terms:
        for city in cities:
            if idx>=max_queries:return out
            idx+=1
            query=urllib.parse.urlencode({'angebotsart':1,'page':1,'pav':'false','size':100,'umkreis':50,'was':term,'wo':city})
            url='https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/app/jobs?'+query
            raw=json.loads(reader.get(url,{'X-API-Key':os.getenv('JOBCOCKPIT_BA_API_KEY','jobboerse-jobsuche')}))
            for d in raw.get('stellenangebote',[])[:MAX_PER_SOURCE]:
                ref=str(d.get('refnr') or d.get('referenznummer') or '')
                if not ref:continue
                loc=d.get('arbeitsort') or {};loc=loc if isinstance(loc,dict) else {}
                one=parse_lead({'company':d.get('arbeitgeber') or d.get('firma'),'title':d.get('titel') or d.get('stellenangebotsTitel'),
                   'location':', '.join(filter(None,[str(loc.get('ort','')),str(loc.get('region',''))])),
                   'url':'https://www.arbeitsagentur.de/jobsuche/jobdetail/'+urllib.parse.quote(ref,safe='-'),
                   'external_id':ref,'source':'BA (community API, verify employer)'})
                if one:out.append(one)
    return out


def collect_personio(reader: Reader, boards: list[str]) -> list[Lead]:
    out=[]
    for board in boards:
        if not SLUG.fullmatch(board):raise ValueError('Invalid Personio board slug')
        host=f'{board}.jobs.personio.de'
        raw=reader.get(f'https://{host}/xml?language=de')
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('Unsafe XML entity declaration')
        root=ET.fromstring(raw)
        for pos in root.findall('.//position')[:MAX_PER_SOURCE]:
            def field(k):return ''.join(pos.find(k).itertext()).strip() if pos.find(k) is not None else ''
            jid=field('id')
            if not jid.isdigit():continue
            desc=' '.join(x.text or '' for x in pos.findall('.//jobDescription//value'))
            one=parse_lead({'company':board,'title':field('name'),'location':field('office') or field('city'),
              'url':f'https://{host}/job/{jid}','description':desc,'external_id':jid,'source':'Personio XML'})
            if one:out.append(one)
    return out


def collect_greenhouse(reader:Reader, boards:list[str])->list[Lead]:
    out=[]
    for board in boards:
        if not SLUG.fullmatch(board):raise ValueError('Invalid Greenhouse board slug')
        raw=json.loads(reader.get(f'https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true'))
        for x in raw.get('jobs',[])[:MAX_PER_SOURCE]:
            jid=str(x.get('id') or '')
            if not jid.isdigit():continue
            one=parse_lead({'company':board,'title':x.get('title'),'location':(x.get('location') or {}).get('name','') if isinstance(x.get('location'),dict) else x.get('location',''),
                'url':x.get('absolute_url') or f'https://job-boards.greenhouse.io/{board}/jobs/{jid}',
                'description':x.get('content',''),'external_id':jid,'source':'Greenhouse public API'})
            if one:out.append(one)
    return out


def collect_ashby(reader:Reader,board:str)->list[Lead]:
    if not SLUG.fullmatch(board):raise ValueError('Invalid Ashby board slug')
    raw=json.loads(reader.get(f'https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=false'))
    out=[]
    for x in (raw.get('jobs') or [])[:MAX_PER_SOURCE]:
        url=x.get('jobUrl') or x.get('applyUrl') or ''
        one=parse_lead({'company':board,'title':x.get('title'),'location':x.get('location'),'url':url,
                        'description':x.get('descriptionPlain') or x.get('descriptionHtml'),
                        'external_id':x.get('id'),'source':'Ashby public postings'})
        if one:out.append(one)
    return out


def collect_smartrecruiters(reader:Reader,company:str,terms:list[str])->list[Lead]:
    if not SLUG.fullmatch(company):raise ValueError('Invalid SmartRecruiters company slug')
    out=[]
    for term in terms[:3]:
        u=f'https://api.smartrecruiters.com/v1/companies/{company}/postings?'+urllib.parse.urlencode({'q':term,'limit':100,'country':'de'})
        raw=json.loads(reader.get(u))
        for x in raw.get('content',[])[:MAX_PER_SOURCE]:
            jid=str(x.get('id') or '')
            loc=x.get('location') or {}
            one=parse_lead({'company':company,'title':x.get('name'),'location':loc,
               'url':x.get('postingUrl') or (f'https://jobs.smartrecruiters.com/{company}/{jid}' if jid else ''),
               'external_id':jid,'source':'SmartRecruiters public API'})
            if one:out.append(one)
    return out


def collect_rss(reader:Reader,url:str,name:str)->list[Lead]:
    """Only a source endpoint supplied by the approved canonical job_sources table."""
    if not url.startswith('https://') or not re.search(r'/services/rss/job/',url):raise ValueError('Unapproved RSS URL')
    raw=reader.get(url)
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('Unsafe XML')
    root=ET.fromstring(raw)
    out=[]
    for i in root.findall('.//item')[:MAX_PER_SOURCE]:
        def field(k):return (i.findtext(k) or '').strip()
        lead=parse_lead({'company':name,'title':field('title'),'location':'','url':field('link'),
                         'description':field('description'),'source':'SuccessFactors RSS'})
        if lead:out.append(lead)
    return out


def score(lead: Lead)->int:
    t=norm(lead.title);description=norm(lead.description[:1500]);s=0
    if GOOD_ROLE.search(t):s+=3
    if TECH_ROLE.search(t):s+=3
    if BAD_ROLE.search(t):s-=8
    if re.search(r'junior|graduate|berufseinsteiger|entry',t):s+=2
    if re.search(r'mechanic|maschinenbau|mechanisch|konstruk|\bfem\b|\bcae\b|sondermaschinen',t):s+=2
    if re.search(r'solidworks|siemens nx|abaqus|optistruct|python|robotik|fem',description):s+=1
    return s


def load_existing(db:Path)->list[dict]:
    if not db.is_file():raise FileNotFoundError(db)
    uri=db.resolve().as_uri()+'?mode=ro'
    c=sqlite3.connect(uri,uri=True);c.row_factory=sqlite3.Row
    if c.execute('pragma integrity_check').fetchone()[0]!='ok':raise RuntimeError('Canonical SQL integrity error')
    a=[dict(r) for r in c.execute("select company_name company,title,location,url,'history' category,disposition status from seen_jobs")]
    a.extend(dict(r) for r in c.execute("select co.name company,a.title,a.location,a.url,'application' category,s.code status from applications a join companies co on co.id=a.company_id join statuses s on s.id=a.status_id"))
    c.close()
    for r in a:
        r['_name']=norm(r['company']);r['_title']=norm(r['title']);r['_location']=norm(r['location']);r['_identity']=official_identity(r['url'])
    return a


def match_history(lead:Lead,rows:list[dict])->tuple[str,str]:
    ident=official_identity(lead.url);cn=norm(lead.company);ti=norm(lead.title);lo=norm(lead.location)
    # Firmenslugs are often not the full legal company name; identity match is more trustworthy.
    for r in rows:
        if ident and r['_identity'] and ident==r['_identity']:
            return 'known',f"Exact link/ID in {r['category']}: {r['status']}"
    similar=[r for r in rows if cn==r['_name'] and ti==r['_title']]
    for r in similar:
        if lo and r['_location'] and lo==r['_location']:
            # For distinct stable job IDs, do not silently consider equal title+city a hard duplicate.
            if ident and r['_identity'] and ident!=r['_identity'] and not ident.startswith('url:') and not r['_identity'].startswith('url:'):
                return 'possible_duplicate',f"Same company/title/location but different job ID ({r['category']})"
            return 'known',f"Same company/title/location in {r['category']}: {r['status']}"
    if similar:
        return 'possible_duplicate','Same company/title but location differs or unavailable; needs human review'
    return 'new','No exact historical identity or company/title/location match'


def init_queue(path:Path)->sqlite3.Connection:
    path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path);c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS candidates (
      candidate_key TEXT PRIMARY KEY,company TEXT NOT NULL,title TEXT NOT NULL,location TEXT,url TEXT NOT NULL,
      source TEXT NOT NULL,external_id TEXT,description TEXT,assigned_track TEXT,
      stage TEXT NOT NULL,match_reason TEXT,triage_score INTEGER NOT NULL,
      first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,review_notes TEXT DEFAULT '',
      manual_decision TEXT DEFAULT '',raw_json TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS idx_candidates_stage_score ON candidates(stage,triage_score DESC);
      CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
      raw_count INTEGER NOT NULL, unique_count INTEGER NOT NULL, checked_count INTEGER NOT NULL,
      known_count INTEGER NOT NULL, possible_count INTEGER NOT NULL, new_count INTEGER NOT NULL,
      target_met INTEGER NOT NULL,source_errors TEXT,report_json TEXT NOT NULL);
    ''')
    return c


def merge_queue(c:sqlite3.Connection,lead:Lead,stage:str,reason:str,triage:int)->str:
    now=datetime.now(timezone.utc).isoformat();key=lead.key()
    old=c.execute('select stage,manual_decision,first_seen from candidates where candidate_key=?',(key,)).fetchone()
    # Prevent overwriting manually reviewed/accepted/rejected statuses.
    if old and old['manual_decision']:
        stage=old['stage']
    c.execute('''INSERT INTO candidates(candidate_key,company,title,location,url,source,external_id,description,
      assigned_track,stage,match_reason,triage_score,first_seen,last_seen,raw_json)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
      ON CONFLICT(candidate_key) DO UPDATE SET company=excluded.company,title=excluded.title,
      location=CASE WHEN excluded.location!='' THEN excluded.location ELSE candidates.location END,
      source=excluded.source,description=excluded.description,stage=excluded.stage,
      match_reason=excluded.match_reason,triage_score=excluded.triage_score,last_seen=excluded.last_seen,
      raw_json=excluded.raw_json''',
      (key,lead.company,lead.title,lead.location,lead.url,lead.source,lead.external_id,lead.description,
       lead.track,stage,reason,triage,old['first_seen'] if old else now,now,json.dumps(asdict(lead),ensure_ascii=False)))
    return key


def _dedup_batch(leads:list[Lead])->list[Lead]:
    seen=set();out=[]
    for job in leads:
        # Identical employer+role+location and same canonical URL in one run count once.
        signature=(norm(job.company),norm(job.title),norm(job.location),official_identity(job.url))
        if signature not in seen:
            out.append(job);seen.add(signature)
    return out


def pipeline(db:Path,queue:Path,config:dict,reader:Reader|None=None,input_jobs:list|None=None,no_network:bool=False)->dict:
    """Find many leads FIRST, then one SQL scan, then persist ranked review queue."""
    if db.resolve() == queue.resolve() or (db.exists() and queue.exists() and db.samefile(queue)):
        raise ValueError("Profil-Datenbank und Review-Queue muessen getrennte Dateien sein.")
    reader=reader or Reader()
    raw=[];errors=[];used=[]
    for j in input_jobs or []:
        lead=parse_lead(j)
        if lead:raw.append(lead)
    if not no_network:
        terms=config.get('terms') or ['Konstrukteur Maschinenbau','Berechnungsingenieur FEM','Robotik Ingenieur']
        cities=config.get('locations') or ['Ulm','Stuttgart','Deutschland']
        approved_db_sources=[]
        con=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True);con.row_factory=sqlite3.Row
        approved_db_sources=[dict(r) for r in con.execute("select name,source_type,endpoint,base_url,search_url_template from job_sources where enabled=1 and approval_status='freigegeben' and source_type in ('ba_api','greenhouse','ashby','smartrecruiters','successfactors_rss')")]
        con.close()
        for s in approved_db_sources:
            typ=s['source_type'];name=s['name'];endpoint=s.get('endpoint') or ''
            try:
                if typ=='ba_api':leads=collect_ba(reader,terms,cities,int(config.get('max_ba_queries',6)))
                elif typ=='greenhouse':
                    m=re.search(r'/boards/([\w-]+)/jobs',endpoint);leads=collect_greenhouse(reader,[m.group(1)]) if m else []
                elif typ=='ashby':
                    m=re.search(r'/job-board/([\w-]+)',endpoint);leads=collect_ashby(reader,m.group(1)) if m else []
                elif typ=='smartrecruiters':
                    m=re.search(r'/companies/([\w-]+)/postings',endpoint);leads=collect_smartrecruiters(reader,m.group(1),terms) if m else []
                elif typ=='successfactors_rss':
                    # Use only the archived, approved endpoint; do not guess new domains.
                    url=endpoint.replace('{q}',urllib.parse.quote(terms[0],safe=''))
                    leads=collect_rss(reader,url,name)
                else:leads=[]
                raw.extend(leads);used.append({'source':name,'type':typ,'count':len(leads)})
            except Exception as exc:
                errors.append({'source':name,'error':f'{type(exc).__name__}: {exc}'[:300]})
        for slug in config.get('personio_boards',[]):
            try:
                vals=collect_personio(reader,[slug]);raw.extend(vals);used.append({'source':slug,'type':'personio','count':len(vals)})
            except Exception as exc:errors.append({'source':slug,'error':str(exc)[:300]})
    raw_count=len(raw)
    unique=_dedup_batch(raw)
    # Important: canonical read-only matching is after broad discovery, once per batch.
    history=load_existing(db)
    c=init_queue(queue)
    result=[]
    for lead in unique:
        stage,why=match_history(lead,history);s=score(lead)
        # A low title score is still retained for review; not dropped silently.
        if stage=='new':stage='sql_checked'
        key=merge_queue(c,lead,stage,why,s)
        result.append({'key':key,'company':lead.company,'title':lead.title,'location':lead.location,
            'url':lead.url,'source':lead.source,'stage':stage,'reason':why,'score':s,'track':lead.track})
    ranks=sorted([r for r in result if r['stage']=='sql_checked'],key=lambda x:(-x['score'],x['company'],x['title']))
    possible=[r for r in result if r['stage']=='possible_duplicate']
    goal=int(config.get('raw_target',20));goal=max(1,min(100,goal))
    counts={'raw':raw_count,'unique':len(unique),'new':len(ranks),'known':sum(r['stage']=='known' for r in result),
            'possible_duplicate':len(possible)}
    report={'checked_at':datetime.now(timezone.utc).isoformat(),'canonical_read_only':True,
       'candidate_target':goal,'target_met':len(unique)>=goal,'counts':counts,'sources_used':used,
       'source_errors':errors,'shortlist':ranks[:int(config.get('shortlist_size',12))],
       'needs_duplicate_review':possible,'notes':[
          'Scores only prioritize. No job is officially verified or Good Fit approved by this script.',
          'Canonical SQLite and Google Sheets are NOT modified; candidate state is persistent in sidecar queue.',
          'If source errors or fewer leads than target, retain incomplete flag; no invented jobs.'
        ]}
    c.execute('insert into runs(started_at,raw_count,unique_count,checked_count,known_count,possible_count,new_count,target_met,source_errors,report_json) values (?,?,?,?,?,?,?,?,?,?)',
       (report['checked_at'],raw_count,len(unique),len(result),counts['known'],len(possible),len(ranks),int(report['target_met']),json.dumps(errors,ensure_ascii=False),json.dumps(report,ensure_ascii=False)))
    c.commit();c.close()
    return report


def main()->int:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,required=True,help='Own local profile SQLite database (read-only)')
    p.add_argument('--queue',type=Path,required=True,help='Local independent persistent queue SQLite')
    p.add_argument('--config',type=Path,required=True)
    p.add_argument('--input-json',type=Path,help='Optional independent research leads JSON array')
    p.add_argument('--no-network',action='store_true',help='Only imported leads; safe smoke mode')
    p.add_argument('--output',type=Path,required=True)
    opts=p.parse_args()
    config=json.loads(opts.config.read_text(encoding='utf-8'))
    imported=json.loads(opts.input_json.read_text(encoding='utf-8')) if opts.input_json else []
    if not isinstance(imported,list):raise SystemExit('input-json must be an array')
    if opts.db.resolve()==opts.queue.resolve():raise SystemExit('Queue must NEVER overwrite canonical DB')
    res=pipeline(opts.db,opts.queue,config,input_jobs=imported,no_network=opts.no_network)
    opts.output.parent.mkdir(parents=True,exist_ok=True)
    opts.output.write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'discovered':res['counts']['raw'],'unique':res['counts']['unique'],
          'new':res['counts']['new'],'known':res['counts']['known'], 'needs_review':res['counts']['possible_duplicate'],
          'target_met':res['target_met'],'source_errors':len(res['source_errors']),
          'shortlist':len(res['shortlist'])},ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
