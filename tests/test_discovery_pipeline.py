"""Pure/offline regression tests; no external network or canonical DB changes."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from discover_batch_pipeline import (Lead,clean_url,official_identity,collect_ba,collect_greenhouse,
    collect_personio,collect_ashby,collect_smartrecruiters,collect_rss,load_existing,
    match_history,pipeline,parse_lead)

class StubReader:
    def __init__(self,values):self.values=values;self.calls=[]
    def get(self,url,headers=None):
        self.calls.append(url)
        for piece,value in self.values.items():
            if piece in url:return value if isinstance(value,bytes) else json.dumps(value).encode()
        raise ValueError('not stubbed: '+url)

class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Use the real copied canonical DB when given; otherwise portable local fixture.
        real=os.environ.get('JOBCOCKPIT_TEST_DB','')
        cls.temp_db=None
        if real and Path(real).is_file():
            cls.canonical=Path(real)
        else:
            cls.temp_db=tempfile.TemporaryDirectory()
            cls.canonical=Path(cls.temp_db.name)/'portable_fixture.db'
            c=sqlite3.connect(cls.canonical)
            c.executescript("""CREATE TABLE seen_jobs(company_name TEXT,title TEXT,location TEXT,url TEXT,disposition TEXT);
                CREATE TABLE companies(id INTEGER PRIMARY KEY,name TEXT);
                CREATE TABLE statuses(id INTEGER PRIMARY KEY,code TEXT);
                CREATE TABLE applications(company_id INTEGER,title TEXT,location TEXT,url TEXT,status_id INTEGER);
                CREATE TABLE job_sources(name TEXT,source_type TEXT,endpoint TEXT,base_url TEXT,search_url_template TEXT,enabled INTEGER,approval_status TEXT);
                INSERT INTO statuses VALUES(1,'APPLIED');
                INSERT INTO companies VALUES(1,'Example GmbH');
                INSERT INTO applications VALUES(1,'Mechanical Engineer','Ulm','https://example.jobs.personio.de/job/45',1);
                INSERT INTO seen_jobs VALUES('Example GmbH','Mechanical Engineer','Ulm','https://example.jobs.personio.de/job/45','Beworben');""")
            c.commit();c.close()

    @classmethod
    def tearDownClass(cls):
        if cls.temp_db:cls.temp_db.cleanup()

    def test_url_identities_and_tracking(self):
        a='https://example.jobs.personio.de/job/123?language=de&utm_source=google'
        b='https://example.jobs.personio.de/job/123?language=en'
        self.assertEqual(official_identity(a),official_identity(b))
        self.assertEqual(official_identity('https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-10000-S'),'ba:10001-10000-S')
        self.assertFalse(clean_url('http://example.com/a'))
        self.assertFalse(clean_url('https://user:pass@example.com/a'))
        self.assertFalse(clean_url('https://localhost/job/123'))

    def test_source_parsers_offline(self):
        ba=StubReader({'app/jobs':{'stellenangebote':[{'refnr':'10001-99-S','titel':'Konstrukteur','arbeitgeber':'Muster GmbH','arbeitsort':{'ort':'Ulm'}}]}})
        self.assertEqual(len(collect_ba(ba,['Konstrukteur'],['Ulm'],1)),1)
        self.assertEqual(len(ba.calls),1)
        xml=b'<workzag-jobs><position><id>123</id><name>Mechanical Engineer</name><office>Ulm</office><jobDescription><value>CAD</value></jobDescription></position></workzag-jobs>'
        self.assertEqual(len(collect_personio(StubReader({'/xml?':xml}),['example'])),1)
        gh={'jobs':[{'id':123,'title':'Mechanical Design Engineer','location':{'name':'Berlin'},'absolute_url':'https://job-boards.greenhouse.io/test/jobs/123'}]}
        self.assertEqual(len(collect_greenhouse(StubReader({'/jobs?':gh}),['test'])),1)
        ash={'jobs':[{'id':'a-1','title':'Junior Robotics Engineer','location':'Zurich','jobUrl':'https://jobs.ashbyhq.com/abc/a-1'}]}
        self.assertEqual(len(collect_ashby(StubReader({'posting-api':ash}),'abc')),1)
        smart={'content':[{'id':'744333','name':'Engineer','location':{'city':'Ulm','country':'DE'}}]}
        self.assertEqual(len(collect_smartrecruiters(StubReader({'/postings?':smart}),'BoschGroup',['Engineer'])),1)
        rss=b'<rss><channel><item><title>Konstrukteur</title><link>https://jobs.example.com/test</link><description>CAD</description></item></channel></rss>'
        self.assertEqual(len(collect_rss(StubReader({'/services/rss/job/':rss}),'https://jobs.example.com/services/rss/job/?locale=de','Firm GmbH')),1)

    def test_historical_different_city_not_blocked(self):
        history=[{'company':'Company GmbH','title':'Konstrukteur','location':'Ulm', 'url':None, 'category':'history', 'status':'Bereits gesehen',
                  '_name':'company gmbh','_title':'konstrukteur','_location':'ulm','_identity':''}]
        berlin=Lead('Company GmbH','Konstrukteur','Berlin','https://company.jobs.personio.de/job/222','test')
        same=Lead('Company GmbH','Konstrukteur','Ulm','https://company.jobs.personio.de/job/223','test')
        self.assertEqual(match_history(berlin,history)[0],'possible_duplicate')
        self.assertEqual(match_history(same,history)[0],'known')

    def test_real_sql_neduplicate_and_persist(self):
        with tempfile.TemporaryDirectory() as d:
            q=Path(d)/'queue.db'
            imported=[{'company':'Beispiel GmbH','title':'Junior Mechanical Engineer','location':'Augsburg','url':'https://demo.jobs.personio.de/job/123', 'source':'test'}]
            report=pipeline(self.canonical,q,{'raw_target':20},input_jobs=imported,no_network=True)
            self.assertEqual(report['counts']['raw'],1)
            self.assertFalse(report['target_met'])
            self.assertTrue(report['canonical_read_only'])
            c=sqlite3.connect(q)
            self.assertEqual(c.execute('select count(*) from candidates').fetchone()[0],1)
            c.execute("update candidates set manual_decision='approved_for_review',stage='needs_review'")
            c.commit();c.close()
            pipeline(self.canonical,q,{'raw_target':20},input_jobs=imported,no_network=True)
            c=sqlite3.connect(q)
            self.assertEqual(c.execute('select stage,manual_decision from candidates').fetchone(),('needs_review','approved_for_review'))
            self.assertEqual(c.execute('select count(*) from candidates').fetchone()[0],1)
            self.assertEqual(c.execute('select count(*) from runs').fetchone()[0],2)

    def test_batch_target_not_fabricated(self):
        with tempfile.TemporaryDirectory() as d:
            input_jobs=[{'company':f'Testcompany {i}', 'title':'Mechanical Engineer', 'location':'Ulm',
                         'url':f'https://test{i}.jobs.personio.de/job/{100+i}', 'source':'fixture'} for i in range(20)]
            input_jobs.append(dict(input_jobs[0]))
            report=pipeline(self.canonical,Path(d)/'queue.db',{'raw_target':20},input_jobs=input_jobs,no_network=True)
            self.assertEqual(report['counts']['raw'],21)
            self.assertEqual(report['counts']['unique'],20)
            self.assertTrue(report['target_met'])
            self.assertLessEqual(len(report['shortlist']),12)
            self.assertEqual(report['counts']['new'],20)

if __name__=='__main__':unittest.main(verbosity=2)
