"""One-command import of every scope in an explicit OFFLINE SQLite copy.

Dry-run by default. No host/state discovery, credentials, API calls or services
are started. Per-scope copying delegates to migration.py; publication is one
directory rename only after every committed copy and count has been verified.
"""
from contextlib import closing
import argparse
import json
from pathlib import Path
import re
import sqlite3
import uuid

from memory_core.migration import (checked_path, scope_destination, _selection, _migrate_selected,
                                   rollback as rollback_scope, DEPENDENTS, OMIT)
from memory_core.runtime import ScopeRuntime
from memory_service.security import digest, scope_key
from services.atomic_files import atomic_json

JOURNAL = 'memory-import.json'
CONFIG = 'memory-import.local.json'
VIEWS = {'self', 'user', 'third-person', 'hypothetical'}


def _plan(db, tenant, workspace):
    layout = []
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        if name.startswith(('sqlite_', 'memory_fts', 'v2_')) or name in OMIT:
            continue
        if not name.replace('_', '').isalnum():
            raise ValueError('unsupported legacy table')
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{name}")')}
        if not {'account', 'chat'} <= columns and name not in DEPENDENTS:
            raise ValueError('unsupported legacy table: ' + name)
        layout.append((name, columns))
    memory_columns = next((cols for name, cols in layout if name == 'memories'), set())
    if not {'account', 'chat', 'subject_id'} <= memory_columns:
        raise ValueError('unsupported legacy memory schema')
    owners = db.execute('SELECT account,chat,generation FROM scopes ORDER BY account,chat').fetchall()
    if not 1 <= len(owners) <= 256:
        raise ValueError('batch import requires 1..256 explicit source scopes')
    result = []
    for account, chat, generation in owners:
        if type(generation) is not int or generation < 0:
            raise ValueError('invalid legacy generation')
        subjects = set()
        for name, columns in layout:
            if {'account', 'chat', 'subject_id'} <= columns:
                subjects.update(row[0] for row in db.execute(f'SELECT DISTINCT subject_id FROM "{name}" '
                    'WHERE account=? AND chat=?', (account, chat)) if row[0])
        if len(subjects) > 32 or any(not isinstance(s, str) or not re.fullmatch('[0-9a-f]{64}', s) for s in subjects):
            raise ValueError('scope requires canonical subject IDs and at most 32 subjects')
        column = 'perspective' if 'perspective' in memory_columns else "'self'"
        views = dict(db.execute('SELECT ' + column + ',COUNT(*) FROM memories WHERE account=? AND chat=? GROUP BY 1',
                               (account, chat)).fetchall())
        if set(views) - VIEWS:
            raise ValueError('unsupported legacy perspective')
        scope = {'tenantId': tenant, 'workspaceId': workspace, 'namespace': 'chat-' + digest([account, chat])}
        scope_key(scope)
        result.append({'account': account, 'chat': chat, 'scope': scope, 'sourceGeneration': generation,
                       'subjects': {sid: 'legacy-subject:' + sid for sid in sorted(subjects)},
                       'perspectives': views, 'memoryCount': sum(views.values())})
    if sum(row['memoryCount'] for row in result) != db.execute('SELECT COUNT(*) FROM memories').fetchone()[0]:
        raise ValueError('memories without a registered source scope')
    return result


