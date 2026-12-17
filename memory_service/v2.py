"""v2 HTTP contract and the shared scope release gate."""
from __future__ import annotations
import json
import sqlite3
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from memory_core.runtime import ScopeRuntime
from memory_service.security import APIError, Credentials, digest, fields, integer, scope_key, strings, text
from memory_service.configuration import scope_memory_policy
from memory_service.response import prepare_envelope

from core.contracts import API_VERSION, LIMITS, OPERATIONS, allowed_fields

ALLOWED = allowed_fields()
CAPABILITY = {name: record['capability'] for name, record in OPERATIONS.items() if record['capability']}
SAFE = {name for name, record in OPERATIONS.items() if record['safeWhenDisabled']}


class V2Service:
    def __init__(self, directory, configuration, *, remote_reflection=None, resource_dir=None, store_factory=None):
        self.directory, self.configuration = Path(directory), configuration
        from core.memory.StoreFactory import MemoryStoreFactory
        self.store_factory = store_factory or MemoryStoreFactory(resource_dir or self.directory)
        self.runtimes = {}
        self.plugins = {}
        self.workers = {}
        self.watchers = {}
        self.remote_reflection = remote_reflection
        import threading
        self.lock = threading.RLock()

    def close(self):
        for watcher in self.watchers.values():
            watcher.close()
        for worker in self.workers.values():
            worker.close()
        for plugin in self.plugins.values():
            plugin.close()
        for runtime in self.runtimes.values():
            runtime.close()

    def runtime(self, scope, config):
        key = scope_key(scope)
        registration = next((r for r in config.get('scopes', []) if scope_key(r['scope']) == key), None)
        if registration is None:
            raise APIError(403, 'forbidden')
        with self.lock:
            if key not in self.runtimes:
                runtime = ScopeRuntime(self.directory / digest(scope), scope, scope_memory_policy(config, registration), store_factory=self.store_factory)
                self.runtimes[key] = runtime
            return self.runtimes[key], registration

    def handle(self, method, path, headers, body, emit):
        request_id = uuid.uuid4().hex
        try:
            supplied = headers.get('X-Request-Id')
            if supplied:
                request_id = text(supplied, 160)
            cfg = self.configuration.read()
            auth = Credentials(cfg)
            principal = auth.authenticate(headers.get('Authorization'))
            parsed = urlparse(path)
            operation = parsed.path.removeprefix('/v2/')
            if operation == 'health' and method == 'GET':
                emit(200, {'ok': True, 'apiVersion': API_VERSION, 'requestId': request_id,
                           'data': {'status': 'ready', 'component': 'memory-core', 'version': '2.3.0'}})
                return
            if operation.startswith('ast/') or operation.startswith('jobs/'):
                return self.ast_request(operation, body, principal, cfg, headers, request_id, emit,
                                        method=method, query=parsed.query)
            if operation == 'capabilities' and method == 'GET':
                query = parse_qs(parsed.query, keep_blank_values=True)
                if set(query) != {'tenantId', 'workspaceId', 'namespace'} or any(len(v) != 1 for v in query.values()):
                    raise APIError(400, 'invalid_request')
                body = {'scope': {k: v[0] for k, v in query.items()}}
            elif method != 'POST':
                raise APIError(404, 'resource_unavailable')
            if operation not in ALLOWED:
                raise APIError(404, 'resource_unavailable')
            fields(body, ALLOWED[operation], ('scope',))
            if body.get('extensions') not in (None, {}):
                raise APIError(400, 'unknown_field')
            scope_key(body['scope'])
            views = self.read_views(operation, body, cfg)
            view = views[0]
            if view not in ('self', 'user', 'third-person', 'hypothetical'):
                raise APIError(400, 'invalid_request')
            capability = CAPABILITY.get(operation)
            if operation == 'forget' and isinstance(body.get('selector'), dict) and 'subjectIds' in body['selector']:
                capability = 'memory:forget-subject'
            if capability:
                grant = auth.grant(principal, body['scope'], capability, view)
            else:
                grant = next((g for g in principal.get('grants', []) if scope_key(g['scope']) == scope_key(body['scope']) and g.get('capabilities')), None)
                if grant is None:
                    raise APIError(403, 'forbidden')
            if operation == 'recall':
                grants = [auth.grant(principal, body['scope'], capability, selected) for selected in views]
                common = set(grants[0].get('subjectIds', []))
                for permitted in grants[1:]:
                    common.intersection_update(permitted.get('subjectIds', []))
                subjects = body.get('subjectIds', sorted(common))
                if any(set(subjects) - set(permitted.get('subjectIds', [])) for permitted in grants):
                    raise APIError(403, 'forbidden')
            else:
                subjects = body.get('subjectIds', grant.get('subjectIds'))
            strings(subjects)
            if set(subjects) - set(grant['subjectIds']):
                raise APIError(403, 'forbidden')
            if operation == 'evidence' and 'subjectIds' not in body:
                raise APIError(400, 'invalid_request')
            for boolean in ('includeOriginal', 'includeInferences'):
                if boolean in body and type(body[boolean]) is not bool:
                    raise APIError(400, 'invalid_request')
            if body.get('includeOriginal'):
                original = auth.grant(principal, body['scope'], 'memory:original', view)
                if set(subjects) - set(original['subjectIds']):
                    raise APIError(403, 'forbidden')
            runtime, registration = self.runtime(body['scope'], cfg)
            with runtime.gate, runtime.store._lock:
                # Reauthenticate after waiting for the release gate. A request may
                # have waited behind another request that revoked its old grant.
                cfg = self.configuration.read()
                auth = Credentials(cfg)
                principal = auth.authenticate(headers.get('Authorization'))
                _, registration = self.runtime(body['scope'], cfg)
                if capability:
                    grant = auth.grant(principal, body['scope'], capability, view)
                else:
                    grant = next((g for g in principal.get('grants', []) if scope_key(g['scope']) == scope_key(body['scope']) and g.get('capabilities')), None)
                    if grant is None:
                        raise APIError(403, 'forbidden')
                if operation == 'recall':
                    current_views = self.read_views(operation, body, cfg)
                    if current_views != views:
                        raise APIError(409, 'configuration_changed')
                    for selected in views:
                        permitted = auth.grant(principal, body['scope'], capability, selected)
                        if set(subjects) - set(permitted.get('subjectIds', [])):
                            raise APIError(403, 'forbidden')
                if set(subjects) - set(grant.get('subjectIds', [])):
                    raise APIError(403, 'forbidden')
                if body.get('includeOriginal'):
                    original = auth.grant(principal, body['scope'], 'memory:original', view)
                    if set(subjects) - set(original['subjectIds']):
                        raise APIError(403, 'forbidden')
                if 'reason' in body:
                    from memory_service.security import content_text
                    content_text(body['reason'], 1000)
                runtime.set_policy(scope_memory_policy(cfg, registration))
                runtime.bind_grants(cfg.get('credentials', []), hashed=getattr(cfg, 'credentials_digest', None))
                runtime.authorized_subjects = list(subjects)
                runtime.authorized_ast_repos = {r for g in principal.get('grants', [])
                    if scope_key(g['scope']) == scope_key(runtime.scope) and 'ast:read' in g.get('capabilities', [])
                    for r in g.get('repoIds', [])}
                if not runtime.policy['enabled'] and operation not in SAFE:
                    raise APIError(403, 'forbidden')
                if operation in ('evidence', 'working-set') or operation == 'recall' and 'expectedGeneration' in body:
                    runtime.check_generation(body.get('expectedGeneration'))
                if operation == 'capabilities':
                    from memory_core.reflection import RULE_VERSION
                    data = {'versions': ['1', '2'], 'idempotencyRetentionSeconds': runtime.receipt_retention_seconds,
                            'limits': {name: LIMITS[name] for name in ('requestBytes', 'rememberItems', 'contentChars')},
                            'features': {name: {'enabled': runtime.policy[name]['enabled'],
                                               'status': 'available' if runtime.policy['enabled'] and runtime.policy[name]['enabled'] else 'disabled'}
                                         for name in ('gestalt', 'inertia', 'reflection')},
                            'maintenance': {'mode':'background','intervalSeconds':runtime.maintenance.interval,
                                            'lastErrorType':runtime.maintenance.error},
                            'defaultReadPerspectives': self.read_views('recall', {'scope':body['scope']}, cfg),
                            'reflectionBackend': RULE_VERSION, 'retrieval': 'hybrid' if runtime.store.embedder else 'lexical',
                            'embedding': dict(runtime.embedding_status), 'semanticThreshold': runtime.store.semantic_threshold,
                            'ast': 'available' if (registration.get('ast') or {}).get('enabled') else 'disabled'}
                elif operation == 'remember':
                    data = runtime.remember(principal['principalId'], body, subjects, grant)
                    data['cognitionTasks'] = self.cognition(runtime, registration, principal, subjects, data['memoryIds'])
                elif operation == 'forget':
                    data = runtime.forget(principal['principalId'], body, subjects)
                elif operation == 'revoke-source':
                    data = runtime.revoke(principal['principalId'], body, subjects)
                elif operation == 'candidates/review':
                    data = runtime.review_candidate(principal['principalId'], body, subjects)
                else:
                    if operation in ('recall', 'working-set'):
                        self.cognition(runtime, registration, principal, subjects)
                    data = (runtime.recall_views(body, subjects, views) if operation == 'recall'
                            else getattr(runtime, operation.replace('-', '_'))(body, subjects))
                    if operation == 'recall' and body.get('retrieval') is not None:
                        data = self.code_recall(runtime, registration, principal, body, data, headers)
                    elif operation == 'evidence':
                        from memory_service.ast_gateway import evidence
                        data = evidence(self, runtime, registration, principal, body, subjects, data)
                envelope = {'ok': True, 'apiVersion': API_VERSION, 'requestId': request_id, 'scope': body['scope'],
                    **({'previewVersion': 'ast-2026-11'} if body.get('retrieval') else {}),
                    **runtime.versions(), 'data': data}
            self.release_response(runtime, envelope, headers, cfg, emit)
        except APIError as exc:
            emit(exc.status, {'ok': False, 'apiVersion': API_VERSION, 'requestId': request_id,
                'error': {'code': exc.code, 'message': exc.code, 'retryable': exc.status in (429, 503),
                          **({'details': exc.details} if exc.details else {})}})
        except (ValueError, TypeError, KeyError, AttributeError):
            emit(400, {'ok': False, 'apiVersion': API_VERSION, 'requestId': request_id,
                       'error': {'code': 'invalid_request', 'message': 'invalid_request', 'retryable': False}})
        except (sqlite3.Error, OSError):
            emit(503, {'ok': False, 'apiVersion': API_VERSION, 'requestId': request_id,
                       'error': {'code': 'safety_fence_unavailable', 'message': 'safety_fence_unavailable', 'retryable': True}})

    @staticmethod
    def read_views(operation, body, configuration):
        if operation != 'recall':
            return [body.get('perspective', 'self')]
        if 'perspective' in body and 'perspectives' in body:
            raise APIError(400, 'invalid_request')
        registration = next((r for r in configuration.get('scopes', []) if r['scope'] == body['scope']), {})
        views = body.get('perspectives', [body['perspective']] if 'perspective' in body
                         else registration.get('defaultRecallPerspectives', ['self']))
        if (not isinstance(views, list) or not 1 <= len(views) <= 4 or len(set(views)) != len(views)
                or any(view not in ('self','user','third-person','hypothetical') for view in views)):
            raise APIError(400, 'invalid_request')
        return views

    def ast_request(self, operation, body, principal, cfg, headers, request_id, emit, *, method='POST', query=''):
        from memory_service.ast_gateway import (PREVIEW, METHODS, CAPABILITIES, authorize,
            drain_outbox, get_plugin, remember_evidence, require_preview)
        require_preview(headers)
        action = operation.removeprefix('ast/')
        if method == 'GET':
            values = parse_qs(query, keep_blank_values=True)
            if any(len(v) != 1 for v in values.values()):
                raise APIError(400, 'invalid_request')
            flat = {k: v[0] for k, v in values.items()}
            scope = {k: flat.pop(k, None) for k in ('tenantId', 'workspaceId', 'namespace')}
            body = {'scope': scope, **flat}
            if 'limit' in body:
                try:
                    body['limit'] = int(body['limit'])
                except ValueError:
                    raise APIError(400, 'invalid_request') from None
            if action == 'snapshots':
                target, capability = 'list_snapshots', 'ast:read'
            elif action.startswith('snapshots/'):
                body['snapshotId'] = text(action.removeprefix('snapshots/'))
                target, capability = 'get_snapshot', 'ast:read'
            elif operation.startswith('jobs/'):
                body['jobId'] = text(operation.removeprefix('jobs/'))
                target, capability = 'get_job', 'jobs:read'
            else:
                raise APIError(404, 'resource_unavailable')
        elif method == 'POST' and action in METHODS:
            target, capability = METHODS[action], CAPABILITIES.get(action, 'ast:read')
        else:
            raise APIError(404, 'resource_unavailable')
        if not isinstance(body, dict):
            raise APIError(400, 'invalid_request')
        scope_key(body.get('scope'))
        Credentials.grant(principal, body['scope'], capability)
        runtime, registration = self.runtime(body['scope'], cfg)
        with runtime.gate, runtime.store._lock:
            cfg = self.configuration.read()
            principal = Credentials(cfg).authenticate(headers.get('Authorization'))
            _, registration = self.runtime(body['scope'], cfg)
            authorize(principal, body['scope'], text(body.get('repoId')), capability, registration)
            if target == 'get_job':
                authorize(principal, body['scope'], body['repoId'], 'ast:index', registration)
            if target == 'evidence':
                authorize(principal, body['scope'], body['repoId'], 'memory:evidence', registration)
                if body.get('includeOriginal'):
                    authorize(principal, body['scope'], body['repoId'], 'memory:original', registration)
            runtime.set_policy(scope_memory_policy(cfg, registration))
            runtime.bind_grants(cfg.get('credentials', []), hashed=getattr(cfg, 'credentials_digest', None))
            if not runtime.policy['enabled']:
                raise APIError(403, 'forbidden')
            plugin = get_plugin(self, runtime, registration)
            try:
                drain_outbox(runtime, plugin)
            except (sqlite3.Error, OSError):
                pass  # The live source gate still governs every output.
            if target == 'index' and body.get('async') is True:
                request = dict(body)
                request.pop('async')
                data = self.queue_index(runtime, plugin, request, principal, headers)
            else:
                data = getattr(plugin, target)(body, principal)
            remember_evidence(runtime, data)
            if target == 'index':
                data['cognitionTasks'] = self.cognition(runtime, registration, principal,
                    sorted({s for g in principal.get('grants', []) if scope_key(g['scope']) == scope_key(runtime.scope)
                            and 'memory:read' in g.get('capabilities', []) for s in g.get('subjectIds', [])}))
            versions = {k: data[k] for k in ('repoId', 'snapshotId', 'indexGeneration', 'grammarVersion', 'resolverVersion') if k in data}
            envelope = {'ok': True, 'apiVersion': API_VERSION, 'previewVersion': PREVIEW, 'requestId': request_id,
                        'scope': body['scope'], **runtime.versions(), **versions, 'data': data}
        self.release_response(runtime, envelope, headers, cfg, emit)

    def code_recall(self, runtime, registration, principal, body, data, headers):
        fields(body['retrieval'], ('code',), ('code',))
        code = body['retrieval']['code']
        fields(code, ('repoId', 'snapshotId', 'indexGeneration', 'symbolIds', 'relation', 'structuralPolicy', 'paths'))
        if (registration.get('ast') or {}).get('enabled'):
            from memory_service.ast_gateway import get_plugin, remember_evidence, require_preview
            require_preview(headers)
            if 'subjectIds' in body:
                repo = next((r for r in registration['ast'].get('repos', []) if r.get('repoId') == code.get('repoId')), {})
                if repo.get('subjectId', 'repo:' + str(code.get('repoId'))) not in body['subjectIds']:
                    raise APIError(403, 'forbidden')
            plugin = get_plugin(self, runtime, registration)
            result = plugin.code_query({'scope': body['scope'], **code, 'query': body['query'],
                                        'limit': body.get('limit', 6)}, principal)
            remember_evidence(runtime, result)
            return {**data, 'codeItems': result['items'], 'degraded': result['degraded'],
                    'codeContext': {k: v for k, v in result.items() if k != 'items'}}
        if code.get('structuralPolicy', 'required') == 'required':
            raise APIError(503, 'ast_unavailable')
        if code.get('structuralPolicy') != 'preferred' or not (code.get('symbolIds') or code.get('paths')):
            raise APIError(400, 'invalid_request')
        return {**data, 'codeItems': [], 'degraded': True, 'missingConstraints': ['ast_unavailable']}

    def cognition(self, runtime, registration, principal, subjects, memory_ids=None):
        from memory_core.tasks import StructureLinkTask
        from memory_service.ast_gateway import authorize, get_plugin
        result = {}
        if (registration.get('ast') or {}).get('enabled'):
            repos = []
            for repo in registration['ast'].get('repos', []):
                try:
                    authorize(principal, runtime.scope, repo['repoId'], 'ast:read', registration)
                    if repo.get('subjectId', 'repo:' + repo['repoId']) in subjects:
                        repos.append(repo['repoId'])
                except APIError:
                    continue
            if repos:
                try:
                    result['structure'] = StructureLinkTask().run(runtime, get_plugin(self, runtime, registration),
                        repos=repos, subjects=subjects, memory_ids=memory_ids)
                except (APIError, sqlite3.Error, OSError):
                    result['structure'] = {'status': 'retryable_failure'}
        if memory_ids is not None and self.remote_reflection is not None:
            try:
                result['remoteReflection'] = self.remote_reflection.run(runtime, memory_ids)
            except (APIError, sqlite3.Error, OSError):
                result['remoteReflection'] = {'status': 'failed_or_denied'}
        return result

    def queue_index(self, runtime, plugin, body, principal, headers):
        from plugins.ast.worker import IndexWorker
        key = scope_key(runtime.scope)
        worker = self.workers.get(key)
        if worker is None:
            worker = self.workers[key] = IndexWorker(plugin)
        def execute():
            outcome = []
            self.ast_request('ast/index', body, principal, self.configuration.read(), dict(headers),
                uuid.uuid4().hex, lambda status, value: outcome.append(value))
            return outcome[0]['data']
        return worker.submit(body, principal, execute=execute)

    def watch_repository(self, scope, repo_id, authorization, *, interval=1.0):
        """Explicit trusted-host opt-in; never started by default configuration."""
        from plugins.ast.worker import IndexWorker, RepositoryWatcher
        from memory_service.ast_gateway import get_plugin, authorize, PREVIEW
        headers = {'Authorization': authorization, 'X-Memory-Preview': PREVIEW}
        cfg = self.configuration.read()
        principal = Credentials(cfg).authenticate(authorization)
        runtime, registration = self.runtime(scope, cfg)
        key = (scope_key(scope), repo_id)
        with runtime.gate, runtime.store._lock:
            authorize(principal, scope, repo_id, 'ast:index', registration)
            if key in self.watchers or len(self.watchers) >= 8:
                raise APIError(409, 'watcher_limit_or_duplicate')
            plugin = get_plugin(self, runtime, registration)
            worker_key = scope_key(scope)
            if worker_key not in self.workers:
                self.workers[worker_key] = IndexWorker(plugin)
            def capture():
                with runtime.gate, runtime.store._lock, plugin.lock:
                    current = self.configuration.read()
                    actor = Credentials(current).authenticate(authorization)
                    _, registered = self.runtime(scope, current)
                    authorize(actor, scope, repo_id, 'ast:index', registered)
                    if get_plugin(self, runtime, registered) is not plugin:
                        raise APIError(409, 'ast_worker_restart_required')
                    runtime.set_policy(scope_memory_policy(current, registered))
                    if not runtime.policy['enabled']:
                        raise APIError(403, 'forbidden')
                    context, repo, record = plugin._context({'scope': scope, 'repoId': repo_id}, actor, 'ast:index', set())
                    files = plugin._freeze_files(context, repo, record)
                    generation = plugin.db.execute('SELECT COALESCE(MAX(generation),0) FROM generations WHERE scope=? AND repo=?',
                        (context, repo)).fetchone()[0]
                    return digest([(p, m['rawBlobHash']) for p, _, m in files]), generation
            watcher = RepositoryWatcher(plugin, self.workers[worker_key], {'scope': scope, 'repoId': repo_id}, principal,
                interval=interval, capture=capture,
                submit=lambda body: self.queue_index(runtime, plugin, body, principal, headers))
            self.watchers[key] = watcher
            return watcher.start()

    def release_response(self, runtime, envelope, headers, configuration, emit):
        # Encoding can be CPU-heavy: do it outside both request/SQLite locks.
        prepared = prepare_envelope(envelope)
        revision = getattr(configuration, 'revision', None) or digest(configuration)
        with runtime.gate:
            with runtime.store._lock:
                current = self.configuration.read()
                Credentials(current).authenticate(headers.get('Authorization'))
                if (getattr(current, 'revision', None) or digest(current)) != revision:
                    raise APIError(409, 'configuration_changed')
                versions = runtime.versions()
                if any(envelope[key] != value for key,value in versions.items()):
                    raise APIError(409, 'generation_conflict', {'currentGeneration': versions['memoryGeneration']})
            # Keep the publication fence against revoke, NOT the SQLite lock.
            # Same-scope slow writers can still delay revoke; socket writes are
            # bounded by the HTTP transport timeout, not advertised as unlimited throughput.
            emit(200, prepared)
