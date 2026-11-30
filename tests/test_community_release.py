import sqlite3
import pytest
from pathlib import Path
from pypdf import PdfWriter, PdfReader
from tools.merge_pdfs import merge
from tools.discover_batch_pipeline import pipeline
from jobcockpit.storage.schema import ensure_schema
from tools.community_check import main

def test_fresh_profile_workflow():
    assert main()==0

def test_pdf_merge(tmp_path):
    a=tmp_path/'a.pdf'; b=tmp_path/'b.pdf'; out=tmp_path/'combined.pdf'
    for path, pages in ((a,1),(b,2)):
        w=PdfWriter()
        for _ in range(pages): w.add_blank_page(595,842)
        w.write(str(path))
    before=a.read_bytes(),b.read_bytes()
    assert merge([a,b],out)==3 and len(PdfReader(str(out)).pages)==3
    assert before==(a.read_bytes(),b.read_bytes())
    with pytest.raises(ValueError): merge([a,b],out)

def test_queue_cannot_be_profile_db(tmp_path):
    db=tmp_path/'test.db'
    with sqlite3.connect(db) as c: ensure_schema(c)
    original=db.read_bytes()
    with pytest.raises(ValueError): pipeline(db,db,{},no_network=True)
    assert original==db.read_bytes()
