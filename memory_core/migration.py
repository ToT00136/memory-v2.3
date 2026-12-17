"""Offline, scope-preserving SQLite migration. No channel discovery or service startup.

The caller supplies an explicit account/chat and subject map. Dry-run is the
default. Source connections are read-only; publication requires a new directory.
Rollback retires (never deletes) an unchanged migrated copy. Host writers must
be frozen through Ownership before publication; standalone legacy writers must
be stopped by the operator. No journal contains source text.
"""
from __future__ import annotations

from contextlib import closing
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from services.atomic_files import atomic_json
from memory_core.runtime import ScopeRuntime
from memory_service.security import canonical, digest, scope_key, text


DEPENDENTS = {'memory_supersessions': ('newer_id', 'memories'),
    'memory_source_support': ('memory_id', 'memories'), 'memory_emotions': ('memory_id', 'memories'),
    'memory_emotion_events': ('memory_id', 'memories'), 'memory_time': ('memory_id', 'memories'),
    'memory_claims': ('memory_id', 'memories'), 'episode_facts': ('episode_id', 'episodes'),
    'memory_cluster_members': ('cluster_id', 'memory_clusters'),
    'memory_reflection_refs': ('reflection_id', 'memory_reflections')}
OMIT = {'reflection_backend_usage', 'reflection_backend_reservations'}


def checked_path(path, *, state_target=None):
    """Only the exact derived destination may opt into a state-named path.

    Sources/manifests never receive this capability. Link checks apply even to
    the destination; this is not a blanket allow_state flag.
    """
    path = Path(path).absolute()
    for parent in (path, *path.parents):
        if parent.is_symlink() or (hasattr(parent, 'is_junction') and parent.is_junction()):
            raise ValueError('linked migration paths are not supported')
    resolved = path.resolve()
    if 'state' in [p.casefold() for p in path.parts]:
        if state_target is None or resolved != Path(state_target).absolute().resolve():
            raise ValueError('use an explicit offline copy outside state directories; only the derived destination is exempt')
    return resolved


def scope_destination(state_dir, scope):
    """Same layout as MemoryApplication(state_dir=...): state/v2/digest(scope)."""
    scope_key(scope)
    destination = Path(state_dir).absolute() / 'v2' / digest(scope)
    return checked_path(destination, state_target=destination)


