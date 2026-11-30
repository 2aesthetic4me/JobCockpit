"""Launch the real GUI with a disposable profile and close it. Needs a display."""
from pathlib import Path
from tempfile import TemporaryDirectory
from jobcockpit.profiles.service import ProfileService
from jobcockpit.ui.app import JobCockpitApp
from jobcockpit.ui.login_window import LoginWindow

def main():
    with TemporaryDirectory() as tmp:
        service=ProfileService(Path(tmp)/'profiles')
        try:
            ws=service.create_profile('GUI-Test','Testprofil!2026','Testprofil!2026')
            login=LoginWindow(service)
            login.update_idletasks();login.update();login.destroy()
            app=JobCockpitApp(db_path=ws.db_path,pack_root=ws.pack_root,profile_name='GUI-Test',settings_path=ws.settings_path,profile_service=service)
            if not app.winfo_exists(): raise RuntimeError('GUI konnte nicht gestartet werden')
            app.update_idletasks();app.update()
            app.after(300,app._on_close);app.mainloop()
        finally: service.close()
    print('GUI smoke test: OK')
    return 0
if __name__=='__main__':raise SystemExit(main())
