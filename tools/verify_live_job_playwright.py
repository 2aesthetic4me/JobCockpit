"""Lokaler, kontingentfreier JobCockpit-Playwright-Livecheck (JOIN/Personio).

Prüft VOR Mappe und Versand die konkrete aktive Job-ID, sichtbare Bewerbung,
Sperrmeldungen sowie verlinkte PDF-Anforderungen. Ergebnis: JSON-Evidenz
mit SHA256. Keine Bewerbung wird versendet, keine Formulare werden abgeschickt.

Beispiele:
  python verify_live_job_playwright.py --url 'https://...jobs.personio.de/job/12345' --output evidence.json
  python verify_live_job_playwright.py --fixture-smoke --output smoke.json

Bewusst konservativ: Eine öffentlich erreichbare Vermittleranzeige beweist NICHT,
dass das Mandat beim unbekannten Endkunden offen ist. Der Fit muss danach durch
Agenten anhand vollständiger Texte und Originalprofile geprüft werden.
"""
from __future__ import annotations
import argparse, dataclasses, hashlib, json, re, sys, shutil, ipaddress
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from typing import Any

CLOSED = re.compile(r'(?:diese\s+stelle\s+(?:ist\s+)?(?:nicht\s+mehr\s+verfügbar|besetzt|geschlossen)|'
                    r'job\s+(?:is\s+)?(?:no\s+longer\s+available|expired|closed)|'
                    r'position\s+(?:has\s+been\s+filled|is\s+closed))',re.I)
APPLY = re.compile(r'^(?:jetzt bewerben|bewerben|bewerbung starten|auf diese stelle bewerben|'
                   r'apply(?: now| for (?:this|the) (?:job|position))?|send application)$',re.I)
MANDATORY = re.compile(r'(?i)(?:mindestens|minimum|at least|nachweisbare|einschlägige|mehrjährige|'
                       r'years? of experience|jahre\s+(?:berufs|konstruktions)erfahrung|'
                       r'(?:elektrischen?|hydraulischen?)\s+antriebssystem\w*)')


def identity(url: str) -> tuple[str,str,str]:
    u=urlparse(url)
    if u.scheme!='https' or u.username or u.password or u.port or not u.hostname:
        raise ValueError('Production URLs must be HTTPS with no credentials or nondefault port')
    host=u.hostname.lower()
    if host in ('join.com','www.join.com'):
        m=re.fullmatch(r'/companies/([a-z0-9-]+)/([0-9]+)(?:-[^/]*)?/?',u.path,re.I)
        if not m:raise ValueError('JOIN company and numeric job ID required')
        return ('JOIN',m.group(1).lower(),m.group(2))
    if host.endswith('.personio.de') or host.endswith('.personio.com'):
        m=re.search(r'/(?:job)/([0-9]+)(?:/|$)',u.path,re.I)
        if not m:raise ValueError('Personio numeric job ID required')
        return ('Personio',host,m.group(1))
    raise ValueError('Only official JOIN or Personio job URLs are allowed')


def extract_pdf(href: str, body: bytes) -> dict[str,Any]:
    import fitz
    if len(body)>12*1024*1024: raise ValueError('PDF exceeds 12 MiB limit')
    if not body.startswith(b'%PDF'):raise ValueError('Not a PDF')
    d=fitz.open(stream=body,filetype='pdf')
    if not d.page_count or d.page_count>60:raise ValueError('Invalid PDF page count')
    pages=[p.get_text('text') for p in d]
    if not any(len(p.strip())>=60 for p in pages):raise ValueError('Scanned/no extractable text: manual review required')
    highlights=[]
    for i,page in enumerate(pages):
        for line in page.splitlines():
            if MANDATORY.search(line):highlights.append({'page':i+1,'text':line.strip()[:240]})
    return {'source_url':href,'pages':len(pages),'sha256':hashlib.sha256(body).hexdigest(),
            'text': '\n\f\n'.join(pages)[:90000],'requirements_hits':highlights[:100]}


