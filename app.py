"""JobCockpit Community Edition launcher."""
from pathlib import Path
import os
def main(argv=None):
    from jobcockpit.ui.app import main as gui
    os.chdir(Path(__file__).resolve().parent)
    return gui()
if __name__ == "__main__":
    raise SystemExit(main())
