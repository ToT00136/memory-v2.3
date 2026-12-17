"""Optional AST transport. All operations run inside the Core scope release gate."""
import json
from datetime import datetime, timezone

from core.memory.SourceRevocation import source_is_revoked
from memory_service.security import APIError, Credentials, canonical, digest, fields, scope_key, text

from core.contracts import AST_PREVIEW as PREVIEW, WIRE
METHODS = {record['path']: name for name, record in WIRE['astMethods'].items()} | {
    'evidence': 'evidence', 'jobs': 'get_job'}
CAPABILITIES = {'index': 'ast:index', 'snapshots': 'ast:snapshot', 'jobs': 'jobs:read'}


def require_preview(headers):
    if headers.get('X-Memory-Preview') != PREVIEW:
        raise APIError(400, 'preview_required')


def authorize(principal, scope, repo_id, capability, registration):
    grant = Credentials.grant(principal, scope, capability)
    repo = next((r for r in (registration.get('ast') or {}).get('repos', []) if r.get('repoId') == repo_id), None)
    if repo is None or repo_id not in grant.get('repoIds', []):
        raise APIError(404, 'resource_unavailable')
    if repo.get('subjectId', 'repo:' + repo_id) not in grant['subjectIds']:
        raise APIError(403, 'forbidden')
    return grant


def get_plugin(service, runtime, registration):
    configuration = registration.get('ast', {})
    if not isinstance(configuration, dict) or type(configuration.get('enabled', False)) is not bool:
        raise APIError(503, 'ast_unavailable')
    if not configuration.get('enabled', False):
        raise APIError(404, 'plugin_not_installed')
    key, revision = scope_key(runtime.scope), digest(configuration)
    existing = service.plugins.get(key)
    if existing is not None and existing._configuration_revision == revision:
        return existing
    try:
        from plugins.ast import ASTPlugin
    except ImportError:
        raise APIError(404, 'plugin_not_installed') from None
    repos = configuration.get('repos', [])
    if not isinstance(repos, list):
        raise APIError(503, 'ast_unavailable')

    def register_sources(scope, records):
        if scope_key(scope) != key:
            raise APIError(403, 'forbidden')
        with runtime.db:
            for record in records:
                ref = record['sourceRef']
                subject = runtime.internal('subject', ref['subjectId'])
                source = runtime.internal('source', ref['sourceId'])
                if source_is_revoked(runtime.store, runtime.account, runtime.chat, subject, source):
                    raise APIError(409, 'source_revoked')
                metadata = {**record, 'kind': 'ast_source', 'role': 'system', 'producer': 'registered-ast-indexer',
                            'observedAt': datetime.fromtimestamp(runtime.store.now() / 1000, timezone.utc).isoformat()}
                hashed = digest([ref, record['rawBlobHash']])
                old = runtime.db.execute('SELECT payload_hash FROM v2_sources WHERE subject=? AND source=?', (subject, source)).fetchone()
                if old is not None and old[0] != hashed:
                    raise APIError(409, 'source_conflict')
                runtime.register_id('subject', ref['subjectId'])
                runtime.register_id('source', ref['sourceId'])
                runtime.db.execute('INSERT OR IGNORE INTO v2_sources VALUES(?,?,?,?)', (subject, source, hashed, canonical(metadata)))

    def visible(scope, ref):
        if scope_key(scope) != key:
            return False
        runtime.versions()  # An unavailable safety authority must fail closed.
        return runtime.source_active(runtime.internal('subject', ref['subjectId']), runtime.internal('source', ref['sourceId']))

    plugin = ASTPlugin(service.directory / digest(runtime.scope) / 'ast.sqlite3',
        [{**repo, 'scope': runtime.scope} for repo in repos], source_visible=visible,
        register_sources=register_sources,
        authorize=lambda principal, scope, repo, capability: authorize(principal, scope, repo, capability, registration))
    plugin._configuration_revision = revision
    if existing is not None:
        if key in service.workers:
            plugin.close()
            raise APIError(409, 'ast_worker_restart_required')
        existing.close()
    service.plugins[key] = plugin
    return plugin


def remember_evidence(runtime, value):
    """Persist only versioned locator metadata; no source text or permission cache."""
    runtime.db.execute('CREATE TABLE IF NOT EXISTS v2_ast_evidence(id TEXT PRIMARY KEY, metadata TEXT NOT NULL)')
    def visit(node):
        if isinstance(node, dict):
            if str(node.get('evidenceId', '')).startswith('ast_e_') and 'sourceRef' in node:
                keys = ('evidenceId', 'repoId', 'snapshotId', 'indexGeneration', 'sourceRef', 'range',
                        'fileId', 'path', 'rawBlobHash', 'grammarVersion', 'resolverVersion')
                metadata = {k: node[k] for k in keys if k in node}
                runtime.db.execute('INSERT OR IGNORE INTO v2_ast_evidence VALUES(?,?)',
                                   (node['evidenceId'], canonical(metadata)))
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)
    with runtime.db:
        visit(value)


def drain_outbox(runtime, plugin):
    """Bounded and retryable. A failed cleanup never undoes the safety commit."""
    rows = runtime.db.execute('SELECT id,kind,payload FROM v2_outbox WHERE processed=0 ORDER BY id LIMIT 32').fetchall()
    for row in rows:
        payload = json.loads(row['payload'])
        if row['kind'] == 'revoke-source':
            # Replayed events are safe even after a newer generation was indexed.
            plugin.purge_sources(runtime.scope, payload['sourceRefs'])
        with runtime.db:
            runtime.db.execute('UPDATE v2_outbox SET processed=1 WHERE id=?', (row['id'],))


def evidence(service, runtime, registration, principal, body, subjects, result):
    ids = [i for i in body.get('evidenceIds', []) if i.startswith('ast_e_')]
    if not ids:
        return result
    # Only locators previously released through this scope can be expanded.
    exists = runtime.db.execute("SELECT 1 FROM sqlite_master WHERE name='v2_ast_evidence'").fetchone()
    if not exists:
        return result
    plugin = get_plugin(service, runtime, registration)
    remaining = body.get('maxChars', 1200) - sum(len(i.get('excerpt', '')) + len(i.get('original', '')) for i in result['items'])
    for eid in ids:
        row = runtime.db.execute('SELECT metadata FROM v2_ast_evidence WHERE id=?', (eid,)).fetchone()
        if row is None:
            continue
        meta = json.loads(row[0])
        if meta['sourceRef']['subjectId'] not in subjects:
            continue
        authorize(principal, runtime.scope, meta['repoId'], 'ast:read', registration)
        lookup = {k: meta[k] for k in ('repoId', 'snapshotId', 'indexGeneration')}
        expanded = plugin.evidence({**lookup, 'scope': runtime.scope, 'evidenceIds': [eid],
                                    'includeOriginal': True,
                                    'maxChars': max(0, remaining) if body.get('limit', 4) else 0}, principal)
        for item in expanded['items']:
            source = item.pop('content', '')
            if not body.get('limit', 4):
                source = ''
            excerpt = source[:remaining]
            remaining -= len(excerpt)
            original = source[:remaining] if body.get('includeOriginal') else ''
            remaining -= len(original)
            item.update(excerpt=excerpt, derivedFrom=[], memoryIds=[])
            if body.get('includeOriginal'):
                item['original'] = original
                item['truncated'] = item.get('truncated', False) or len(original) < len(source)
            result['items'].append(item)
            result['truncated'] |= item.get('truncated', False)
    return result
