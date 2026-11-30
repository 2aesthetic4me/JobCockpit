"""Compatibility helper: select a local database without starting any watchers."""
from pathlib import Path

def select_db(explicit: Path | None, profiles: Path) -> Path:
    if explicit is not None:
        target = explicit.resolve()
        if not target.is_file():
            raise ValueError(f"Datenbank fehlt: {target}")
        return target
    candidates = sorted(profiles.glob('*/jobcockpit.db'))
    if len(candidates) != 1:
        raise ValueError(f"{len(candidates)} Profile gefunden; bitte Datenbank explizit waehlen")
    return candidates[0].resolve()
