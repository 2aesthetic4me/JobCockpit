"""JobCockpit-Oberflaeche (I05): Presenter-Logik und CustomTkinter-Widgets.

Das Paket ist bewusst zweigeteilt:

- `jobcockpit.ui.presenter` enthaelt die displayfreie Fachlogik und wird
  hier oeffentlich exportiert;
- `jobcockpit.ui.app` enthaelt die CustomTkinter-Widgets und wird
  bewusst NICHT beim Paketimport geladen, damit Presenter-Tests ohne
  installiertes CustomTkinter laufen koennen.
"""
from jobcockpit.ui.exceptions import (
    UiError,
    UiSetupError,
    UiValidationError,
)
from jobcockpit.ui.presenter import (
    ApplicationView,
    CockpitPresenter,
    ImportOutcome,
    ManualEntry,
    PackOutcome,
)

__all__ = [
    "ApplicationView",
    "CockpitPresenter",
    "ImportOutcome",
    "ManualEntry",
    "PackOutcome",
    "UiError",
    "UiSetupError",
    "UiValidationError",
]