def analyze_visible_page(page:Any, url: str, pdf_fetcher=None)->dict:
    """Accepts real Playwright page; fixture test uses Playwright page.set_content."""
    content=page.locator('body').inner_text(timeout=10000)
    headline=' '.join(page.locator('h1').all_text_contents())[:250]
    visible_buttons=[]
    for locator in [page.get_by_role('button'),page.get_by_role('link')]:
        for el in locator.all():
            try:
                if not el.is_visible():continue
                label=(el.inner_text(timeout=500) or '').strip().replace('\n',' ')
                if APPLY.fullmatch(label): visible_buttons.append({'label':label,'tag':el.evaluate('(n) => n.tagName')})
            except Exception:continue
    closed=bool(CLOSED.search(content[:35000]))
    bot=bool(re.search(r'(?i)(verify you are human|captcha|access denied|unusual traffic)',content[:4000]))
    pdfs=[]; errors=[]
    links=page.locator('a[href]')
    for i in range(min(links.count(),200)):
        a=links.nth(i)
        try:
            href=urljoin(url,a.get_attribute('href') or '')
            if urlparse(href).scheme not in ('http','https') or not re.search(r'\.pdf(?:[?#]|$)',urlparse(href).path+'?'+urlparse(href).query,re.I):continue
            h=urlparse(href)
            if h.scheme!='https' or h.username or h.password or h.port or not h.hostname:raise ValueError('Untrusted PDF URL')
            if h.hostname.lower().endswith(('.local','.internal','.localhost')):raise ValueError('Private PDF host denied')
            try: ipaddress.ip_address(h.hostname);raise ValueError('Direct-IP PDF URLs denied')
            except ValueError as e:
                if str(e)=='Direct-IP PDF URLs denied':raise
            if href in [d.get('source_url') for d in pdfs]:continue
            if pdf_fetcher is None:
                errors.append({'url':href,'error':'PDF not fetched; status not verifiable'});continue
            response=pdf_fetcher(href,max_redirects=0)
            if response.status>=300:raise ValueError('HTTP '+str(response.status))
            pdfs.append(extract_pdf(href,response.body()))
        except Exception as exc:errors.append({'slot':i,'error':str(exc)[:240]})
    mandatory_hits=[line.strip()[:210] for line in content.splitlines() if MANDATORY.search(line)][:60]
    evidence={'url':url,'headline':headline,'visible_apply_actions':visible_buttons[:8],
              'closed_signal':closed,'bot_blocked':bot,'html_mandatory_hits':mandatory_hits,
              'pdf_sources':pdfs,'pdf_errors':errors,'visible_text':content[:90000],
              'verified_at_utc':datetime.now(timezone.utc).isoformat()}
    evidence['evidence_sha256']=hashlib.sha256(json.dumps(
          {'text':evidence['visible_text'],'pdfs':[(p['source_url'],p['sha256']) for p in pdfs]},
          ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if closed: status='CLOSED'
    elif bot:status='BLOCKED_CAPTCHA'
    elif errors:status='UNVERIFIED_PDF'
    elif not visible_buttons:status='UNVERIFIED_NO_APPLY_BUTTON'
    else:status='VISIBLE_APPLY_ACTION_NEEDS_FIT_REVIEW'
    evidence['status']=status
    evidence['may_dispatch_automatically']=False
    return evidence


def run_live(url:str,output:Path,headless:bool=True)->dict:
    provider,company_or_host,job_id=identity(url)
    from playwright.sync_api import sync_playwright
    result={'requested_url':url,'provider':provider,'job_id':job_id,
            'status':'UNVERIFIED_NETWORK','may_dispatch_automatically':False}
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=headless, executable_path=shutil.which("chromium") or shutil.which("google-chrome") or None)
        try:
            context=browser.new_context(ignore_https_errors=False,accept_downloads=False)
            page=context.new_page()
            try:
                response=page.goto(url,wait_until='domcontentloaded',timeout=20000)
                page.wait_for_timeout(1300)
                if identity(page.url)!=identity(url):raise ValueError('Employer or job ID changed during redirect')
                if response is None or response.status>=400:raise ValueError('HTTP '+str(response.status if response else 'empty'))
                evidence=analyze_visible_page(page,page.url,pdf_fetcher=context.request.get)
                evidence['http_status']=response.status
                result.update(evidence)
            except Exception as e:
                result['error']=f'{type(e).__name__}: {e}'[:600]
                result['status']='UNVERIFIED_NETWORK_OR_REDIRECT'
        finally:browser.close()
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


def fixture_smoke(output:Path)->dict:
    """Proves real Chromium DOM interaction without pretending external network access."""
    from playwright.sync_api import sync_playwright
    html='''<!doctype html><html lang="de"><body><main><h1>Konstrukteur Maschinenbau</h1>
    <p>Wir verlangen mindestens fünf Jahre Konstruktionserfahrung mit elektrischen Antriebssystemen.</p>
    <a href="/job/12345/apply">Jetzt bewerben</a><label>E-Mail <input type="email"/></label>
    <input type="file" aria-label="Lebenslauf"></main></body></html>'''
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True, executable_path=shutil.which("chromium") or shutil.which("google-chrome") or None)
        try:
            page=browser.new_page()
            page.set_content(html)
            evidence=analyze_visible_page(page,'https://example.personio.de/job/12345')
            page.get_by_role('textbox',name='E-Mail').fill('test@example.test')
            evidence['fixture_fill_ok']=page.locator('input[type=email]').input_value()=='test@example.test'
            evidence['fixture']=True
            evidence.pop('visible_text',None)
        finally:browser.close()
    output.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    return evidence


def main()->int:
    arg=argparse.ArgumentParser(description='Live JobCrawler: independent Chromium evidence gate; no submit')
    group=arg.add_mutually_exclusive_group(required=True)
    group.add_argument('--url',help='Official JOIN or Personio job HTTPS URL')
    group.add_argument('--fixture-smoke',action='store_true',help='Local simulated form (test only)')
    arg.add_argument('--output',type=Path,required=True)
    arg.add_argument('--visible',action='store_true',help='Open Chromium window on desktop')
    opts=arg.parse_args()
    try:
        result=fixture_smoke(opts.output) if opts.fixture_smoke else run_live(opts.url,opts.output,not opts.visible)
        print(json.dumps({k:result.get(k) for k in ('status','evidence_sha256','error','fixture_fill_ok')},ensure_ascii=False))
        return 0 if opts.fixture_smoke and result['fixture_fill_ok'] and result['html_mandatory_hits'] else (0 if result['status']=='VISIBLE_APPLY_ACTION_NEEDS_FIT_REVIEW' else 2)
    except Exception as e:
        print('BLOCKED '+str(e),file=sys.stderr);return 2

if __name__=='__main__':raise SystemExit(main())
