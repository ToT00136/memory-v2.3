"""Optional, source-fenced AST index over immutable, bounded repository snapshots."""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import hmac
import io
import inspect
import json
import os
import re
from pathlib import Path, PurePosixPath
import secrets
import sqlite3
import stat
import threading
import time
import uuid
from collections import deque

from memory_service.security import APIError, canonical, digest, fields, integer, scope_key, strings, text
from .python import PythonAdapter, hashed, signature_issues
from .javascript import MultiLanguageAdapter, EXTENSIONS, resolve_files

from core.contracts import AST_PREVIEW as PREVIEW
IGNORE = {'.git', '.hg', '.svn', 'node_modules', '__pycache__', '.venv', 'venv', 'env', 'dist', 'build', '.tox', '.cache', 'state', 'runtime', 'models', 'offline-memory.js'}
RELATIONS = {'calls', 'reads', 'writes', 'captures', 'imports', 'aliases', 'exports', 'inherits', 'decorates', 'annotates', 'contains'}
COMMON = {'scope', 'repoId', 'extensions'}


def synchronized(method):
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapped


class ASTPlugin:
    """The host must hold its scope release gate through serialization of results.

    ``source_visible(scope, source_ref)`` is a live authority lookup, never a cache.
    ``authorize(principal, scope, repo_id, capability)`` can impose tighter policy.
    Repositories are trusted host registrations, not request-created resources.
    """
    def __init__(self, db_path, repos, *, authorize=None, source_visible=None, register_sources=None, adapter=None):
        self.lock = threading.RLock()
        self.authorize_callback, self.source_visible = authorize, source_visible
        self.register_sources = register_sources
        self.adapter = adapter or MultiLanguageAdapter()
        self.repos = {}
        for entry in repos:
            key = (scope_key(entry['scope']), text(entry['repoId']))
            root = Path(entry['root']).resolve(strict=True)
            if not root.is_dir() or key in self.repos:
                raise ValueError('invalid repository registration')
            rootfd = None
            root_handle = None
            if os.name == 'posix':
                rootfd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
                try:
                    for component in root.parts[1:]:
                        nextfd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=rootfd)
                        os.close(rootfd)
                        rootfd = nextfd
                except Exception:
                    os.close(rootfd)
                    for registered in self.repos.values():
                        if registered.get('_root_fd') is not None:
                            os.close(registered['_root_fd'])
                    raise
            elif os.name == 'nt':
                from .windows import pin_root, close
                try:
                    root_handle = pin_root(root)
                except BaseException:
                    for registered in self.repos.values():
                        close(registered.get('_root_handle'))
                    raise
            self.repos[key] = {**entry, 'root': root, '_root_fd': rootfd, '_root_handle': root_handle,
                               'subjectId': entry.get('subjectId', 'repo:' + entry['repoId'])}
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS ast_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS snapshots (
          scope TEXT NOT NULL, repo TEXT NOT NULL, id TEXT NOT NULL, created REAL NOT NULL,
          manifest TEXT NOT NULL, metadata TEXT NOT NULL, PRIMARY KEY(scope,repo,id));
        CREATE TABLE IF NOT EXISTS files (
          scope TEXT NOT NULL, repo TEXT NOT NULL, snapshot TEXT NOT NULL, path TEXT NOT NULL,
          blob BLOB NOT NULL, metadata TEXT NOT NULL, PRIMARY KEY(scope,repo,snapshot,path));
        CREATE TABLE IF NOT EXISTS generations (
          scope TEXT NOT NULL, repo TEXT NOT NULL, generation INTEGER NOT NULL, snapshot TEXT NOT NULL,
          metadata TEXT NOT NULL, PRIMARY KEY(scope,repo,generation));
        CREATE TABLE IF NOT EXISTS symbols (
          scope TEXT NOT NULL, repo TEXT NOT NULL, generation INTEGER NOT NULL, id TEXT NOT NULL,
          path TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(scope,repo,generation,id));
        CREATE TABLE IF NOT EXISTS edges (
          scope TEXT NOT NULL, repo TEXT NOT NULL, generation INTEGER NOT NULL, id TEXT NOT NULL,
          source TEXT NOT NULL, target TEXT, relation TEXT NOT NULL, path TEXT NOT NULL, payload TEXT NOT NULL,
          PRIMARY KEY(scope,repo,generation,id));
        CREATE INDEX IF NOT EXISTS ast_edges_in ON edges(scope,repo,generation,target,relation);
        CREATE INDEX IF NOT EXISTS ast_edges_out ON edges(scope,repo,generation,source,relation);
        CREATE TABLE IF NOT EXISTS regions (
          scope TEXT NOT NULL, repo TEXT NOT NULL, generation INTEGER NOT NULL, path TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS parse_cache (cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipts (
          scope TEXT NOT NULL, repo TEXT NOT NULL, principal TEXT NOT NULL, operation TEXT NOT NULL,
          key TEXT NOT NULL, hash TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(scope,repo,principal,operation,key));
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, scope TEXT NOT NULL, repo TEXT NOT NULL, principal TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS labels (
          scope TEXT NOT NULL, repo TEXT NOT NULL, label TEXT NOT NULL, snapshot TEXT NOT NULL,
          generation INTEGER NOT NULL, PRIMARY KEY(scope,repo,label));
        ''')
        self.db.execute('INSERT OR IGNORE INTO ast_meta VALUES(?,?)', ('cursor-secret', secrets.token_hex(32)))
        self.db.commit()
        self.cursor_secret = bytes.fromhex(self.db.execute('SELECT value FROM ast_meta WHERE key=?', ('cursor-secret',)).fetchone()[0])

    def close(self):
        with self.lock:
            self.db.close()
            for registration in self.repos.values():
                if registration.get('_root_fd') is not None:
                    os.close(registration['_root_fd'])
                    registration['_root_fd'] = None
                if registration.get('_root_handle') is not None:
                    from .windows import close
                    close(registration['_root_handle'])
                    registration['_root_handle'] = None

    def _context(self, body, principal, capability, allowed, required=()):
        fields(body, COMMON | set(allowed), COMMON - {'extensions'} | set(required))
        if body.get('extensions') not in (None, {}):
            raise APIError(400, 'unknown_field')
        key = (scope_key(body['scope']), text(body['repoId']))
        if self.authorize_callback:
            accepted = self.authorize_callback(principal, body['scope'], body['repoId'], capability)
            if accepted is False:
                raise APIError(403, 'forbidden')
        else:
            from memory_service.security import Credentials
            grant = Credentials.grant(principal or {}, body['scope'], capability)
            if body['repoId'] not in grant.get('repoIds', []):
                raise APIError(404, 'resource_unavailable')
        registration = self.repos.get(key)
        if registration is None:
            raise APIError(404, 'resource_unavailable')
        if self.authorize_callback is None and registration['subjectId'] not in grant.get('subjectIds', []):
            raise APIError(404, 'resource_unavailable')
        return canonical(body['scope']), body['repoId'], registration

    def _visible(self, scope, ref):
        if self.source_visible is None:
            raise APIError(503, 'safety_fence_unavailable')
        try:
            result = self.source_visible(scope, ref)
        except APIError:
            raise
        except Exception as exc:
            raise APIError(503, 'safety_fence_unavailable') from exc
        if type(result) is not bool:
            raise APIError(503, 'safety_fence_unavailable')
        return result

    @staticmethod
    def _principal(principal):
        return text((principal or {}).get('principalId', 'trusted-host'))

    def _receipt(self, scope, repo, principal, operation, body):
        key = text(body.get('idempotencyKey'), 256)
        row = self.db.execute('SELECT hash,result FROM receipts WHERE scope=? AND repo=? AND principal=? AND operation=? AND key=?',
                              (scope, repo, self._principal(principal), operation, key)).fetchone()
        if row:
            if row['hash'] != digest(body):
                raise APIError(409, 'idempotency_key_reused')
            return json.loads(row['result'])
        return None

    def _save_receipt(self, scope, repo, principal, operation, body, result):
        self.db.execute('INSERT INTO receipts VALUES(?,?,?,?,?,?,?)',
                        (scope, repo, self._principal(principal), operation, body['idempotencyKey'], digest(body), canonical(result)))

    @staticmethod
    def _validate_relative(path):
        text(path, 4096)
        pure = PurePosixPath(path)
        if pure.is_absolute() or '..' in pure.parts or '\\' in path or ':' in path or not pure.parts:
            raise APIError(400, 'invalid_request')
        return pure

    def _freeze_files(self, scope, repo, registration):
        if os.name == 'nt' and registration.get('_root_handle') is not None:
            return self._freeze_windows(scope, repo, registration)
        if os.name != 'posix' or registration.get('_root_fd') is None:
            raise APIError(503, 'ast_unavailable')
        limits = registration.get('limits', {})
        max_files = min(integer(limits.get('maxFiles', 2000), 1), 20000)
        max_bytes = min(integer(limits.get('maxFileBytes', 1048576), 1), 4194304)
        max_total = min(integer(limits.get('maxTotalBytes', 16777216), 1), 134217728)
        ignores = IGNORE | set(registration.get('ignoreDirectories', []))
        result, directories, total = [], [], 0
        from .ignore import GitIgnore, MAX_IGNORE_BYTES
        policy, policy_files = GitIgnore(), []
        # All directory traversal and file opens are anchored to a trusted dirfd.
        # O_NOFOLLOW prevents symlink replacement at every component; mount
        # boundaries are rejected using device identity.
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        with contextlib.ExitStack() as stack:
            rootfd = os.dup(registration['_root_fd'])
            stack.callback(os.close, rootfd)
            device = os.fstat(rootfd).st_dev
            def scan(fd, prefix=''):
                nonlocal total
                if len(directories) >= 4000 or prefix.count('/') > 64:
                    raise APIError(413, 'request_too_large')
                info = os.fstat(fd)
                directories.append((prefix, (info.st_ino, info.st_dev, info.st_mtime_ns, info.st_ctime_ns)))
                names = sorted(os.listdir(fd))
                if '.gitignore' in names:
                    policyfd = os.open('.gitignore', flags, dir_fd=fd)
                    try:
                        before = os.fstat(policyfd)
                        if not stat.S_ISREG(before.st_mode) or before.st_dev != device:
                            raise APIError(422, 'unsafe_repository_path')
                        with os.fdopen(os.dup(policyfd), 'rb') as handle:
                            policy.add(prefix.rstrip('/'), handle.read(MAX_IGNORE_BYTES + 1))
                        after = os.fstat(policyfd)
                        signature = [after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns]
                        if signature != [before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns]:
                            raise APIError(409, 'snapshot_unstable')
                        policy_files.append((prefix + '.gitignore', b'', {'statIdentity': signature}))
                    finally:
                        os.close(policyfd)
                for name in names:
                    if name in ignores or name.startswith('.env') or name.endswith(('.pem', '.key')):
                        continue
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    path = prefix + name
                    if name == '.gitignore' or policy.ignored(path, directory=stat.S_ISDIR(info.st_mode)):
                        continue
                    if stat.S_ISLNK(info.st_mode):
                        raise APIError(422, 'unsafe_repository_path')
                    if info.st_dev != device:
                        raise APIError(422, 'unsafe_repository_path')
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
                        try:
                            if os.fstat(child).st_dev != device:
                                raise APIError(422, 'unsafe_repository_path')
                            scan(child, path + '/')
                        finally:
                            os.close(child)
                    elif name.endswith(EXTENSIONS):
                        if not stat.S_ISREG(info.st_mode):
                            raise APIError(422, 'unsafe_repository_path')
                        if len(result) >= max_files or info.st_size > max_bytes:
                            raise APIError(413, 'request_too_large')
                        filefd = os.open(name, flags, dir_fd=fd)
                        try:
                            before = os.fstat(filefd)
                            if not stat.S_ISREG(before.st_mode) or before.st_dev != device:
                                raise APIError(422, 'unsafe_repository_path')
                            with os.fdopen(os.dup(filefd), 'rb') as handle:
                                raw = handle.read(max_bytes + 1)
                            after = os.fstat(filefd)
                        finally:
                            os.close(filefd)
                        if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                            raise APIError(409, 'snapshot_unstable')
                        total += len(raw)
                        if len(raw) > max_bytes or total > max_total:
                            raise APIError(413, 'request_too_large')
                        if re.search(rb'(?m)^-----BEGIN [A-Z ]*PRIVATE KEY-----', raw):
                            raise APIError(422, 'sensitive_source_file')
                        rawhash = hashlib.sha256(raw).hexdigest()
                        ref = {'subjectId': registration['subjectId'], 'sourceId': 'ast:' + repo + ':' + hashed(repo, path, rawhash)}
                        if self.register_sources is not None:
                            self.register_sources(json.loads(scope), [{'sourceRef': ref, 'repoId': repo,
                                'path': path, 'rawBlobHash': rawhash, 'kind': 'ast_source'}])
                        if not self._visible(json.loads(scope), ref):
                            raise APIError(409, 'source_revoked')
                        metadata = {'fileId': 'file_' + hashed(repo, path), 'path': path, 'rawBlobHash': rawhash, 'sourceRef': ref,
                                    'size': len(raw), 'statIdentity': [after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns]}
                        try:
                            import tokenize
                            encoding = tokenize.detect_encoding(io.BytesIO(raw).readline)[0]
                            parseblob = raw.decode(encoding).encode('utf-8')
                            metadata.update(encoding=encoding, parseBlobHash=hashlib.sha256(parseblob).hexdigest())
                        except (SyntaxError, UnicodeError):
                            metadata.update(encoding=None, parseBlobHash=None)
                        result.append((path, raw, metadata))
            scan(rootfd)
            # Reconcile every file, independent of changedFiles hints/watchers.
            for path, raw, metadata in result + policy_files:
                parentfd = os.dup(rootfd)
                try:
                    parts = path.split('/')
                    for part in parts[:-1]:
                        child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parentfd)
                        os.close(parentfd)
                        parentfd = child
                    current = os.stat(parts[-1], dir_fd=parentfd, follow_symlinks=False)
                    if [current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns] != metadata['statIdentity'] or not stat.S_ISREG(current.st_mode):
                        raise APIError(409, 'snapshot_unstable')
                finally:
                    os.close(parentfd)
                metadata.pop('statIdentity')
            # Added/deleted directory entries are not present in the first file
            # list, so reconcile directory identities and change clocks too.
            for prefix, identity in directories:
                directoryfd = os.dup(rootfd)
                try:
                    for part in prefix.rstrip('/').split('/') if prefix else []:
                        child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directoryfd)
                        os.close(directoryfd)
                        directoryfd = child
                    current = os.fstat(directoryfd)
                    if (current.st_ino, current.st_dev, current.st_mtime_ns, current.st_ctime_ns) != identity:
                        raise APIError(409, 'snapshot_unstable')
                finally:
                    os.close(directoryfd)
        return result

    def _freeze_windows(self, scope, repo, registration):
        from .windows import capture
        limits = registration.get('limits', {})
        captured = capture(registration['_root_handle'], IGNORE | set(registration.get('ignoreDirectories', [])),
            min(integer(limits.get('maxFiles', 2000), 1), 20000),
            min(integer(limits.get('maxFileBytes', 1048576), 1), 4194304),
            min(integer(limits.get('maxTotalBytes', 16777216), 1), 134217728))
        return self._captured_records(scope, repo, registration, captured)

    def _captured_records(self, scope, repo, registration, captured):
        result = []
        for path, raw in captured:
            if re.search(rb'(?m)^-----BEGIN [A-Z ]*PRIVATE KEY-----', raw):
                raise APIError(422, 'sensitive_source_file')
            rawhash = hashlib.sha256(raw).hexdigest()
            ref = {'subjectId': registration['subjectId'], 'sourceId': 'ast:' + repo + ':' + hashed(repo, path, rawhash)}
            if self.register_sources is not None:
                self.register_sources(json.loads(scope), [{'sourceRef': ref, 'repoId': repo,
                    'path': path, 'rawBlobHash': rawhash, 'kind': 'ast_source'}])
            if not self._visible(json.loads(scope), ref):
                raise APIError(409, 'source_revoked')
            metadata = {'fileId': 'file_' + hashed(repo, path), 'path': path, 'rawBlobHash': rawhash,
                        'sourceRef': ref, 'size': len(raw)}
            try:
                import tokenize
                encoding = tokenize.detect_encoding(io.BytesIO(raw).readline)[0]
                parseblob = raw.decode(encoding).encode('utf-8')
                metadata.update(encoding=encoding, parseBlobHash=hashlib.sha256(parseblob).hexdigest())
            except (SyntaxError, UnicodeError):
                metadata.update(encoding=None, parseBlobHash=None)
            result.append((path, raw, metadata))
        return result

    def _freeze(self, scope, repo, registration, revision=None):
        commit = None
        if revision not in (None, 'worktree'):
            from .git import capture_revision
            captured, commit = capture_revision(registration, revision, IGNORE | set(registration.get('ignoreDirectories', [])))
            files = self._captured_records(scope, repo, registration, captured)
        else:
            files = self._freeze_files(scope, repo, registration)
        manifest = [{'path': path, 'rawBlobHash': meta['rawBlobHash'], 'sourceRef': meta['sourceRef']} for path, raw, meta in files]
        snapshot = 'snap_' + uuid.uuid4().hex
        metadata = {'snapshotId': snapshot, 'repoId': repo, 'manifestHash': digest(manifest),
                    'indexStatus': 'pending', 'captureStrategy': 'validated-worktree-interval',
                    'atomicWorktreeInstant': False, 'initialParser': self.adapter.grammar_version,
                    'initialResolver': self.adapter.resolver_version}
        if commit:
            metadata.update(captureStrategy='immutable-git-objects', gitRevision=commit, atomicWorktreeInstant=False)
        self.db.execute('INSERT INTO snapshots VALUES(?,?,?,?,?,?)', (scope, repo, snapshot, time.time(), canonical(manifest), canonical(metadata)))
        for path, raw, meta in files:
            self.db.execute('INSERT INTO files VALUES(?,?,?,?,?,?)', (scope, repo, snapshot, path, raw, canonical(meta)))
        return metadata

    def _snapshot(self, scope, repo, snapshot):
        text(snapshot)
        row = self.db.execute('SELECT * FROM snapshots WHERE scope=? AND repo=? AND id=?', (scope, repo, snapshot)).fetchone()
        if row is None:
            raise APIError(410, 'snapshot_unavailable')
        return row

    def _files(self, scope, repo, snapshot):
        self._snapshot(scope, repo, snapshot)
        return {r['path']: (bytes(r['blob']), {**json.loads(r['metadata']), 'scope': json.loads(scope)}) for r in self.db.execute(
            'SELECT * FROM files WHERE scope=? AND repo=? AND snapshot=? ORDER BY path', (scope, repo, snapshot))}

    def _selected(self, scope, repo, body, prefix=''):
        generation = body.get(prefix + 'IndexGeneration' if prefix else 'indexGeneration')
        snapshot = body.get(prefix + 'SnapshotId' if prefix else 'snapshotId')
        if generation is None:
            row = self.db.execute('SELECT * FROM generations WHERE scope=? AND repo=? ORDER BY generation DESC LIMIT 1', (scope, repo)).fetchone()
        else:
            integer(generation, 1)
            row = self.db.execute('SELECT * FROM generations WHERE scope=? AND repo=? AND generation=?', (scope, repo, generation)).fetchone()
        if row is None:
            raise APIError(503, 'ast_unavailable')
        if snapshot is not None and snapshot not in ('latest', row['snapshot']):
            raise APIError(410, 'snapshot_unavailable')
        metadata = json.loads(row['metadata'])
        return row['generation'], row['snapshot'], metadata

    def _view(self, scope, repo, generation, snapshot):
        files = self._files(scope, repo, snapshot)
        visible = {path: meta for path, (blob, meta) in files.items() if not meta.get('purged') and self._visible(json.loads(scope), meta['sourceRef'])}
        rows = self.db.execute('SELECT payload FROM symbols WHERE scope=? AND repo=? AND generation=?', (scope, repo, generation))
        symbols = {s['symbolId']: s for r in rows if (s := json.loads(r[0]))['path'] in visible}
        rows = self.db.execute('SELECT payload FROM edges WHERE scope=? AND repo=? AND generation=?', (scope, repo, generation))
        edges = []
        for row in rows:
            edge = json.loads(row[0])
            if edge['path'] not in visible or edge['fromSymbolId'] not in symbols:
                continue
            if edge.get('toSymbolId') and edge['toSymbolId'] not in symbols:
                continue
            if any(s not in symbols for s in edge.get('targetCandidates', [])):
                continue
            edges.append(edge)
        return files, visible, symbols, edges

    def _evidence(self, repo, generation, snapshot, meta, span, ident):
        # A later adapter upgrade must never relabel an older published result.
        row = self.db.execute('SELECT metadata FROM generations WHERE scope=? AND repo=? AND generation=? AND snapshot=?',
                              (canonical(meta['scope']), repo, generation, snapshot)).fetchone()
        versions = json.loads(row[0]) if row else {}
        return {'evidenceId': 'ast_e_' + hashed(repo, snapshot, generation, ident), 'kind': 'ast_observation',
                'repoId': repo, 'snapshotId': snapshot, 'indexGeneration': generation,
                'sourceRef': meta['sourceRef'], 'fileId': meta['fileId'], 'path': meta['path'],
                'range': span, 'rawBlobHash': meta['rawBlobHash'],
                'parseBlobHash': meta.get('parseBlobHash'),
                'grammarVersion': versions.get('grammarVersion', self.adapter.grammar_version),
                'resolverVersion': versions.get('resolverVersion', self.adapter.resolver_version)}

    def _decorate_edge(self, edge, repo, generation, snapshot, visible):
        return {k: v for k, v in edge.items() if k not in ('scopeId', 'targetName')} | {
            'evidence': self._evidence(repo, generation, snapshot, visible[edge['path']], edge['range'], edge['edgeId'])}

    @staticmethod
    def _versions(repo, generation, snapshot, metadata):
        return {'repoId': repo, 'indexGeneration': generation, 'snapshotId': snapshot,
                'grammarVersion': metadata['grammarVersion'], 'resolverVersion': metadata['resolverVersion']}

    @staticmethod
    def _coverage(visible, edges, metadata):
        unknown = [e for e in edges if e['resolution'] != 'resolved']
        reasons = sorted({e.get('diagnostic', 'unresolved') for e in unknown})
        partial = bool(metadata.get('partialLanguages'))
        if partial:
            reasons.append('partial_js_ts_semantics')
        # This resolver describes static lexical coverage, never full runtime semantics.
        return {'filesIndexed': len(visible), 'filesEligible': len(visible), 'unresolvedReferences': len(unknown),
                'resolutionComplete': not unknown and not partial, 'scope': 'authorized-indexed-source-files',
                'reasons': reasons, 'exhaustiveWithinDeclaredScope': not unknown and not partial,
                'excludedRuntimeSemantics': ['reflection', 'monkey-patching', 'external-callers', 'instance-dispatch']}

    def _page(self, values, body, principal, fingerprint, limit=100):
        size = integer(body.get('limit', limit), 1, 1000)
        query = {k: v for k, v in body.items() if k != 'cursor'}
        context = digest([query, principal, fingerprint])
        start = 0
        cursor = body.get('cursor')
        if cursor is not None:
            try:
                encoded, signature = cursor.split('.')
                if not hmac.compare_digest(signature, hmac.new(self.cursor_secret, encoded.encode(), hashlib.sha256).hexdigest()):
                    raise ValueError()
                payload = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
                if payload['context'] != context or payload['expires'] < time.time():
                    raise ValueError()
                start = integer(payload['offset'])
            except Exception as exc:
                raise APIError(410, 'cursor_expired') from exc
        end = start + size
        next_cursor = None
        if end < len(values):
            payload = canonical({'context': context, 'offset': end, 'expires': time.time() + 300})
            encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip('=')
            next_cursor = encoded + '.' + hmac.new(self.cursor_secret, encoded.encode(), hashlib.sha256).hexdigest()
        return values[start:end], next_cursor

    @synchronized
    def create_snapshot(self, body, principal=None):
        scope, repo, registration = self._context(body, principal, 'ast:snapshot',
            {'mode', 'indexGeneration', 'snapshotId', 'label', 'idempotencyKey', 'revision'}, ('mode', 'idempotencyKey'))
        previous = self._receipt(scope, repo, principal, 'snapshot', body)
        if previous:
            if any(meta.get('purged') or not self._visible(body['scope'], meta['sourceRef'])
                   for _, meta in self._files(scope, repo, previous['snapshotId']).values()):
                raise APIError(410, 'snapshot_unavailable')
            return previous
        with self.db:
            if body['mode'] == 'freeze':
                if 'indexGeneration' in body or 'snapshotId' in body:
                    raise APIError(400, 'invalid_request')
                result = self._freeze(scope, repo, registration, body.get('revision'))
            elif body['mode'] == 'published-generation':
                generation, snapshot, meta = self._selected(scope, repo, body)
                result = self._versions(repo, generation, snapshot, meta)
                if body.get('label'):
                    label = text(body['label'], 128)
                    existing = self.db.execute('SELECT * FROM labels WHERE scope=? AND repo=? AND label=?', (scope, repo, label)).fetchone()
                    if existing and (existing['snapshot'], existing['generation']) != (snapshot, generation):
                        raise APIError(409, 'snapshot_label_conflict')
                    self.db.execute('INSERT OR IGNORE INTO labels VALUES(?,?,?,?,?)', (scope, repo, label, snapshot, generation))
            else:
                raise APIError(400, 'invalid_request')
            self._save_receipt(scope, repo, principal, 'snapshot', body, result)
        return result

    @synchronized
    def index(self, body, principal=None):
        scope, repo, registration = self._context(body, principal, 'ast:index',
            {'snapshotId', 'revision', 'mode', 'changedFiles', 'expectedIndexGeneration', 'idempotencyKey'},
            ('expectedIndexGeneration', 'idempotencyKey'))
        previous = self._receipt(scope, repo, principal, 'index', body)
        if previous:
            generation, snapshot, meta = self._selected(scope, repo, previous)
            return self._index_result(scope, repo, generation, snapshot, meta)
        if body.get('mode', 'incremental') not in ('incremental', 'full') or 'snapshotId' in body and 'revision' in body:
            raise APIError(400, 'invalid_request')
        for path in body.get('changedFiles', []):
            self._validate_relative(path)
        current = self.db.execute('SELECT COALESCE(MAX(generation),0) FROM generations WHERE scope=? AND repo=?', (scope, repo)).fetchone()[0]
        if integer(body['expectedIndexGeneration']) != current:
            raise APIError(409, 'index_generation_conflict', {'currentIndexGeneration': current})
        jobid = 'ast_job_' + uuid.uuid4().hex
        started = time.monotonic()
        try:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                # Recheck under the SQLite publication write lock, including other processes.
                locked = self.db.execute('SELECT COALESCE(MAX(generation),0) FROM generations WHERE scope=? AND repo=?', (scope, repo)).fetchone()[0]
                if locked != current:
                    raise APIError(409, 'index_generation_conflict')
                snapshot = body.get('snapshotId') or self._freeze(scope, repo, registration, body.get('revision'))['snapshotId']
                files = self._files(scope, repo, snapshot)
                parsed, parsed_count, reused, total_nodes = {}, 0, 0, 0
                for path, (raw, meta) in files.items():
                    if meta.get('purged') or not self._visible(body['scope'], meta['sourceRef']):
                        raise APIError(409, 'source_revoked')
                    cache_key = digest([path, meta['rawBlobHash'], self.adapter.grammar_version, self.adapter.resolver_version])
                    cached = self.db.execute('SELECT payload FROM parse_cache WHERE cache_key=?', (cache_key,)).fetchone() if body.get('mode') != 'full' else None
                    if cached:
                        parsed[path] = json.loads(cached[0])
                        reused += 1
                    else:
                        try:
                            parsed[path] = self.adapter.extract(raw, path, max_nodes=registration.get('limits', {}).get('maxNodesPerFile', 100000))
                        except (SyntaxError, UnicodeError, ValueError, RecursionError) as exc:
                            raise APIError(422, 'ast_parse_failed', {'indexStale': True, 'currentIndexGeneration': current}) from exc
                        self.db.execute('INSERT OR REPLACE INTO parse_cache VALUES(?,?)', (cache_key, canonical(parsed[path])))
                        parsed_count += 1
                    total_nodes += parsed[path]['nodeCount']
                    if total_nodes > min(registration.get('limits', {}).get('maxTotalNodes', 1000000), 5000000):
                        raise APIError(429, 'budget_exhausted')
                    if time.monotonic() - started > min(registration.get('limits', {}).get('maxIndexSeconds', 30), 120):
                        raise APIError(429, 'budget_exhausted')
                total_nodes = sum(f['nodeCount'] for f in parsed.values())
                if total_nodes > min(registration.get('limits', {}).get('maxTotalNodes', 1000000), 5000000):
                    raise APIError(429, 'budget_exhausted')
                symbols, edges = resolve_files(parsed)
                if len(edges) > min(registration.get('limits', {}).get('maxEdges', 1000000), 5000000):
                    raise APIError(429, 'budget_exhausted')
                if current:
                    prior_snapshot = self.db.execute('SELECT snapshot FROM generations WHERE scope=? AND repo=? AND generation=?',
                                                     (scope, repo, current)).fetchone()[0]
                    _, _, prior_symbols, _ = self._view(scope, repo, current, prior_snapshot)
                    self._lineage(symbols, edges, prior_symbols)
                generation = current + 1
                metadata = {'grammarVersion': self.adapter.grammar_version, 'resolverVersion': self.adapter.resolver_version,
                            'filesParsed': parsed_count, 'filesReused': reused,
                            'elapsedMs': round((time.monotonic() - started) * 1000, 3), 'jobId': jobid,
                            'parseComplete': not any(f.get('partial') for f in parsed.values()), 'published': True,
                            'totalNodes': total_nodes, 'partialLanguages': sorted({f.get('language', '') for f in parsed.values() if f.get('partial')})}
                for path, (raw, filemeta) in files.items():
                    if not self._visible(body['scope'], filemeta['sourceRef']):
                        raise APIError(409, 'source_revoked')
                self.db.execute('INSERT INTO generations VALUES(?,?,?,?,?)', (scope, repo, generation, snapshot, canonical(metadata)))
                for symbol in symbols:
                    symbol['symbolVersionId'] = 'symver_' + hashed(snapshot, generation, symbol['symbolId'])
                    self.db.execute('INSERT INTO symbols VALUES(?,?,?,?,?,?)', (scope, repo, generation, symbol['symbolId'], symbol['path'], canonical(symbol)))
                for edge in edges:
                    self.db.execute('INSERT INTO edges VALUES(?,?,?,?,?,?,?,?,?)', (scope, repo, generation, edge['edgeId'], edge['fromSymbolId'], edge.get('toSymbolId'), edge['relation'], edge['path'], canonical(edge)))
                for path, file in parsed.items():
                    for region in file['regions']:
                        self.db.execute('INSERT INTO regions VALUES(?,?,?,?,?)', (scope, repo, generation, path, canonical(region)))
                receipt = self._versions(repo, generation, snapshot, metadata)
                self._save_receipt(scope, repo, principal, 'index', body, receipt)
                job = {'jobId': jobid, 'status': 'succeeded', 'result': receipt}
                self.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)', (jobid, scope, repo, self._principal(principal), canonical(job)))
            return self._index_result(scope, repo, generation, snapshot, metadata)
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _lineage(symbols, edges, prior):
        """Conservative unique move/rename matching; duplicates stay explicit."""
        present = {s['symbolId'] for s in symbols}
        removed = [s for sid, s in prior.items() if sid not in present and s['kind'] in ('function', 'async_function')]
        added = [s for s in symbols if s['symbolId'] not in prior and s['kind'] in ('function', 'async_function')]
        def compatible(old, new):
            return (old['kind'] == new['kind'] and old.get('signatureDigest') == new.get('signatureDigest')
                    and old.get('implementationDigest') == new.get('implementationDigest')
                    and (old['path'] == new['path'] or old['name'] == new['name']))
        mapping = {}
        for new in added:
            candidates = [old for old in removed if compatible(old, new)]
            reverse = [n for n in added if candidates and compatible(candidates[0], n)]
            if len(candidates) == 1 and len(reverse) == 1:
                mapping[new['symbolId']] = candidates[0]['symbolId']
                new['lineageState'] = 'unique_structural_match'
            elif candidates:
                new['possiblePredecessors'] = [old['symbolId'] for old in candidates]
                new['lineageState'] = 'ambiguous'
        for symbol in symbols:
            symbol['symbolId'] = mapping.get(symbol['symbolId'], symbol['symbolId'])
            symbol['lexicalScopeId'] = mapping.get(symbol['lexicalScopeId'], symbol['lexicalScopeId'])
        for edge in edges:
            for key in ('fromSymbolId', 'toSymbolId', 'scopeId'):
                if key in edge:
                    edge[key] = mapping.get(edge[key], edge[key])
            edge['targetCandidates'] = [mapping.get(sid, sid) for sid in edge.get('targetCandidates', [])]

    def _index_result(self, scope, repo, generation, snapshot, meta):
        files, visible, symbols, edges = self._view(scope, repo, generation, snapshot)
        coverage = self._coverage(visible, edges, meta)
        return {**self._versions(repo, generation, snapshot, meta), 'indexStale': False,
                'status': 'complete' if coverage['resolutionComplete'] else 'partial',
                'coverageDetails': coverage, 'jobId': meta.get('jobId'),
                **({'filesParsed': meta['filesParsed'], 'filesReused': meta['filesReused']} if len(visible) == len(files) else {}),
                'elapsedMs': meta['elapsedMs'], 'capabilities': self.adapter.describe_capabilities()}

    @staticmethod
    def _targets(body, symbols):
        if body.get('symbolId'):
            candidate = symbols.get(body['symbolId'])
            return [candidate] if candidate else []
        if body.get('qualifiedName'):
            return [s for s in symbols.values() if s['qualifiedName'] == body['qualifiedName'] or s['name'] == body['qualifiedName']]
        if body.get('fileId') and isinstance(body.get('position'), dict):
            position = body['position']
            integer(position.get('byteOffset'))
            matches = [s for s in symbols.values() if s.get('fileId') == body['fileId'] and s['range']['startByte'] <= position['byteOffset'] < s['range']['endByte']]
            return sorted(matches, key=lambda s: s['range']['endByte'] - s['range']['startByte'])[:1]
        raise APIError(400, 'invalid_selector')

    @synchronized
    def query_refs(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read',
            {'snapshotId', 'indexGeneration', 'symbolId', 'qualifiedName', 'fileId', 'position', 'relations', 'direction', 'includePossible', 'limit', 'cursor'})
        generation, snapshot, meta = self._selected(scope, repo, body)
        files, visible, symbols, edges = self._view(scope, repo, generation, snapshot)
        for symbol in symbols.values():
            symbol['fileId'] = visible[symbol['path']]['fileId']
        targets = self._targets(body, symbols)
        targetstatus = 'not_found' if not targets else 'ambiguous' if len(targets) > 1 else 'resolved'
        relations = body.get('relations', ['calls', 'reads', 'writes', 'imports'])
        strings(relations, maximum=len(RELATIONS))
        if set(relations) - RELATIONS or body.get('direction', 'incoming') not in ('incoming', 'outgoing', 'both'):
            raise APIError(400, 'invalid_request')
        if type(body.get('includePossible', False)) is not bool:
            raise APIError(400, 'invalid_request')
        selected, unknown = [], []
        ids = {s['symbolId'] for s in targets}
        direction = body.get('direction', 'incoming')
        for edge in edges:
            if edge['relation'] not in relations:
                continue
            matches = (direction != 'outgoing' and edge.get('toSymbolId') in ids) or (direction != 'incoming' and edge['fromSymbolId'] in ids)
            if matches and targetstatus == 'resolved':
                selected.append(self._decorate_edge(edge, repo, generation, snapshot, visible))
            elif edge['resolution'] != 'resolved':
                unknown.append(self._decorate_edge(edge, repo, generation, snapshot, visible))
                if body.get('includePossible') and set(edge.get('targetCandidates', [])) & ids:
                    selected.append(unknown[-1])
        selected.sort(key=lambda e: (e['path'], e['range']['startByte'], e['relation']))
        selected, cursor = self._page(selected, body, principal, sorted((p, m['sourceRef']) for p, m in visible.items()))
        coverage = self._coverage(visible, edges, meta)
        return {**self._versions(repo, generation, snapshot, meta), 'targetStatus': targetstatus,
                'status': 'complete' if coverage['resolutionComplete'] else 'partial',
                'coverageDetails': coverage, 'edges': selected, 'unresolved': unknown[:100],
                'candidates': [{'symbolId': s['symbolId'], 'qualifiedName': s['qualifiedName'], 'kind': s['kind']} for s in targets] if len(targets) > 1 else [],
                'truncated': bool(cursor) or len(unknown) > 100, 'nextCursor': cursor}

    @synchronized
    def impact(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read',
            {'baseSnapshotId', 'baseIndexGeneration', 'targetSnapshotId', 'targetIndexGeneration', 'symbolId',
             'qualifiedName', 'proposedSignature', 'maxDepth', 'maxNodes', 'maxMs'},
            ('baseSnapshotId', 'baseIndexGeneration'))
        generation, snapshot, meta = self._selected(scope, repo, body, 'base')
        files, visible, symbols, edges = self._view(scope, repo, generation, snapshot)
        targets = self._targets(body, symbols)
        if len(targets) > 1:
            raise APIError(422, 'ambiguous_symbol')
        if not targets:
            raise APIError(404, 'resource_unavailable')
        if ('proposedSignature' in body) == ('targetSnapshotId' in body):
            raise APIError(400, 'invalid_request')
        target = targets[0]
        proposed = body.get('proposedSignature')
        semantic_signature_change = False
        result_versions = {'baseSnapshotId': snapshot, 'baseIndexGeneration': generation}
        if proposed is None:
            target_gen, target_snap, target_meta = self._selected(scope, repo, body, 'target')
            _, _, target_symbols, _ = self._view(scope, repo, target_gen, target_snap)
            corresponding = target_symbols.get(target['symbolId'])
            proposed = corresponding.get('signature') if corresponding else None
            semantic_signature_change = bool(corresponding and corresponding.get('signatureDigest') != target.get('signatureDigest'))
            result_versions.update(targetSnapshotId=target_snap, targetIndexGeneration=target_gen)
        if proposed is not None:
            fields(proposed, ('parameters',), ('parameters',))
            if not isinstance(proposed['parameters'], list) or len(proposed['parameters']) > 200:
                raise APIError(400, 'invalid_request')
            names = set()
            parameters = []
            kinds = {'positional_only': inspect.Parameter.POSITIONAL_ONLY,
                     'positional_or_keyword': inspect.Parameter.POSITIONAL_OR_KEYWORD,
                     'keyword_only': inspect.Parameter.KEYWORD_ONLY,
                     'var_positional': inspect.Parameter.VAR_POSITIONAL,
                     'var_keyword': inspect.Parameter.VAR_KEYWORD}
            for parameter in proposed['parameters']:
                fields(parameter, ('name', 'kind', 'required'), ('name', 'kind', 'required'))
                name = text(parameter['name'])
                if not name.isidentifier() or name in names or parameter['kind'] not in ('positional_only', 'positional_or_keyword', 'keyword_only', 'var_positional', 'var_keyword') or type(parameter['required']) is not bool:
                    raise APIError(400, 'invalid_request')
                names.add(name)
                variadic = parameter['kind'] in ('var_positional', 'var_keyword')
                if variadic and parameter['required']:
                    raise APIError(400, 'invalid_request')
                try:
                    parameters.append(inspect.Parameter(name, kinds[parameter['kind']],
                        default=inspect.Parameter.empty if variadic or parameter['required'] else None))
                except ValueError:
                    raise APIError(400, 'invalid_request') from None
            if (sum(p.kind == inspect.Parameter.VAR_POSITIONAL for p in parameters) > 1 or
                    sum(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters) > 1):
                raise APIError(400, 'invalid_request')
            try:
                inspect.Signature(parameters)
            except ValueError:
                raise APIError(400, 'invalid_request') from None
        max_depth = min(integer(body.get('maxDepth', 4), 0, 100), 16)
        max_nodes = min(integer(body.get('maxNodes', 1000), 1, 100000), 10000)
        max_ms = min(integer(body.get('maxMs', 1000), 1, 60000), 5000)
        deadline = time.monotonic() + max_ms / 1000
        incoming = {}
        for edge in edges:
            if edge.get('toSymbolId') and edge['relation'] in ('calls', 'imports', 'aliases', 'reads', 'inherits', 'annotates', 'decorates'):
                incoming.setdefault(edge['toSymbolId'], []).append(edge)
        confirmed, potential, compatible, frontier, seen = [], [], [], [], set()
        depth_reached = 0
        queue = deque([(target['symbolId'], 0)])
        truncated = False
        reasons = set()
        while queue:
            sid, depth = queue.popleft()
            if sid in seen:
                continue
            if len(seen) >= max_nodes or time.monotonic() >= deadline or depth >= max_depth:
                frontier.append({'symbolId': sid, 'depth': depth})
                truncated = True
                reasons.add('maxDepth' if depth >= max_depth else 'maxNodes' if len(seen) >= max_nodes else 'maxMs')
                continue
            seen.add(sid)
            depth_reached = max(depth_reached, depth)
            for edge in incoming.get(sid, []):
                item = self._decorate_edge(edge, repo, generation, snapshot, visible)
                item['depth'] = depth + 1
                if depth == 0 and edge['relation'] == 'calls':
                    issues = signature_issues(edge.get('arguments', {}), proposed) if proposed is not None else ['target_removed_or_unavailable']
                    if issues and edge.get('runtimeResolution') != 'unknown':
                        item['reasons'] = issues
                        confirmed.append(item)
                    elif issues or semantic_signature_change or edge.get('arguments', {}).get('starArgs') or edge.get('arguments', {}).get('starKeywords') or edge.get('runtimeResolution') == 'unknown':
                        item['reasons'] = issues + (['signature_semantics_changed'] if semantic_signature_change else ['dynamic_arguments_or_runtime_target'])
                        potential.append(item)
                    else:
                        item['reasons'] = ['arguments_compatible']
                        compatible.append(item)
                else:
                    item['reasons'] = ['transitive_dependency' if depth else 'non_call_dependency']
                    potential.append(item)
                queue.append((edge['fromSymbolId'], depth + 1))
        unresolved = [self._decorate_edge(e, repo, generation, snapshot, visible) for e in edges if e['resolution'] != 'resolved' and e['relation'] in ('calls', 'imports')]
        coverage = self._coverage(visible, edges, meta)
        return {**self._versions(repo, generation, snapshot, meta), **result_versions,
                'targetStatus': 'resolved', 'status': 'partial' if truncated or unresolved else 'complete',
                'confirmedAffected': confirmed, 'potentiallyAffected': potential, 'unresolved': unresolved[:100],
                'checkedCompatible': compatible, 'visitedCount': len(seen), 'depthReached': depth_reached,
                'truncated': truncated or len(unresolved) > 100, 'truncationReasons': sorted(reasons),
                'frontier': frontier, 'nextCursor': None, 'coverageDetails': coverage,
                'budgets': {'maxDepth': max_depth, 'maxNodes': max_nodes, 'maxMs': max_ms},
                'simulation': 'proposedSignature' in body}

    def _symbol_view(self, symbol, repo, generation, snapshot, files, visible, include_content=False):
        evidence = self._evidence(repo, generation, snapshot, visible[symbol['path']], symbol['range'], symbol['symbolId'])
        result = {k: v for k, v in symbol.items() if not k.endswith('Digest') and k != 'conditional'}
        result.update(evidence=evidence, sourceRef=evidence['sourceRef'],
            contentType='partial_structure' if symbol.get('analysisLevel') == 'partial_syntax' else 'verified_structure')
        if include_content:
            raw = files[symbol['path']][0]
            encoding = __import__('tokenize').detect_encoding(io.BytesIO(raw).readline)[0]
            blob = raw.decode(encoding).encode('utf-8')
            result['content'] = blob[symbol['range']['startByte']:symbol['range']['endByte']].decode('utf-8')
        return result

    @synchronized
    def snapshot_diff(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read',
            {'baseSnapshotId', 'baseIndexGeneration', 'targetSnapshotId', 'targetIndexGeneration', 'granularity', 'limit', 'cursor'},
            ('baseSnapshotId', 'baseIndexGeneration', 'targetSnapshotId', 'targetIndexGeneration'))
        if body.get('granularity', 'symbol') not in ('symbol', 'file', 'region'):
            raise APIError(400, 'invalid_request')
        basegen, basesnap, basemeta = self._selected(scope, repo, body, 'base')
        headgen, headsnap, headmeta = self._selected(scope, repo, body, 'target')
        oldfiles, oldvisible, oldsymbols, oldedges = self._view(scope, repo, basegen, basesnap)
        newfiles, newvisible, newsymbols, newedges = self._view(scope, repo, headgen, headsnap)
        changes = []
        # A hidden side never becomes a readable 'deletion' in the diff.
        hidden_paths = (set(oldfiles) - set(oldvisible)) | (set(newfiles) - set(newvisible))
        oldsymbols = {sid: s for sid, s in oldsymbols.items() if s['path'] not in hidden_paths}
        newsymbols = {sid: s for sid, s in newsymbols.items() if s['path'] not in hidden_paths}
        for sid in sorted(set(oldsymbols) | set(newsymbols)):
            before, after = oldsymbols.get(sid), newsymbols.get(sid)
            if (before or after)['kind'] not in ('function', 'async_function', 'class', 'module'):
                continue
            kinds = []
            if before is None:
                kinds = ['symbol_added']
            elif after is None:
                kinds = ['symbol_removed']
            else:
                if before['path'] != after['path']:
                    kinds.append('moved')
                if before['name'] != after['name']:
                    kinds.append('renamed')
                for key, change in (('signatureDigest', 'declaration_changed'), ('implementationDigest', 'implementation_changed'), ('documentationDigest', 'docstring_changed')):
                    if before.get(key) != after.get(key):
                        kinds.append(change)
            if kinds:
                changes.append({'changes': kinds, 'symbolId': sid,
                                'before': self._symbol_view(before, repo, basegen, basesnap, oldfiles, oldvisible) if before else None,
                                'after': self._symbol_view(after, repo, headgen, headsnap, newfiles, newvisible) if after else None})
        def comments(gen, path, files):
            rows = self.db.execute('SELECT payload FROM regions WHERE scope=? AND repo=? AND generation=? AND path=?', (scope, repo, gen, path))
            raw = files[path][0]
            encoding = __import__('tokenize').detect_encoding(io.BytesIO(raw).readline)[0]
            blob = raw.decode(encoding).encode('utf-8')
            result = []
            for row in rows:
                region = json.loads(row[0])
                if region['tag'] == 'comment':
                    span = region['range']
                    result.append((blob[span['startByte']:span['endByte']].decode('utf-8'), span))
            return result
        for path in sorted((set(oldvisible) | set(newvisible)) - hidden_paths):
            a = comments(basegen, path, oldfiles) if path in oldvisible else []
            b = comments(headgen, path, newfiles) if path in newvisible else []
            if [x[0] for x in a] != [x[0] for x in b]:
                changes.append({'changes': ['comment_changed'], 'path': path,
                    'before': [self._evidence(repo, basegen, basesnap, oldvisible[path], span, ['comment', span]) for _, span in a],
                    'after': [self._evidence(repo, headgen, headsnap, newvisible[path], span, ['comment', span]) for _, span in b]})
            if path in oldvisible and path in newvisible and oldvisible[path]['rawBlobHash'] != newvisible[path]['rawBlobHash'] and not any(c.get('path') == path or (c.get('before') or {}).get('path') == path if isinstance(c.get('before'), dict) else c.get('path') == path for c in changes):
                changes.append({'changes': ['format_or_module_logic_changed'], 'path': path,
                                'before': {'sourceRef': oldvisible[path]['sourceRef']}, 'after': {'sourceRef': newvisible[path]['sourceRef']}})
        def edgekey(e):
            return (e['fromSymbolId'], e.get('toSymbolId'), e['relation'], e.get('diagnostic'))
        oldkeys, newkeys = {edgekey(e): e for e in oldedges if e['path'] not in hidden_paths}, {edgekey(e): e for e in newedges if e['path'] not in hidden_paths}
        for key in sorted(oldkeys.keys() ^ newkeys.keys(), key=str):
            before, after = oldkeys.get(key), newkeys.get(key)
            changes.append({'changes': ['dependency_added' if after else 'dependency_removed'],
                'before': self._decorate_edge(before, repo, basegen, basesnap, oldvisible) if before else None,
                'after': self._decorate_edge(after, repo, headgen, headsnap, newvisible) if after else None})
        fingerprint = sorted((p, m['sourceRef']) for p, m in oldvisible.items()) + sorted((p, m['sourceRef']) for p, m in newvisible.items())
        changes, cursor = self._page(changes, body, principal, fingerprint)
        return {'repoId': repo, 'baseSnapshotId': basesnap, 'baseIndexGeneration': basegen,
                'targetSnapshotId': headsnap, 'targetIndexGeneration': headgen,
                'grammarVersion': headmeta['grammarVersion'], 'resolverVersion': headmeta['resolverVersion'],
                'resolverComparable': basemeta['resolverVersion'] == headmeta['resolverVersion'],
                'changes': changes, 'status': 'partial' if hidden_paths else 'complete',
                'coverageGap': bool(hidden_paths), 'truncated': bool(cursor), 'nextCursor': cursor}

    @synchronized
    def code_query(self, body, principal=None, *, vector_candidates=None):
        scope, repo, _ = self._context(body, principal, 'ast:read',
            {'snapshotId', 'indexGeneration', 'symbolIds', 'qualifiedName', 'paths', 'relation', 'direction',
             'query', 'limit', 'cursor', 'structuralPolicy', 'tags'})
        if body.get('structuralPolicy', 'required') not in ('required', 'preferred'):
            raise APIError(400, 'invalid_request')
        generation, snapshot, meta = self._selected(scope, repo, body)
        files, visible, symbols, edges = self._view(scope, repo, generation, snapshot)
        ids = body.get('symbolIds')
        if ids is not None:
            strings(ids, maximum=128)
        paths = body.get('paths')
        if paths is not None:
            strings(paths, maximum=128)
            for path in paths:
                self._validate_relative(path)
        relation = body.get('relation')
        if relation is not None:
            if relation not in RELATIONS or not ids:
                raise APIError(400, 'invalid_request')
            direction = body.get('direction', 'incoming')
            if direction not in ('incoming', 'outgoing', 'both'):
                raise APIError(400, 'invalid_request')
            selected_ids = set()
            for edge in edges:
                if edge['relation'] != relation or edge['resolution'] != 'resolved':
                    continue
                if direction != 'outgoing' and edge.get('toSymbolId') in ids:
                    selected_ids.add(edge['fromSymbolId'])
                if direction != 'incoming' and edge['fromSymbolId'] in ids and edge.get('toSymbolId'):
                    selected_ids.add(edge['toSymbolId'])
        else:
            selected_ids = set(ids) if ids else set(symbols)
        query = body.get('query', '')
        if not isinstance(query, str) or len(query) > 4000:
            raise APIError(400, 'invalid_request')
        candidates = [s for sid, s in symbols.items() if sid in selected_ids
                      and (not paths or s['path'] in paths)
                      and (not body.get('qualifiedName') or s['qualifiedName'] == body['qualifiedName'] or s['name'] == body['qualifiedName'])
                      and s['kind'] in ('function', 'async_function', 'class', 'module')]
        # Vector scores can rank the structural set only; wrong versions are ignored.
        scores = {}
        for candidate in vector_candidates or []:
            if candidate.get('repoId') == repo and candidate.get('snapshotId') == snapshot and candidate.get('indexGeneration') == generation and candidate.get('scope') == body['scope'] and candidate.get('symbolId') in selected_ids:
                score = candidate.get('score', 0)
                if type(score) in (int, float) and __import__('math').isfinite(score):
                    scores[candidate['symbolId']] = float(score)
        terms = query.lower().split()
        candidates.sort(key=lambda s: (-scores.get(s['symbolId'], 0), -sum(t in s['qualifiedName'].lower() for t in terms), s['path'], s['range']['startByte']))
        candidates, cursor = self._page(candidates, body, principal, sorted((p, m['sourceRef']) for p, m in visible.items()), 24)
        items = [self._symbol_view(s, repo, generation, snapshot, files, visible, True) for s in candidates]
        if body.get('tags') is not None:
            strings(body['tags'], maximum=6)
            if set(body['tags']) - {'comment', 'docstring', 'declaration', 'definition_time_logic', 'annotation', 'implementation'}:
                raise APIError(400, 'invalid_request')
            for item in items:
                item.pop('content', None)
                item['regions'] = self._regions(scope, repo, generation, snapshot, item, files, visible, body['tags'])
        coverage = self._coverage(visible, edges, meta)
        return {**self._versions(repo, generation, snapshot, meta), 'items': items,
                'degraded': False, 'coverageDetails': coverage, 'vectorCoverage': 'provided_candidates' if vector_candidates else 'unavailable',
                'truncated': bool(cursor), 'nextCursor': cursor}

    def _regions(self, scope, repo, generation, snapshot, symbol, files, visible, tags):
        result = []
        raw = files[symbol['path']][0]
        encoding = __import__('tokenize').detect_encoding(io.BytesIO(raw).readline)[0]
        blob = raw.decode(encoding).encode('utf-8')
        for row in self.db.execute('SELECT payload FROM regions WHERE scope=? AND repo=? AND generation=? AND path=?', (scope, repo, generation, symbol['path'])):
            region = json.loads(row[0])
            if region['tag'] in tags and region['range']['startByte'] >= symbol['range']['startByte'] and region['range']['endByte'] <= symbol['range']['endByte']:
                span = region['range']
                result.append({**region, 'content': blob[span['startByte']:span['endByte']].decode('utf-8'),
                               'evidence': self._evidence(repo, generation, snapshot, visible[symbol['path']], span, region)})
        return result

    @synchronized
    def evidence(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read',
            {'snapshotId', 'indexGeneration', 'evidenceIds', 'includeOriginal', 'maxChars'},
            ('snapshotId', 'indexGeneration', 'evidenceIds'))
        ids = strings(body['evidenceIds'], maximum=24)
        maxchars = integer(body.get('maxChars', 8000), 0, 32000)
        if type(body.get('includeOriginal', False)) is not bool:
            raise APIError(400, 'invalid_request')
        generation, snapshot, meta = self._selected(scope, repo, body)
        files, visible, symbols, edges = self._view(scope, repo, generation, snapshot)
        candidates = []
        for symbol in symbols.values():
            evidence = self._evidence(repo, generation, snapshot, visible[symbol['path']], symbol['range'], symbol['symbolId'])
            candidates.append((evidence, symbol))
        for edge in edges:
            evidence = self._evidence(repo, generation, snapshot, visible[edge['path']], edge['range'], edge['edgeId'])
            candidates.append((evidence, None))
        for row in self.db.execute('SELECT path,payload FROM regions WHERE scope=? AND repo=? AND generation=?',
                                   (scope, repo, generation)):
            if row['path'] not in visible:
                continue
            region = json.loads(row['payload'])
            candidates.append((self._evidence(repo, generation, snapshot, visible[row['path']],
                                              region['range'], region), None))
            if region['tag'] == 'comment':
                candidates.append((self._evidence(repo, generation, snapshot, visible[row['path']],
                                                  region['range'], ['comment', region['range']]), None))
        items = []
        emitted = set()
        for evidence, symbol in candidates:
            if evidence['evidenceId'] not in ids or evidence['evidenceId'] in emitted:
                continue
            emitted.add(evidence['evidenceId'])
            value = {**evidence, 'availability': 'available'}
            raw = files[evidence['path']][0]
            encoding = __import__('tokenize').detect_encoding(io.BytesIO(raw).readline)[0]
            span = evidence['range']
            content = raw.decode(encoding).encode('utf-8')[span['startByte']:span['endByte']].decode('utf-8')
            allowance = maxchars if body.get('includeOriginal') else min(maxchars, 240)
            value['content'] = content[:allowance]
            value['truncated'] = len(content) > allowance
            maxchars -= len(value['content'])
            items.append(value)
        return {**self._versions(repo, generation, snapshot, meta), 'items': items,
                'unavailableEvidenceIds': [eid for eid in ids if eid not in {x['evidenceId'] for x in items}]}

    @synchronized
    def get_snapshot(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read', {'snapshotId'}, ('snapshotId',))
        row = self._snapshot(scope, repo, body['snapshotId'])
        files = self._files(scope, repo, row['id'])
        if any(not self._visible(body['scope'], meta['sourceRef']) or meta.get('purged') for _, meta in files.values()):
            raise APIError(410, 'snapshot_unavailable')
        result = json.loads(row['metadata'])
        generations = self.db.execute('SELECT generation FROM generations WHERE scope=? AND repo=? AND snapshot=? ORDER BY generation', (scope, repo, row['id'])).fetchall()
        return {**result, 'indexStatus': 'published' if generations else 'pending',
                'indexGenerations': [r[0] for r in generations], 'createdAt': row['created'],
                'files': [meta for _, meta in files.values()]}

    @synchronized
    def list_snapshots(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read', {'limit', 'cursor'})
        snapshots = []
        for row in self.db.execute('SELECT id FROM snapshots WHERE scope=? AND repo=? ORDER BY created,id', (scope, repo)):
            try:
                snapshots.append(self.get_snapshot({'scope': body['scope'], 'repoId': repo, 'snapshotId': row[0]}, principal))
            except APIError as exc:
                if exc.status != 410:
                    raise
        page, cursor = self._page(snapshots, body, principal, snapshots)
        return {'repoId': repo, 'snapshots': page, 'nextCursor': cursor, 'truncated': bool(cursor)}

    @synchronized
    def get_job(self, body, principal=None):
        scope, repo, _ = self._context(body, principal, 'ast:read', {'jobId'}, ('jobId',))
        row = self.db.execute('SELECT * FROM jobs WHERE id=? AND scope=? AND repo=? AND principal=?', (text(body['jobId']), scope, repo, self._principal(principal))).fetchone()
        if row is None:
            raise APIError(404, 'resource_unavailable')
        result = json.loads(row['payload'])
        if result.get('result'):
            self.get_snapshot({'scope': body['scope'], 'repoId': repo, 'snapshotId': result['result']['snapshotId']}, principal)
        return result

    @synchronized
    def sources(self, scope, repo_id, snapshot_id):
        """Trusted host registration metadata, not a public bypass for source text."""
        return [{'repoId': repo_id, **metadata} for blob, metadata in self._files(canonical(scope), repo_id, snapshot_id).values()]

    @synchronized
    def purge_sources(self, scope, refs):
        """Idempotent asynchronous erasure; the live source gate is authoritative."""
        key = canonical(scope)
        targets = {(r['subjectId'], r['sourceId']) for r in refs}
        cleared = 0
        with self.db:
            for row in self.db.execute('SELECT * FROM files WHERE scope=?', (key,)).fetchall():
                metadata = json.loads(row['metadata'])
                ref = metadata['sourceRef']
                if (ref['subjectId'], ref['sourceId']) not in targets or metadata.get('purged'):
                    continue
                metadata['purged'] = True
                self.db.execute('UPDATE files SET blob=?, metadata=? WHERE scope=? AND repo=? AND snapshot=? AND path=?',
                    (b'', canonical(metadata), key, row['repo'], row['snapshot'], row['path']))
                generations = [r[0] for r in self.db.execute('SELECT generation FROM generations WHERE scope=? AND repo=? AND snapshot=?', (key, row['repo'], row['snapshot']))]
                for generation in generations:
                    self.db.execute('DELETE FROM edges WHERE scope=? AND repo=? AND generation=? AND path=?', (key, row['repo'], generation, row['path']))
                    self.db.execute('DELETE FROM symbols WHERE scope=? AND repo=? AND generation=? AND path=?', (key, row['repo'], generation, row['path']))
                    self.db.execute('DELETE FROM regions WHERE scope=? AND repo=? AND generation=? AND path=?', (key, row['repo'], generation, row['path']))
                cachekey = digest([row['path'], metadata['rawBlobHash'], self.adapter.grammar_version, self.adapter.resolver_version])
                self.db.execute('DELETE FROM parse_cache WHERE cache_key=?', (cachekey,))
                cleared += 1
        return {'purgedFileVersions': cleared}
