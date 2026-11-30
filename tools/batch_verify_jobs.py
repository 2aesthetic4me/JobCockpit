"""JobCockpit-Queue: vor Agentenübergabe prüfen, ob Job völlig neu und live bewerbbar ist.

Liest die ZENTRALE SQLite-KOPIE nur READ-ONLY. Kein Versand. Bestehende JOB-IDs,
Arbeitgeber+Stellenkombinationen oder bereits übergebene Mappen sperren neue
Bewerbungsaufträge. Nach Netzausfall gilt immer UNVERIFIED, niemals online.
"""
from __future__ import annotations
import argparse,json,sqlite3,sys,unicodedata,re
from pathlib import Path
from urllib.parse import urlparse
try:
    from tools.verify_live_job_playwright import identity,run_live
except ModuleNotFoundError:
    from verify_live_job_playwright import identity,run_live


def normalize(v):
    v=unicodedata.normalize('NFKD',str(v or '').casefold())
    return ' '.join(re.sub(r'[^a-z0-9]+',' ',''.join(c for c in v if not unicodedata.combining(c))).split())


def previously_seen(c, company, title, url):
    """Dubletten inkl. Handoff-Reservierung; lieber blockieren als erneut bewerben."""
    company=normalize(company); title=normalize(title)
    target_identity=None
    try:target_identity=identity(url)
    except ValueError:pass
    for row in c.execute('select company_name,title,url,disposition from seen_jobs'):
        if normalize(row['company_name'])==company and normalize(row['title'])==title:
            return 'EXISTING_HISTORY_'+(row['disposition'] or 'unknown')
        if target_identity:
            try:
                if identity(row['url'])==target_identity:return 'EXISTING_JOB_ID'
            except (ValueError,TypeError):pass
    for row in c.execute('select c.name company,a.title,a.url from applications a join companies c on a.company_id=c.id'):
        if normalize(row['company'])==company and normalize(row['title'])==title:return 'EXISTING_APPLICATION'
        if target_identity:
            try:
                if identity(row['url'])==target_identity:return 'EXISTING_APPLICATION_JOB_ID'
            except (ValueError,TypeError):pass
    return None


def batch_verify(database:Path,jobs_path:Path,output:Path)->list[dict]:
    uri=database.resolve().as_uri()+'?mode=ro'
    c=sqlite3.connect(uri,uri=True);c.row_factory=sqlite3.Row
    jobs=json.loads(jobs_path.read_text(encoding='utf-8'))
    if not isinstance(jobs,list):raise ValueError('Job list must be a JSON array')
    results=[]
    for job in jobs:
        url=str(job.get('job_url') or job.get('url') or '')
        company=str(job.get('company') or ''); title=str(job.get('title') or '')
        if not url or not company or not title:
            results.append({'company':company,'title':title,'status':'INVALID_JOB_DATA','may_dispatch_automatically':False});continue
        known=previously_seen(c,company,title,url)
        if known:
            results.append({'company':company,'title':title,'url':url,'status':'BLOCKED_'+known,'may_dispatch_automatically':False});continue
        evidence_path=output.parent/('evidence_'+str(len(results)+1).zfill(3)+'.json')
        try:
            evidence=run_live(url,evidence_path)
            status=evidence['status']
        except (ValueError,OSError) as exc:
            status='BLOCKED_INVALID_PORTAL';evidence_path=None
        results.append({'company':company,'title':title,'url':url,'status':status,
                        'evidence_file':evidence_path.name if evidence_path else None,
                        'may_dispatch_automatically':False})
    c.close()
    output.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    return results


def main():
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,required=True);p.add_argument('--jobs',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    o=p.parse_args();r=batch_verify(o.db,o.jobs,o.output)
    print(json.dumps({'checked':len(r),'blocked':sum(x['status'].startswith('BLOCKED') for x in r),'ready_without_agent_review':0},ensure_ascii=False))
    return 0
if __name__=='__main__':raise SystemExit(main())