def _selection(db, account, chat):
    tables = {}
    for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"):
        if name.startswith(('sqlite_', 'memory_fts', 'v2_')) or name in OMIT:
            continue
        if not name.replace('_', '').isalnum():
            raise ValueError('unsupported legacy table')
        columns = [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')]
        if {'account', 'chat'} <= set(columns):
            rows = db.execute(f'SELECT * FROM "{name}" WHERE account=? AND chat=?', (account, chat)).fetchall()
        elif name in DEPENDENTS:
            field, parent = DEPENDENTS[name]
            rows = db.execute(f'SELECT * FROM "{name}" WHERE "{field}" IN '
                f'(SELECT id FROM "{parent}" WHERE account=? AND chat=?)', (account, chat)).fetchall()
        else:
            raise ValueError('unsupported legacy table: ' + name)
        tables[name] = (columns, [dict(zip(columns, row)) for row in rows])
    if not tables.get('scopes', ([], []))[1]:
        raise ValueError('legacy account/chat not found')
    return tables


def migrate(source, destination=None, *, state_dir=None, account, chat, scope, subject_map, apply=False):
    """Copy one relational scope including inactive history, tombstones and provenance.

    Existing internal IDs are retained, with explicit v2 external ID aliases.
    Missing raw evidence stays missing; no source excerpt is fabricated.
    """
    if state_dir is None:
        raise ValueError('state_dir is required; the scope destination is derived automatically')
    if destination is not None:
        raise ValueError('destination is derived from state_dir; omit destination')
    source = checked_path(source)
    destination = scope_destination(state_dir, scope)
    if destination.exists():
        raise ValueError('migration destination must not exist')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        tables = _selection(db, account, chat)
    return _migrate_selected(tables, destination, scope=scope, subject_map=subject_map, apply=apply)


def _migrate_selected(tables, destination, *, scope, subject_map, apply=False):
    """One copy engine for single-scope and snapshot-consistent batch imports."""
    subjects = {r['subject_id'] for _, rows in tables.values() for r in rows if r.get('subject_id')}
    if subjects - subject_map.keys() or len(set(subject_map.values())) != len(subject_map):
        raise ValueError('complete, one-to-one subject_map is required')
    for value in subject_map.values():
        text(value)
    source_generation = tables['scopes'][1][0]['generation']
    if type(source_generation) is not int or source_generation < 0:
        raise ValueError('invalid legacy generation')
    report = {'schemaVersion': 1, 'status': 'dry-run', 'scope': scope,
        'stateDir': str(destination.parent.parent), 'destination': str(destination),
        'layout': 'memory-service-v2',
        'counts': {t: len(rows) for t, (_, rows) in tables.items()},
        'omittedGlobalTables': sorted(OMIT), 'sourceUnchanged': True,
        'sourceGeneration': source_generation, 'generationAuthority': 'scopes(account,chat).generation'}
    if not apply:
        return report
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = destination.with_name(destination.name + '.pending-' + uuid.uuid4().hex)
    stage.mkdir()
    runtime = ScopeRuntime(stage, scope, {})
    try:
        # An offline import owns the connection. Never allow housekeeping to
        # interleave commits or expiry/generation changes while rows are copied.
        runtime.maintenance.close()
        with runtime.gate, runtime.store._lock, runtime.db:
            runtime.db.execute('PRAGMA defer_foreign_keys=ON')
            for table, (columns, rows) in tables.items():
                if table == 'scopes':
                    runtime.db.execute('UPDATE scopes SET generation=? WHERE account=? AND chat=?',
                        (source_generation, runtime.account, runtime.chat))
                    continue
                actual = {r[1] for r in runtime.db.execute(f'PRAGMA table_info("{table}")')}
                if not set(columns) <= actual:
                    raise ValueError('unsupported legacy schema: ' + table)
                for row in rows:
                    if 'account' in row:
                        row.update(account=runtime.account, chat=runtime.chat)
                names = ','.join('"' + c + '"' for c in columns)
                runtime.db.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({",".join("?" for _ in columns)})',
                    [tuple(r[c] for c in columns) for r in rows])
            for sid in subjects:
                runtime.db.execute('INSERT INTO v2_ids VALUES(?,?,?)', ('subject', sid, subject_map[sid]))
            sources = {(r['subject_id'], r['source_id']) for _, rows in tables.values() for r in rows
                       if r.get('subject_id') and r.get('source_id')}
            for sid, source_id in sources:
                external = text(source_id)
                runtime.db.execute('INSERT OR IGNORE INTO v2_ids VALUES(?,?,?)', ('source', source_id, external))
                raw = runtime.db.execute('SELECT role,observed_at,time_unknown FROM source_records WHERE subject_id=? AND source_id=?',
                    (sid, source_id)).fetchone()
                metadata = {'subjectId': subject_map[sid], 'sourceId': external, 'kind': 'legacy_import',
                    'producer': 'offline-migration', 'role': raw[0] if raw else 'unknown',
                    'observedAt': datetime.fromtimestamp(raw[1] / 1000, timezone.utc).isoformat() if raw and not raw[2] else None,
                    'originalAvailable': raw is not None}
                runtime.db.execute('INSERT INTO v2_sources VALUES(?,?,?,?)',
                    (sid, source_id, digest(metadata), canonical(metadata)))
            if runtime.store._has_fts:
                runtime.db.execute('INSERT INTO memory_fts(rowid,content) SELECT rowid,content FROM memories')
            # Existing legacy inference is not promoted into new asserted records.
            runtime.db.execute('UPDATE v2_state SET epoch=1 WHERE id=1')
        report.update(status='applied', versions=runtime.versions(), migrationId=uuid.uuid4().hex)
        if report['versions']['memoryGeneration'] != source_generation:
            raise ValueError('migration generation does not match legacy scope')
        atomic_json(stage / 'migration.json', report)
    except BaseException:
        runtime.close()
        # Failed staging copy is retained for diagnosis, never published.
        raise
    runtime.close()
    # Verify the committed file through a NEW read-only connection, after all
    # runtime close/rollback paths, and before the staging directory is published.
    with closing(sqlite3.connect((stage / 'memory.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        committed = ScopeRuntime.read_versions(db, runtime.account, runtime.chat)
    if committed != report['versions']:
        raise ValueError('committed migration versions do not match report; staging copy retained')
    if destination.exists():
        raise ValueError('destination appeared during migration')
    stage.rename(destination)
    return report


def rollback(destination, *, state_dir=None, apply=False):
    destination = Path(destination).absolute()
    if state_dir is not None:
        expected_parent = Path(state_dir).absolute() / 'v2'
        if destination.parent.resolve() != expected_parent.resolve() or not re.fullmatch('[0-9a-f]{64}', destination.name):
            raise ValueError('rollback destination must be a derived scope under state_dir/v2')
    destination = checked_path(destination, state_target=destination if state_dir is not None else None)
    report = json.loads((destination / 'migration.json').read_text(encoding='utf-8'))
    if state_dir is not None and destination != scope_destination(state_dir, report['scope']):
        raise ValueError('rollback scope does not match the derived destination')
    with closing(sqlite3.connect((destination / 'memory.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        scope = report['scope']
        current = ScopeRuntime.read_versions(db, digest(['scope', scope]), 'core:' + digest(scope))
    if current != report['versions']:
        raise ValueError('destination changed; freeze writers and reconcile before rollback')
    retired = destination.with_name(destination.name + '.rolled-back-' + report['migrationId'])
    if apply:
        destination.rename(retired)
    return {'status': 'rolled-back' if apply else 'dry-run', 'retired': str(retired), 'sourceUnchanged': True}


def main(argv=None):
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--rollback', type=Path)
    parser.add_argument('--state-dir', type=Path, help='same data directory as MemoryApplication.state_dir / memory-service --data-dir')
    parser.add_argument('--apply', action='store_true', help='default is dry-run')
    args = parser.parse_args(argv)
    if bool(args.manifest) == bool(args.rollback):
        parser.error('choose --manifest or --rollback')
    if args.rollback:
        result = rollback(args.rollback, state_dir=args.state_dir, apply=args.apply)
    else:
        spec = json.loads(checked_path(args.manifest).read_text(encoding='utf-8'))
        if 'destination' in spec:
            parser.error('replace destination with state_dir; the v2 scope path is derived automatically')
        if args.state_dir is not None:
            if spec.get('state_dir') is not None and Path(spec['state_dir']).resolve() != args.state_dir.resolve():
                parser.error('manifest state_dir conflicts with --state-dir')
            spec['state_dir'] = args.state_dir
        if spec.get('state_dir') is None:
            parser.error('state_dir is required in the manifest or via --state-dir')
        result = migrate(apply=args.apply, **spec)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
