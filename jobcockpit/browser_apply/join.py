"""JOIN form preparation using verified JobCockpit PDF bundle. No final submit.

V4 adds a second *draft* provider; actual autonomous submission awaits verified
end-to-end test of live employer forms. In the meantime Gmail dispatch is proven.
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .personio import BrowserDraftError, DocumentBundle, DraftReport, load_bundle, fill_application_form
from .portal_router import identify_portal_job, assert_same_job


def join_identity(url: str) -> tuple[str, str]:
    entry=identify_portal_job(url)
    if entry.provider != 'join':
        raise BrowserDraftError('Diese Bewerbungsansicht ist keine JOIN-Stelle.')
    return 'join',entry.job_id


def prepare_join_form(bundle: DocumentBundle) -> DraftReport:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserDraftError('Playwright nicht installiert.') from exc
    if identify_portal_job(bundle.url).provider != 'join':
        raise BrowserDraftError('JOIN-Formular nur mit offizieller JOIN-Stelle.')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            page = browser.new_page(accept_downloads=False)
            page.goto(bundle.url, wait_until='domcontentloaded', timeout=30000)
            assert_same_job(bundle.url, page.url)
            # Only click an explicit *navigation* link to reveal a form.
            # Never click a button that might submit an application.
            for name in ('Jetzt bewerben', 'Apply now', 'Apply for this job'):
                links=page.get_by_role('link',name=re.compile('^'+re.escape(name)+'$',re.I))
                for i in range(min(links.count(),4)):
                    link=links.nth(i)
                    dest=urljoin(page.url,link.get_attribute('href') or '')
                    if urlsplit(dest).hostname in ('join.com','www.join.com'):
                        try:
                            assert_same_job(bundle.url,dest)
                        except BrowserDraftError:
                            continue
                        link.click(timeout=8000)
                        break
                if page.locator('input[type="file"]').count():
                    break
            assert_same_job(bundle.url,page.url)
            report=fill_application_form(page,bundle)
            print('JOIN-Formular vorbereitet; Felder: '+', '.join(report.filled))
            print('Anlagen: '+', '.join(report.uploaded))
            for err in report.unresolved: print('BLOCKER: '+err)
            print('Kein automatischer Submit; Portal-/Pflichtfelder pruefen und manuell absenden.')
            while not page.is_closed():
                try: page.wait_for_timeout(1200)
                except Exception: break
            return report
        finally:
            browser.close()


def main(argv=None) -> int:
    a=argparse.ArgumentParser(description='JOIN-Bewerbungsformular lokal vorbereiten (kein Versand)')
    a.add_argument('--pack',required=True,type=Path)
    a.add_argument('--expected-url')
    a.add_argument('--profile-fields',type=Path)
    a.add_argument('--check-only',action='store_true')
    v=a.parse_args(argv)
    try:
        bundle=load_bundle(v.pack,expected_url=v.expected_url,profile_fields=v.profile_fields,
                           identity_parser=join_identity)
        if v.check_only:
            print('PASS: JOIN-ID, Originaldokumente und Pflichtseiten geprueft.')
            return 0
        prepare_join_form(bundle)
        return 0
    except (OSError, BrowserDraftError) as exc:
        print('BLOCKIERT: '+str(exc),file=sys.stderr)
        return 2

if __name__=='__main__':
    raise SystemExit(main())