def import_all(source_copy, state_dir, *, tenant='local', workspace='legacy-import',
               expected_memories=None, token_env='MEMORY_IMPORT_TOKEN', apply=False):
    source = checked_path(source_copy)
    if not re.fullmatch('[A-Z_][A-Z0-9_]{0,63}', token_env):
        raise ValueError('invalid token environment variable name')
    if expected_memories is not None and (type(expected_memories) is not int or expected_memories < 0):
        raise ValueError('invalid expected memory count')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')  # All plan and copy reads share ONE SQLite snapshot.
        plan = _plan(db, tenant, workspace)
        total = sum(row['memoryCount'] for row in plan)
        if expected_memories is not None and total != expected_memories:
            raise ValueError(f'expected {expected_memories} memories, found {total}')
        state = scope_destination(state_dir, plan[0]['scope']).parent.parent
        if state.exists():
            raise ValueError('batch destination must not exist; freeze existing writers separately')
        summary = {'schemaVersion': 1, 'status': 'dry-run', 'sourceUnchanged': True,
            'stateDir': str(state), 'scopeCount': len(plan), 'memoryCount': total,
            'configuration': str(state / CONFIG), 'tokenEnv': token_env,
            'scopes': [{'scope': row['scope'], 'memoryCount': row['memoryCount'],
                        'subjectCount': len(row['subjects']), 'perspectives': row['perspectives']} for row in plan]}
        if not apply:
            return summary
        state.parent.mkdir(parents=True, exist_ok=True)
        stage = state.with_name(state.name + '.pending-' + uuid.uuid4().hex)
        stage.mkdir()
        reports = []
        for row in plan:
            tables = _selection(db, row['account'], row['chat'])
            report = _migrate_selected(tables, scope_destination(stage, row['scope']),
                scope=row['scope'], subject_map=row['subjects'], apply=True)
            final_destination = scope_destination(state, row['scope'])
            staged_destination = scope_destination(stage, row['scope'])
            with closing(sqlite3.connect((staged_destination / 'memory.sqlite3').as_uri() + '?mode=ro', uri=True)) as copied:
                if copied.execute('SELECT COUNT(*) FROM memories').fetchone()[0] != row['memoryCount']:
                    raise ValueError('committed batch count mismatch; staging retained')
            report.update(stateDir=str(state), destination=str(final_destination))
            atomic_json(staged_destination / 'migration.json', report)
            reports.append({'scope': row['scope'], 'versions': report['versions'], 'memoryCount': row['memoryCount']})
        config = {'memory': {'enabled': True}, 'scopes': [
            {'scope': row['scope'], 'defaultRecallPerspectives': sorted(row['perspectives']) or ['self']} for row in plan],
            'credentials': [{'principalId': 'legacy-import-reader', 'tokenEnv': token_env, 'grants': [
                {'scope': row['scope'], 'subjectIds': list(row['subjects'].values()),
                 'perspectives': sorted(row['perspectives']) or ['self'],
                 'capabilities': ['memory:read', 'memory:evidence']} for row in plan if row['subjects']]}]}
        atomic_json(stage / CONFIG, config)  # No token value or source text.
        summary.update(status='applied', migrationId=uuid.uuid4().hex, committedScopes=reports)
        # Preserve the explicit host binding without echoing account/chat IDs or
        # source text to stdout. This private journal is ignored by Git.
        atomic_json(stage / JOURNAL, {**summary, 'sourceBindings': [
            {'account': row['account'], 'chat': row['chat'], 'scope': row['scope'],
             'subjectMap': row['subjects']} for row in plan]})
    if state.exists():
        raise ValueError('batch destination appeared; staging retained')
    # Recheck the resolved destination immediately before the one publication.
    if scope_destination(state, plan[0]['scope']).parent.parent != state:
        raise ValueError('batch destination changed; staging retained')
    stage.rename(state)
    return summary


def rollback_all(state_dir, *, apply=False):
    state = Path(state_dir).absolute()
    # Root/parent link checks before reading the journal; only this declared
    # output directory gets the destination capability, never a source copy.
    state = checked_path(state, state_target=state)
    report = json.loads((state / JOURNAL).read_text(encoding='utf-8'))
    if report.get('status') != 'applied' or not re.fullmatch('[0-9a-f]{32}', report.get('migrationId', '')):
        raise ValueError('invalid batch import journal')
    expected = {scope_destination(state, item['scope']).name for item in report['committedScopes']}
    actual = set()
    for entry in (state / 'v2').iterdir():
        if entry.is_symlink() or (hasattr(entry, 'is_junction') and entry.is_junction()) or not entry.is_dir():
            raise ValueError('batch scope inventory changed')
        actual.add(entry.name)
    if not expected or actual != expected:
        raise ValueError('batch scope inventory changed')
    for item in report['committedScopes']:
        scope = item['scope']
        destination = scope_destination(state, scope)
        rollback_scope(destination, state_dir=state)  # Check every scope before moving ANY.
        with closing(sqlite3.connect((destination / 'memory.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
            current = ScopeRuntime.read_versions(db, digest(['scope', scope]), 'core:' + digest(scope))
        if current != item['versions']:
            raise ValueError('batch destination changed; freeze and reconcile before rollback')
    retired = state.with_name(state.name + '.rolled-back-' + report['migrationId']).resolve()
    if retired.parent != state.parent or retired.exists():
        raise ValueError('unsafe or existing rollback destination')
    if apply:
        state.rename(retired)
    return {'status': 'rolled-back' if apply else 'dry-run', 'retired': str(retired), 'sourceUnchanged': True}


def main(argv=None):
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--source-copy', type=Path)
    group.add_argument('--rollback', type=Path)
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--tenant', default='local')
    parser.add_argument('--workspace', default='legacy-import')
    parser.add_argument('--expected-memories', type=int)
    parser.add_argument('--token-env', default='MEMORY_IMPORT_TOKEN')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.rollback:
            result = rollback_all(args.rollback, apply=args.apply)
        else:
            if args.state_dir is None:
                parser.error('--state-dir is required')
            result = import_all(args.source_copy, args.state_dir, tenant=args.tenant, workspace=args.workspace,
                expected_memories=args.expected_memories, token_env=args.token_env, apply=args.apply)
    except (ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
