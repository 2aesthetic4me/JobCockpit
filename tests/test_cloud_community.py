import json
import shutil
import sqlite3
from pathlib import Path
import pytest
from pypdf import PdfReader, PdfWriter
from tools import cloud_sync as sync
from tools.neutral_documents import build
from jobcockpit.storage.schema import SCHEMA_VERSION


def changed(db, value):
    with sqlite3.connect(db) as c:
        c.execute('INSERT INTO schema_meta(key,value) VALUES (?,?)',('test_sync',value))


def setup(tmp):
    local=tmp/'local.db'; remote=tmp/'remote.db'; state=tmp/'sync.json'
    sync.init(local); shutil.copyfile(local,remote); sync.bind(local,remote,state,'test-file')
    return local,remote,state


def test_first_checkout_and_update(tmp_path):
    remote=tmp_path/'remote.db'; local=tmp_path/'local.db'; state=tmp_path/'state.json'
    h=sync.init(remote)
    assert sync.pull(local,remote,state,'id')==h
    changed(remote,'from-cloud')
    h2=sync.pull(local,remote,state,'id')
    assert h2!=h and sync.digest(local)==sync.digest(remote)
    assert sync.digest(next(tmp_path.glob('local.db.backup-*.db')))==h


def test_local_publish_and_readback(tmp_path):
    local,remote,state=setup(tmp_path); changed(local,'from-local'); out=tmp_path/'candidate.db'
    h=sync.prepare(local,remote,state,'test-file',out)
    assert h==sync.digest(out) and h!=sync.digest(remote)
    before=state.read_bytes()
    with pytest.raises(ValueError): sync.accept(local,remote,state,'test-file',out)
    assert state.read_bytes()==before
    shutil.copyfile(out,remote)
    assert sync.accept(local,remote,state,'test-file',out)==h
    assert json.loads(state.read_text())['sha256']==h


def test_two_writers_blocked(tmp_path):
    local,remote,state=setup(tmp_path); changed(local,'local'); changed(remote,'remote')
    h1,h2=sync.digest(local),sync.digest(remote); out=tmp_path/'candidate.db'
    with pytest.raises(ValueError): sync.prepare(local,remote,state,'test-file',out)
    with pytest.raises(ValueError): sync.pull(local,remote,state,'test-file')
    assert not out.exists() and (h1,h2)==(sync.digest(local),sync.digest(remote))


def test_wrong_profile_and_remote_id_blocked(tmp_path):
    local,remote,state=setup(tmp_path)
    with pytest.raises(ValueError): sync.prepare(local,remote,state,'wrong-id',tmp_path/'out.db')
    with pytest.raises(ValueError): sync.prepare(local,remote,state,'test-file',remote)
    with pytest.raises(ValueError): sync.bind(local,remote,state,'test-file')


def test_bad_db_and_sidecar(tmp_path):
    local,remote,state=setup(tmp_path)
    Path(str(local)+'-wal').write_bytes(b'x')
    with pytest.raises(ValueError): sync.validate(local)
    Path(str(local)+'-wal').unlink()
    with sqlite3.connect(local) as c: c.execute("UPDATE schema_meta SET value='0' WHERE key='schema_version'")
    with pytest.raises(ValueError): sync.validate(local)


def test_neutral_documents(tmp_path):
    root=Path(__file__).resolve().parents[1]
    profile=json.loads((root/'examples/profile.example.json').read_text());letter=json.loads((root/'examples/letter.example.json').read_text())
    cert=tmp_path/'proof.pdf';w=PdfWriter();w.add_blank_page(595,842);w.write(str(cert)); old=cert.read_bytes()
    out=tmp_path/'pack'; assert build(profile,letter,[cert],out)==3
    assert len(PdfReader(str(out/'01_Anschreiben.pdf')).pages)==1
    assert 'Alex Muster' in PdfReader(str(out/'02_Lebenslauf.pdf')).pages[0].extract_text()
    assert len(PdfReader(str(out/'00_Bewerbungsmappe.pdf')).pages)==3
    assert cert.read_bytes()==old
    with pytest.raises(ValueError): build(profile,letter,[cert],out)


def test_overflow_fails_without_pack(tmp_path):
    root=Path(__file__).resolve().parents[1]
    profile=json.loads((root/'examples/profile.example.json').read_text());letter=json.loads((root/'examples/letter.example.json').read_text())
    letter['paragraphs']=['Wort '*490]*6
    out=tmp_path/'pack'
    with pytest.raises(ValueError): build(profile,letter,[],out)
    assert not out.exists()
