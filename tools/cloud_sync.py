"""Manual, fail-closed SQLite synchronization for one writer at a time.

Works on freshly downloaded Drive snapshots, never on a mounted live database.
No network calls, credentials, or automatic remote overwrite. Close all writers
and coordinate a manual exclusive write window before checkout/publish.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from jobcockpit.storage.schema import inspect_schema, ensure_schema, SCHEMA_VERSION


def digest(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def clean(path: Path) -> None:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f'Keine reguläre Datenbank: {path}')
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
        raise ValueError(f'SQLite-Sidecar vorhanden: {path}. Anwendung schließen, nicht löschen!')


def validate(path: Path) -> str:
    clean(path)
    before = digest(path)
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True) as conn:
        conn.execute('PRAGMA query_only=ON')
        inspect_schema(conn)
        version=conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
        if version != (str(SCHEMA_VERSION),):
            raise ValueError(f'Schema-Version nicht kompatibel: {version}')
        if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite integrity_check fehlgeschlagen')
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('SQLite foreign_key_check fehlgeschlagen')
    clean(path)
    if digest(path)!=before:
        raise ValueError('Datei während Prüfung geändert')
    return before


def distinct(*paths: Path) -> None:
    if len({p.resolve() for p in paths})!=len(paths):
        raise ValueError('Pfade müssen verschieden sein')
    for i,p in enumerate(paths):
        for q in paths[i+1:]:
            if p.exists() and q.exists() and p.samefile(q):
                raise ValueError('Pfade referenzieren dieselbe Datei')


def state_read(state: Path, local: Path, remote_id: str) -> str:
    s=json.loads(state.read_text(encoding='utf-8'))
    if s.get('local')!=str(local.resolve()) or s.get('remote_id')!=remote_id or s.get('schema')!=SCHEMA_VERSION:
        raise ValueError('Sync-Zuordnung passt nicht zu Profil oder Cloud-Datei')
    h=s['sha256']
    if not isinstance(h,str) or len(h)!=64 or any(c not in '0123456789abcdef' for c in h):
        raise ValueError('Ungültiger Basis-Hash')
    return h


def state_write(state: Path, local: Path, remote_id: str, h: str) -> None:
    state.parent.mkdir(parents=True,exist_ok=True)
    data={'local':str(local.resolve()),'remote_id':remote_id,'schema':SCHEMA_VERSION,'sha256':h,
          'accepted_at':datetime.now(timezone.utc).isoformat()}
    fd,name=tempfile.mkstemp(dir=state.parent,prefix='.sync-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(data,f,indent=2); f.flush(); os.fsync(f.fileno())
        os.replace(name,state)
    finally:
        Path(name).unlink(missing_ok=True)


def copy_verified(src: Path, dst: Path, expected: str) -> None:
    distinct(src,dst)
    dst.parent.mkdir(parents=True,exist_ok=True)
    if validate(src)!=expected: raise ValueError('Quelle verändert')
    created=False
    try:
        with src.open('rb') as a, dst.open('xb') as b:
            created=True; shutil.copyfileobj(a,b); b.flush(); os.fsync(b.fileno())
        if validate(dst)!=expected or validate(src)!=expected:
            raise ValueError('Kopie stimmt nicht überein')
    except BaseException:
        if created: dst.unlink(missing_ok=True)
        raise


def init(path: Path) -> str:
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb'): pass
    try:
        with sqlite3.connect(path) as c: ensure_schema(c)
        return validate(path)
    except BaseException:
        path.unlink(missing_ok=True); raise


def bind(local: Path, remote: Path, state: Path, remote_id: str) -> str:
    distinct(local,remote,state)
    if state.exists(): raise ValueError('Sync bereits eingerichtet')
    h=validate(remote)
    if validate(local)!=h: raise ValueError('Erstbindung nur bei identischen Dateien möglich')
    state_write(state,local,remote_id,h); return h


def pull(local: Path, remote: Path, state: Path, remote_id: str) -> str:
    distinct(local,remote,state)
    h=validate(remote)
    if not local.exists():
        if state.exists(): raise ValueError('Lokale DB fehlt trotz Sync-Zustand; Wiederherstellung manuell prüfen')
        copy_verified(remote,local,h)
    else:
        base=state_read(state,local,remote_id)
        if validate(local)!=base: raise ValueError('Lokale Änderungen vorhanden; kein Überschreiben')
        if base!=h:
            backup=local.with_name(local.name+'.backup-'+base[:16]+'.db')
            if not backup.exists(): copy_verified(local,backup,base)
            elif validate(backup)!=base: raise ValueError('Sicherung inkonsistent')
            with tempfile.TemporaryDirectory(dir=local.parent) as tmp:
                stage=Path(tmp)/'snapshot.db'; copy_verified(remote,stage,h)
                if validate(local)!=base or validate(remote)!=h: raise ValueError('Konflikt vor Austausch')
                os.replace(stage,local)
    state_write(state,local,remote_id,h); return h


def prepare(local: Path, remote: Path, state: Path, remote_id: str, output: Path) -> str:
    distinct(local,remote,state,output)
    base=state_read(state,local,remote_id)
    if validate(remote)!=base: raise ValueError('Cloud wurde geändert: kein Upload; Änderungen manuell abgleichen')
    h=validate(local)
    copy_verified(local,output,h)
    if validate(remote)!=base:
        output.unlink(); raise ValueError('Cloud-Snapshot wurde während der Prüfung verändert')
    return h


def accept(local: Path, remote: Path, state: Path, remote_id: str, candidate: Path) -> str:
    distinct(local,remote,state,candidate)
    state_read(state,local,remote_id)
    h=validate(candidate)
    if validate(remote)!=h or validate(local)!=h: raise ValueError('Readback/Arbeitskopie weichen vom Upload ab')
    state_write(state,local,remote_id,h); return h


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='command',required=True)
    i=sub.add_parser('init'); i.add_argument('--db',type=Path,required=True)
    v=sub.add_parser('validate'); v.add_argument('--db',type=Path,required=True)
    for cmd in ('bind','pull','prepare','accept'):
        s=sub.add_parser(cmd)
        for name in ('local','remote','state'): s.add_argument('--'+name,type=Path,required=True)
        s.add_argument('--remote-id',required=True)
        if cmd=='prepare': s.add_argument('--output',type=Path,required=True)
        if cmd=='accept': s.add_argument('--candidate',type=Path,required=True)
    a=p.parse_args(); d=vars(a).copy(); cmd=d.pop('command')
    try:
        h=globals()[cmd](d['db']) if cmd in ('init','validate') else globals()[cmd](**d)
    except (OSError,ValueError,KeyError,sqlite3.Error) as e:
        p.exit(2,f'ABBRUCH: {e}\n')
    print(json.dumps({'operation':cmd,'sha256':h,'result':'ok'},ensure_ascii=False))
    return 0
if __name__=='__main__': raise SystemExit(main())
