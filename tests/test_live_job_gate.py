import unittest,sys,os,importlib.util,io
from pathlib import Path
from datetime import datetime,timezone
import fitz

TOOLS=Path(__file__).parents[1]/'tools'
def load(name):
    spec=importlib.util.spec_from_file_location(name,TOOLS/(name+'.py'))
    mod=importlib.util.module_from_spec(spec);sys.modules[name]=mod;spec.loader.exec_module(mod);return mod
v=load('verify_live_job_playwright');g=load('fit_evidence_gate')

class GateTests(unittest.TestCase):
    def test_valid_join(self):self.assertEqual(v.identity('https://join.com/companies/example-company/16879902-konstrukteur-fuer-maschinenbau-m-w-d'),('JOIN','example-company','16879902'))
    def test_valid_personio(self):self.assertEqual(v.identity('https://kml.jobs.personio.de/job/2566747'),('Personio','kml.jobs.personio.de','2566747'))
    def test_reject_bad_hosts(self):
        for bad in ['http://join.com/companies/x/1234','https://evil.com/companies/x/1234','https://join.com/companies/x/abc','https://join.com:8443/companies/x/1234']:
            with self.assertRaises(ValueError):v.identity(bad)
    def test_pdf_extract_mandatory_requirement(self):
        d=fitz.open();p=d.new_page();p.insert_text((25,60),'Stellenanzeige: Mindestens fuenf Jahre Erfahrung in der Konstruktion von Werkzeugmaschinen.',fontsize=11)
        r=v.extract_pdf('https://example.org/stellenanzeige.pdf',d.tobytes())
        self.assertEqual(r['pages'],1)
        self.assertTrue(any('Mindestens' in x['text'] for x in r['requirements_hits']))
    def test_fit_gate_blocks_unverified(self):
        e={'url':'https://join.com/companies/a/1234-test','status':'UNVERIFIED_NETWORK','visible_apply_actions':[]}
        review={'decision':'approved'}
        self.assertFalse(g.approval_status(e,review)[0])
    def test_fit_gate_blocks_unknown_employer(self):
        e={'url':'https://join.com/companies/a/1234-test','status':'VISIBLE_APPLY_ACTION_NEEDS_FIT_REVIEW',
           'visible_apply_actions':[{'label':'Bewerben'}],'pdf_errors':[],'visible_text':'mindestens 5 Jahre',
           'verified_at_utc':datetime.now(timezone.utc).isoformat(),'evidence_sha256':'a','pdf_sources':[]}
        r={'url':e['url'],'evidence_sha256':'a','decision':'approved','end_employer_status':'unknown',
           'mandatory_requirements':[{'source_quote':'mindestens 5 Jahre','result':'met','profile_evidence':'CV'}]}
        self.assertFalse(g.approval_status(e,r)[0]);r['end_employer_status']='verified';self.assertTrue(g.approval_status(e,r)[0])
        r['mandatory_requirements'][0]['result']='unclear';self.assertFalse(g.approval_status(e,r)[0])
if __name__=='__main__':unittest.main()
