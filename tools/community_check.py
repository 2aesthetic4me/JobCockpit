"""Local smoke test, no network and no personal data."""
import sqlite3
import tempfile
from pathlib import Path
from jobcockpit.profiles.service import ProfileService
from jobcockpit.storage.schema import inspect_schema
from jobcockpit.ui.presenter import CockpitPresenter, ManualEntry
from jobcockpit.ingestion.source_catalog import load_source_catalog
def main():
    with tempfile.TemporaryDirectory() as d:
        service=ProfileService(Path(d))
        try:
            w=service.create_profile("Testprofil", "Testprofil!2026", "Testprofil!2026")
            assert service.login("Testprofil", "Testprofil!2026").ok
        finally:
            service.close()
        with sqlite3.connect(w.db_path) as c:
            inspect_schema(c)
            assert c.execute("pragma integrity_check").fetchone()[0]=="ok"
            assert not c.execute("pragma foreign_key_check").fetchall()
            for table in ("applications","companies","mail_feedback","events","seen_jobs"):
                assert c.execute(f"select count(*) from {table}").fetchone()[0]==0,table
        p=CockpitPresenter(w.db_path,pack_root=w.pack_root,settings_path=w.settings_path)
        try:
            print("Leeres Profil und Presenter: OK",p.overview_counts())
            app_id=p.add_manual_application(ManualEntry("Testfirma", "Teststelle", url="https://example.invalid/job/1"))
            p.set_status(app_id,"INTERVIEW")
            with sqlite3.connect(w.db_path) as c:
                assert c.execute("select s.code from applications a join statuses s on a.status_id=s.id where a.id=?",(app_id,)).fetchone()==("INTERVIEW",)
                assert c.execute("select count(*) from status_history where application_id=?",(app_id,)).fetchone()[0]==2
            print("Profilanlage, Login, Bewerbung, Statusverlauf: OK")
        finally: p.close()
    print("Quellenkatalog:",len(load_source_catalog(Path(__file__).resolve().parents[1]/"quellen"/"katalog.json").entries))
    return 0
if __name__=="__main__":raise SystemExit(main())
