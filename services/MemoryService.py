"""Local, opt-in memory API. Binds loopback only and fails closed on scope checks."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import json
import logging
import math
import os
import re
import pathlib
import secrets
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from contextlib import contextmanager

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from core.memory.StoreFileLock import StoreFileLock, StoreFileLockError, StoreLockHeldError

log = logging.getLogger(__name__)

from core.contracts import LIMITS
MAX_BODY = LIMITS['requestBytes']
SCOPE_RE = __import__('re').compile(r'^[a-f0-9]{64}$', re.I)
TIMEZONE_RE = re.compile(r'^(?:[+-](?:[01]\d|2[0-3]):[0-5]\d|UTC|GMT|[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*)$')


RECALL_SOURCES = ('dense', 'fts', 'rerank', 'emotion', 'association', 'temporal', 'unknown')
# Exclusive diagnostic priority only; never used for selection or ordering.
PRIMARY_SOURCE_PRIORITY = ('association', 'emotion', 'temporal', 'rerank', 'fts', 'dense', 'unknown')


def _recall_sources(item, plan=None, links=()):
    # Overlapping observed signals, not exclusive origins or causal attribution.
    supplied = item.get('src', [])
    tags = {x for x in (supplied if isinstance(supplied, list) else [supplied]) if isinstance(x, str) and x in RECALL_SOURCES}
    if item.get('lexicalHit') is True or item.get('partialHit') is True:
        tags.add('fts')  # Legacy source-family label; partialHit remains explicitly weak.
    for field, tag in (('semanticScore', 'dense'), ('rerankScore', 'rerank')):
        value = item.get(field)
        if type(value) in (int, float) and math.isfinite(value): tags.add(tag)
    if isinstance(item.get('emotionMatch'), dict) and item['emotionMatch']: tags.add('emotion')
    if item.get('retrievalSource') == 'association': tags.add('association')
    if item.get('selectionReason') == 'version_lineage' or (plan or {}).get('timeRange'): tags.add('temporal')
    for link in links:
        if not isinstance(link, dict) or link.get('memoryId') != item.get('id'): continue
        tags.add('association')
        if link.get('timeBasis') in ('event', 'observed'): tags.add('temporal')
    tags.discard('unknown')
    ordered = [tag for tag in RECALL_SOURCES if tag in tags] or ['unknown']
    return ordered[0] if len(ordered) == 1 else ordered


def annotate_recall_diagnostics(result):
    """Observe the service return boundary; final rendering belongs to the caller."""
    plan = result.get('plan') or {}
    links = result.get('associationLinks', result.get('wormholeLinks', []))
    result['items'] = [{**item, 'src': _recall_sources(item, plan, links)} for item in result.get('items', [])]
    if 'continuityItems' in result:
        result['continuityItems'] = [{**item, 'src': _recall_sources(item)} for item in result['continuityItems']]
    counts = dict.fromkeys(RECALL_SOURCES, 0)
    for item in result['items']:
        for tag in item['src'] if isinstance(item['src'], list) else [item['src']]: counts[tag] += 1
    result['diagnostics'] = {'stage': 'retrieval', 'countMode': 'overlapping_signals', 'counts': counts,
                             'returnedIds': [item['id'] for item in result['items'] if isinstance(item.get('id'), str)]}
    by_id = {}
    for item in result['items']:
        mid = item.get('id')
        if not isinstance(mid, str): continue
        by_id.setdefault(mid, set()).update(item['src'] if isinstance(item['src'], list) else [item['src']])
    sources, primary_counts = [], dict.fromkeys(RECALL_SOURCES, 0)
    for mid, tags in by_id.items():
        all_src = [tag for tag in RECALL_SOURCES if tag in tags and tag != 'unknown'] or ['unknown']
        primary = next(tag for tag in PRIMARY_SOURCE_PRIORITY if tag in all_src)
        sources.append({'id': mid, 'primarySrc': primary, 'allSrc': all_src})
        primary_counts[primary] += 1
    result['diagnostics'].update(sources=sources, primaryCounts=primary_counts)
    log.info('recall_diagnostics stage=retrieval counts=%s returnedCount=%s', counts, len(result['diagnostics']['returnedIds']))
    return result


def read_json(path, fallback=None):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return fallback


def atomic_token(file):
    file.parent.mkdir(parents=True, exist_ok=True)
    if file.exists():
        token = file.read_text(encoding='ascii').strip()
        if len(token) >= 40:
            return token
    token = secrets.token_urlsafe(48)
    tmp = file.with_name(file.name + '.' + secrets.token_hex(6) + '.tmp')
    # Windows inherits the parent ACL; chmod on Windows is not an ACL boundary.
    with open(tmp, 'x', encoding='ascii', newline='\n') as stream:
        stream.write(token + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, file)
    return token


from core.memory.StoreFactory import create_embedder, MemoryStoreFactory, store_signature


class MemoryApplication:
    def __init__(self, root, state_dir=None, trusted_identity=None, trusted_execution=None, reflection_backend=None, *, configuration=None, resource_dir=None):
        self.trusted_execution = trusted_execution
        self.trusted_identity = trusted_identity
        self.reflection_backend = reflection_backend
        self.root = pathlib.Path(root).resolve()
        self.resource_dir = pathlib.Path(resource_dir or os.environ.get('MEMORY_RESOURCE_DIR') or root).resolve()
        if configuration is None:
            from adapters.wechat import LegacyWechatConfiguration
            configuration = LegacyWechatConfiguration(self.root)
        self.configuration = configuration
        self.state = (pathlib.Path(state_dir) if state_dir else self.root / 'state' / 'memory').resolve()
        # Phase 1: one service owner per local state directory. Acquire before
        # tokens, SQLite, maintenance, or the listener; never fall back to a PID
        # file. idle-tidy.json is one scheduler snapshot, so retain ownership for
        # the service lifetime. The OS releases it on death, including SIGKILL.
        try:
            self.state.mkdir(parents=True, exist_ok=True)
            self._state_lock = StoreFileLock(self.state / '.memory-service.lock', timeout=0)
        except StoreLockHeldError as error:
            raise StoreLockHeldError(
                f"MemoryService startup refused: memory service state directory is already in use by another process ('{self.state}')"
            ) from error
        except Exception as error:
            raise StoreFileLockError(
                f"MemoryService startup refused: exclusive state-directory lock unavailable for '{self.state}' ({type(error).__name__})"
            ) from error
        try:
            self._initialize(state_dir, trusted_execution)
        except BaseException as error:
            pipeline = getattr(self, 'pipeline', None)
            if pipeline is not None:
                pipeline.close()
                if pipeline._thread is not None and pipeline._thread.is_alive():
                    raise RuntimeError('memory maintenance is still stopping; store ownership retained')
            store = getattr(self, 'store', None)
            if store is not None:
                store.close()
            self._state_lock.close()
            if isinstance(error, StoreFileLockError):
                raise StoreFileLockError('MemoryService startup refused: store initialization lock unavailable') from error
            raise

    def _initialize(self, state_dir, trusted_execution):
        self.config_file = self.configuration.config_file
        self.account_file = getattr(self.configuration, 'account_file', None)
        self.token_file = (self.state if state_dir else self.root / 'state') / 'memory-token.txt'
        self.token = atomic_token(self.token_file)
        if trusted_execution is not None:
            from core.memory.ExecutionAuthority import HmacExecutionVerifier,ExecutionDenied
            if type(trusted_execution) is not HmacExecutionVerifier:raise ExecutionDenied('trusted_execution_producer_required')
            trusted_execution.assert_transport_separation(self.token)
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = None
        self.db_path = self.state / 'memory.sqlite3'
        self.embedder = None
        self.embedding_status = {'backend': 'lexical', 'reason': 'not initialized'}
        self._lock = threading.RLock()
        self._v4_metrics = {'skip': 0, 'clock': 0, 'recall': 0, 'abstain': 0, 'requests': 0}
        self._store_users=0
        self._store_config_signature = None
        self._refresh_store()
        from core.memory.MemoryPipeline import MemoryPipeline
        self.pipeline=MemoryPipeline(self)
        initial=self.read_configuration()
        self.pipeline.configure(initial.get('memory',{}) if isinstance(initial,dict) else {})

    def close(self):
        if getattr(self, 'v2', None) is not None:
            self.v2.close()
        self.pipeline.close()
        if self.pipeline._thread is not None and self.pipeline._thread.is_alive():
            # close() has a bounded worker join. A late settlement can still
            # replace idle-tidy.json, so keep ownership until a later close.
            raise RuntimeError('memory maintenance is still stopping; store ownership retained')
        if self.store:self.store.close()
        self._state_lock.close()

    def record_v4_request(self, action, abstain=False):
        """Small privacy-preserving counters; do not retain queries or source text."""
        if action not in ('skip', 'clock', 'recall'):
            return
        with self._lock:
            self._v4_metrics[action] += 1
            self._v4_metrics['requests'] += 1
            if abstain:
                self._v4_metrics['abstain'] += 1


    @contextmanager
    def store_lease(self):
        # Pin the store for each request without serializing model inference
        # and background analysis behind one application-wide mutex.
        with self._lock:
            store=self.store
            if store is None:raise ApiError(503,'memory_unavailable')
            self._store_users+=1
        try:yield store
        finally:
            with self._lock:self._store_users-=1

    def v2_service(self):
        with self._lock:
            if getattr(self, 'v2', None) is None:
                from memory_service.v2 import V2Service
                self.v2 = V2Service(self.state / 'v2', self.configuration, resource_dir=self.resource_dir)
            return self.v2

    def read_configuration(self):
        provider = getattr(self, 'configuration', None)
        return provider.read() if provider is not None else read_json(self.config_file, {})

    def _refresh_store(self):
        with self._lock:
            replacement = None
            try:
                cfg = self.read_configuration()
                mem = cfg.get('memory', {}) if isinstance(cfg, dict) else {}
                signature = store_signature(getattr(self, 'resource_dir', self.root), mem)
                if signature == self._store_config_signature and self.store is not None:
                    return
                if self._store_users:return
                # Build replacement before swapping: active requests use the old store under this lock.
                emb, status = create_embedder(getattr(self, 'resource_dir', self.root), mem)
                replacement, status = MemoryStoreFactory(getattr(self, 'resource_dir', self.root)).create(
                    self.db_path, mem, embedding=(emb, status), trusted_identity=self.trusted_identity,
                    trusted_execution=self.trusted_execution, reflection_backend=getattr(self, 'reflection_backend', None))
                from core.memory.WriteJournal import WriteJournal
                replacement.write_journal = WriteJournal(replacement)
                old = self.store
                self.store, self.embedder = replacement, emb
                self.embedding_status = status
                self._store_config_signature = signature
                if old: old.close()
            except Exception as error:
                # Fail closed, without leaking config/database details.
                if replacement is not None and replacement is not self.store:
                    try: replacement.close()
                    except Exception: pass
                if self.store:
                    try: self.store.close()
                    except Exception: pass
                self.store = None
                self.embedding_status = {'backend': 'unavailable', 'reason': 'initialization failed'}
                self._store_config_signature = None
                # A missing/broken OS lock is never a degraded startup mode.
                if isinstance(error, StoreFileLockError):
                    raise

    def policy(self, account_scope, chat_key, require_enabled=True):
        return self.configuration.policy(account_scope, chat_key, require_enabled)

    def recovery_chats(self, account_scope):
        return self.configuration.recovery_chats(account_scope)


def validate_retrieval_settings(memory):
    """Validate the additive V4 policy while leaving V3 config compatible."""
    cfg = memory.get('retrieval') if isinstance(memory, dict) else None
    if cfg is None:
        cfg = {}
    if not isinstance(cfg, dict):
        raise ApiError(503, 'retrieval_configuration_invalid')
    allowed = {'enabled', 'candidateLimit', 'implicitLimit', 'explicitLimit', 'contextLimit',
               'evidenceLimit', 'evidenceChars', 'minRerankScore', 'explicitMinRerankScore'}
    if any(k not in allowed for k in cfg):
        log.warning("retrieval_config_unknown_keys=%s", sorted(set(cfg)-allowed))
        raise ApiError(503, 'retrieval_configuration_invalid')
    out = {'enabled': False, 'candidateLimit': 12, 'implicitLimit': 2,
           'explicitLimit': 5, 'contextLimit': 5, 'evidenceLimit': 2, 'evidenceChars': 800,
           'minRerankScore': 0.05, 'explicitMinRerankScore': 0.005}
    ranges = {'candidateLimit': (1, 12), 'implicitLimit': (1, 5),
              'explicitLimit': (1, 8), 'contextLimit': (1, 12), 'evidenceLimit': (0, 8),
              'evidenceChars': (0, 4000), 'minRerankScore': (0.0, 1.0), 'explicitMinRerankScore': (0.0, 1.0)}
    if 'enabled' in cfg and type(cfg['enabled']) is not bool:
        raise ApiError(503, 'retrieval_configuration_invalid')
    out['enabled'] = cfg.get('enabled', False) is True
    for key, (low, high) in ranges.items():
        if key not in cfg:
            continue
        value = cfg[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ApiError(503, 'retrieval_configuration_invalid')
        if not low <= value <= high or (key not in ('minRerankScore','explicitMinRerankScore') and not isinstance(value, int)):
            raise ApiError(503, 'retrieval_configuration_invalid')
        out[key] = value
    if out['implicitLimit'] > out['candidateLimit'] or out['explicitLimit'] > out['candidateLimit']:
        raise ApiError(503, 'retrieval_configuration_invalid')
    zone = memory.get('timeZone', 'Europe/London')
    if not isinstance(zone, str) or not 1 <= len(zone) <= 64:
        raise ApiError(503, 'timezone_configuration_invalid')
    if not TIMEZONE_RE.fullmatch(zone):
        raise ApiError(503, 'timezone_configuration_invalid')
    out['timeZone'] = zone
    return out


def validate_subject_ids(value, *, allow_absent=False):
    if value is None and allow_absent:
        return None
    if not isinstance(value, list) or len(value) > 32 or any(not isinstance(s, str) or not SCOPE_RE.fullmatch(s) for s in value):
        raise ApiError(400, 'invalid_subject_ids')
    normalized = list(dict.fromkeys(s.lower() for s in value))
    if not normalized and not allow_absent:
        raise ApiError(400, 'subject_ids_required')
    return normalized


def validate_source_records(value):
    """Validate bounded optional excerpts; the store filters linkage/secrets atomically."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 20:
        raise ApiError(400, 'invalid_source_records')
    records, total = [], 0
    for record in value:
        if not isinstance(record, dict):
            raise ApiError(400, 'invalid_source_record')
        subject, source = record.get('subjectId'), record.get('sourceId')
        if not isinstance(subject, str) or not SCOPE_RE.fullmatch(subject) or not isinstance(source, str) or not SCOPE_RE.fullmatch(source):
            raise ApiError(400, 'invalid_source_record_ids')
        text=record.get('text')
        from core.memory.SourceTracing import validate_trace
        try: trace=validate_trace(record)
        except ValueError as exc: raise ApiError(400,'invalid_source_trace') from exc
        if not isinstance(text,str) or not text.strip() or len(text)>1200:raise ApiError(400,'invalid_source_text')
        observed = record.get('observedAt')
        if type(observed) is not int or not 0 < observed <= int(time.time() * 1000) + 60000:
            raise ApiError(400, 'invalid_source_observed_at')
        truncated = record.get('truncated', False)
        if type(truncated) is not bool:
            raise ApiError(400, 'invalid_source_record_flags')
        total += len(text)
        if total > 8000:
            raise ApiError(400, 'source_records_too_large')
        original_length=record.get('originalLength',len(text));source_start=record.get('sourceStart',0)
        if type(original_length) is not int or not len(text)<=original_length<=10_000_000 or type(source_start) is not int or not 0<=source_start<=original_length-len(text):
            raise ApiError(400,'invalid_source_extent')
        anchor=record.get('anchorDate')
        if anchor is not None:
            try:day=datetime.fromisoformat(anchor).date()
            except (ValueError,TypeError):raise ApiError(400,'invalid_source_anchor')
            if day.isoformat()!=anchor or abs((day-datetime.fromtimestamp(observed/1000,timezone.utc).date()).days)>1:raise ApiError(400,'invalid_source_anchor')
        records.append({'subjectId': subject.lower(), 'sourceId': source.lower(),
                        **trace, 'text': text, 'observedAt': observed, 'truncated': truncated or source_start>0 or original_length>len(text),
                        'originalLength':original_length,'sourceStart':source_start,**({'anchorDate':anchor} if anchor else {})})
    return records


def current_time_context(zone_name, now=None):
    """Return a real UTC instant plus a zone for Node Intl; never treat it as event time."""
    if not isinstance(zone_name, str) or not TIMEZONE_RE.fullmatch(zone_name):
        raise ApiError(503, 'timezone_configuration_invalid')
    instant = (now or (lambda: datetime.now(timezone.utc)))()
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    utc = instant.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    return {'timeZone': zone_name, 'currentUtc': utc}


class ApiError(Exception):
    def __init__(self, status, code): self.status, self.code = status, code


def valid_text(value, field, maximum=4000, minimum=1):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ApiError(400, 'invalid_' + field)
    return value.strip()


from core.memory.RecallDiagnostics import begin as begin_recall_observation, end as end_recall_observation, configure_dense, record as observe_recall, snapshot as recall_observation_snapshot

class Handler(BaseHTTPRequestHandler):
    server_version = 'WeChatAgentMemory/1'
    sys_version = ''

    def log_message(self, fmt, *args):
        # Avoid logging request bodies, authorization headers, scopes, or queries.
        return

    def send_json(self, status, data):
        from memory_service.response import PreparedEnvelope
        raw = data.encoded if isinstance(data, PreparedEnvelope) else json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if getattr(self, 'connection', None) is not None:
            self.connection.settimeout(5)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        if data.get('previewVersion'):
            self.send_header('X-Memory-Preview', data['previewVersion'])
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        try: length = int(self.headers.get('Content-Length', '0'))
        except ValueError: raise ApiError(400, 'invalid_content_length')
        if length < 2 or length > MAX_BODY: raise ApiError(413, 'body_too_large_or_empty')
        try: value = json.loads(self.rfile.read(length))
        except Exception: raise ApiError(400, 'invalid_json')
        if not isinstance(value, dict): raise ApiError(400, 'invalid_json_schema')
        return value

    def authorize(self):
        expected = 'Bearer ' + self.server.app.token
        supplied = self.headers.get('Authorization', '')
        if not hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8')):
            raise ApiError(401, 'unauthorized')

    def dispatch_request(self):
        if urlparse(self.path).path.startswith('/v2/'):
            try:
                data = self.body() if self.command == 'POST' else {}
            except ApiError as exc:
                self.send_json(exc.status, {'ok': False, 'apiVersion': '2', 'requestId': secrets.token_hex(16),
                    'error': {'code': 'request_too_large' if exc.status == 413 else 'invalid_request',
                              'message': 'invalid request', 'retryable': False}})
                return
            self.server.app.v2_service().handle(self.command, self.path, self.headers, data, self.send_json)
            return
        observation=None;observation_token=None
        try:
            self.authorize()
            path = urlparse(self.path).path
            if path == '/health' and self.command == 'GET':
                self.server.app._refresh_store()
                ok = self.server.app.store is not None
                cfg = self.server.app.configuration.read()
                memory = cfg.get('memory', {}) if isinstance(cfg, dict) else {}
                adaptive = memory.get('retrieval') if isinstance(memory, dict) else None
                adaptive_on = isinstance(adaptive, dict) and adaptive.get('enabled') is True
                with self.server.app._lock:
                    counters = dict(self.server.app._v4_metrics)
                self.send_json(200, {'ok': ok, 'project': 'WeChatAgent', 'component': 'memory',
                    'pid': os.getpid(), 'projectRoot': str(self.server.app.root),
                    'embedding': self.server.app.embedding_status,'reranker':self.server.app.pipeline.reranker_status,'organization':self.server.app.pipeline.last_maintenance,
                    'memoryArchitecture': 'selective-evidence-v4' if adaptive_on else 'legacy-compatible',
                    'retrievalMetrics': counters if adaptive_on else None})
                return
            if self.command != 'POST': raise ApiError(404, 'not_found')
            data = self.body()
            if path in ('/recall','/v1/recall') and data.get('includeDiagnostics') is True:
                observation,observation_token=begin_recall_observation()
            account, chat = data.get('accountScope'), data.get('chatKey')
            from core.memory.CognitiveSupport import normalize_perspective
            perspective = normalize_perspective(data.get('perspective', 'self'))
            data['perspective'] = perspective
            # These older protocols have no independent perspective contract.
            if perspective != 'self' and path.startswith(('/writes/', '/growth/', '/maintenance/', '/identity/')):
                raise ApiError(400, 'self_perspective_required')
            if path == '/writes/recover':
                allowed=self.server.app.recovery_chats(account);self.server.app._refresh_store()
                worker=valid_text(data.get('workerId'),'worker_id',128)
                watches=data.get('watchJobs',[])
                if not isinstance(watches,list) or len(watches)>64 or any(not isinstance(w,dict) or not isinstance(w.get('jobId'),str) or not 1<=len(w['jobId'])<=128 or not isinstance(w.get('chatKey'),str) for w in watches):raise ApiError(400,'invalid_job_watches')
                with self.server.app.store_lease() as store:
                    journal=store.write_journal;jobs=[];statuses=[]
                    with journal.recovery_budget() as budget:
                        for watch in watches:
                            if watch['chatKey'] not in allowed:statuses.append({'jobId':watch['jobId'],'status':'unavailable'});continue
                            status=journal.status({'accountScope':account,'chatKey':watch['chatKey'],'jobId':watch['jobId']})
                            statuses.append({'jobId':watch['jobId'],'status':status.get('status','missing')})
                        for ready in journal.pending_chats(account,allowed,limit=8):
                            ready_chat=ready['chatKey'] if isinstance(ready,dict) else ready
                            self.server.app.policy(account,ready_chat)
                            claimed=journal.claim({'accountScope':account,'chatKey':ready_chat,'workerId':worker,'limit':1,'leaseMs':120000})
                            jobs.extend({**job,'chatKey':ready_chat} for job in claimed['items'])
                            if jobs:break
                    self.send_json(200,{'ok':True,'items':jobs,'statuses':statuses,'budgetExhausted':budget['exhausted']})
                return
            cfg, memcfg = self.server.app.policy(account, chat, require_enabled=path not in ("/source-status","/v1/source-status"))
            self.server.app._refresh_store()
            if observation is not None:configure_dense((memcfg.get('embedding') or {}).get('backend')=='onnx')
            with self.server.app.store_lease() as store:
                if path.startswith('/reflection/'):
                    from core.memory.ReflectionMemory import ReflectionMemory
                    from core.memory.ReflectionBackend import ReflectionBackendError
                    action = path.rsplit('/', 1)[-1]
                    if action not in ('generate', 'admit', 'correct', 'revoke', 'revalidate'):
                        raise ApiError(404, 'not_found')
                    try:
                        result = getattr(ReflectionMemory(store), action)(data)
                    except ReflectionBackendError as exc:
                        # This exception contains only local, sanitized contract
                        # errors, never provider details or disclosed input.
                        raise ApiError(400, str(exc)) from None
                elif path in ('/writes/enqueue','/writes/claim','/writes/finish','/writes/status','/writes/renew'):
                    if (memcfg.get('journal') or {}).get('enabled') is not True:raise ApiError(403,'journal_disabled')
                    method=path.rsplit('/',1)[-1]
                    result=getattr(store.write_journal,method)(data)
                elif path in ('/remember', '/v1/remember'):
                    request_id = valid_text(data.get('requestId'), 'request_id', 160)
                    expected = data.get('expectedGeneration')
                    if type(expected) is not int or expected < 0:
                        raise ApiError(400, 'expected_generation_required')
                    if 'items' in data:
                        items = data['items']
                        if not isinstance(items, list) or not 1 <= len(items) <= 12:
                            raise ApiError(400, 'invalid_items')
                    else:
                        # Compact single-fact input for direct clients.
                        fact = valid_text(data.get('fact'), 'fact', 1200, int(memcfg.get('minCharsToExtract', 8)))
                        items = [{'subjectId': data.get('subjectId'), 'subject': data.get('subject'),
                                  'kind': data.get('category', 'fact'), 'content': fact,
                                  'importance': data.get('importance', 0.5), 'confidence': data.get('confidence', 1.0),
                                  'sourceIds': [data['sourceMessageId']] if data.get('sourceMessageId') else []}]
                    for item in items:
                        if not isinstance(item, dict): raise ApiError(400, 'invalid_item')
                        valid_text(item.get('content'), 'content', 240, 4)
                        if not isinstance(item.get('subjectId'), str) or not SCOPE_RE.fullmatch(item['subjectId']):
                            raise ApiError(400, 'invalid_subject_id')
                        valid_text(item.get('subject'), 'subject', 80)
                        if not isinstance(item.get('sourceIds'), list) or not 1 <= len(item['sourceIds']) <= 8:
                            raise ApiError(400, 'invalid_source_ids')
                    source_records = validate_source_records(data.get('sourceRecords'))
                    for record in source_records or []:
                        if record['subjectId'] not in {item['subjectId'].lower() for item in items}:
                            raise ApiError(400, 'source_subject_not_in_accepted_items')
                    payload = {'accountScope': account, 'chatKey': chat, 'perspective': perspective, 'requestId': request_id,
                               'expectedGeneration': expected, 'items': items,'timeZone':memcfg.get('timeZone','Europe/London')}
                    for name in ('writeJobId','writeLeaseToken'):
                        if name in data:payload[name]=valid_text(data[name],name,128)
                    if source_records is not None:
                        payload['sourceRecords'] = source_records
                    result = store.remember(payload)
                    if result.get('ok'):
                        if perspective == 'self':
                            self.server.app.pipeline.schedule(account,chat,memcfg,result['generation'])
                        verified=store.revalidate({'accountScope':account,'chatKey':chat,'perspective':perspective,'subjectIds':list({x['subjectId'].lower() for x in items}),'memoryIds':result.get('memoryIds',[])[:12],'expectedGeneration':result['generation']}) if result.get('memoryIds') else {'items':[]}
                        result['facts']=verified.get('items',[]) if not verified.get('stale') else []
                elif path in ('/recall', '/v1/recall'):
                    query = valid_text(data.get('query'), 'query', 4000)
                    original_query=query;references=[];context_accepted=False
                    limit = data.get('limit', memcfg.get('recallLimit', 8))
                    if type(limit) is not int or not 1 <= limit <= 12: raise ApiError(400, 'invalid_limit')
                    subject_ids = validate_subject_ids(data.get('subjectIds'), allow_absent=True)
                    if perspective != 'self':
                        # Keep nonself reads within the basic Store protocol;
                        # legacy planner, residency and expansions are self-only.
                        request = {**data, 'query': query, 'limit': limit, 'subjectIds': subject_ids}
                        result = self.server.app.pipeline.recall(store, request, memcfg)
                        result = annotate_recall_diagnostics(result)
                        if observation is not None:
                            result['recallDiagnostics'] = recall_observation_snapshot(observation, result)
                        self.send_json(200, result)
                        return
                    if any(k in data for k in ('contextQuery','referenceIds','referenceGeneration')):
                        contextual=valid_text(data.get('contextQuery'),'context_query',500)
                        refs=data.get('referenceIds');refgen=data.get('referenceGeneration')
                        if not subject_ids or not isinstance(refs,list) or not 1<=len(refs)<=8 or any(not isinstance(mid,str) or not 1<=len(mid)<=128 for mid in refs) or type(refgen) is not int or refgen<0:raise ApiError(400,'invalid_context_reference')
                        checked=store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':refs,'expectedGeneration':refgen})
                        references=checked.get('items',[]) if not checked.get('stale') else []
                        if len({r['id'] for r in references})==len(set(refs)):
                            query=contextual;context_accepted=True
                    if 'needsClarification' in data and type(data['needsClarification']) is not bool:raise ApiError(400,'invalid_clarification_flag')
                    continuity_ids = data.get('continuityIds')
                    continuity_generation = data.get('continuityGeneration')
                    if 'continuityIds' in data or 'continuityGeneration' in data:
                        if ('continuityIds' not in data or 'continuityGeneration' not in data or
                                not isinstance(continuity_ids, list) or len(continuity_ids) > 2 or
                                any(not isinstance(mid, str) or not 1 <= len(mid) <= 128 for mid in continuity_ids) or
                                type(continuity_generation) is not int or continuity_generation < 0):
                            raise ApiError(400, 'invalid_continuity')
                        # IDs are only a hint. Revalidation requires explicit subject scope.
                        if continuity_ids and not subject_ids:
                            raise ApiError(400, 'subject_ids_required')
                    include_archived = data.get('includeArchived', False)
                    if type(include_archived) is not bool: raise ApiError(400, 'invalid_include_archived')
                    retrieval = validate_retrieval_settings(memcfg)
                    request = {'accountScope': account, 'chatKey': chat, 'query': query, 'limit': limit,
                               'includeArchived': include_archived, **({'subjectIds': subject_ids} if subject_ids is not None else {})}
                    if retrieval['enabled']:
                        from core.memory.QueryPlanner import plan_query
                        plan = plan_query(query, {'retrieval': retrieval, 'timeZone': retrieval['timeZone']})
                        if context_accepted:
                            plan.update(contextResolved=True,types=[],minRerankScore=retrieval['explicitMinRerankScore'],limit=retrieval['explicitLimit'])
                            if __import__('re').search('后来|经过|怎么变|为什么换|为什么改',original_query):plan.update(includeSuperseded=True,includeArchived=True,expandEpisodes=True)
                        elif data.get('needsClarification') is True:
                            plan.update(action='clarify',intent='ambiguous_reference',limit=0,candidateLimit=0)
                        action = plan['action']
                        if action in ('skip', 'clock','clarify'):
                            state = store.context_state({'accountScope': account, 'chatKey': chat, 'subjectIds': subject_ids})
                            if action == 'clock':
                                state['currentTime'] = current_time_context(retrieval['timeZone'])
                            state.update(plan=plan, items=[], evidence=[], abstain=False, skipped=True,
                                         retrieval={'action': action, 'diagnostics': {}})
                            observe_recall('planner','not_attempted',reason=action)
                            result = state
                        else:
                            request['plan'] = plan
                            result = self.server.app.pipeline.recall(store, request, memcfg)
                        if not isinstance(result, dict): raise ApiError(503, 'retrieval_unavailable')
                        if context_accepted and not result.get('items') and not result.get('stale'):
                            fresh=store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':[x['id'] for x in references],'expectedGeneration':result['generation']})
                            if not fresh.get('stale'):result.update(items=fresh.get('items',[])[:plan['limit']],abstain=False)
                        result['contextAccepted']=context_accepted
                        if data.get('needsClarification') is True and not context_accepted:result['needsClarification']=True
                        if (memcfg.get('emotion') or {}).get('enabled') is True and subject_ids and not result.get('stale'):
                            from core.memory.EmotionRecall import recall_emotions
                            emo=recall_emotions(store,{'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'expectedGeneration':result['generation'],'query':original_query[:1000],'includeHistory':plan.get('includeSuperseded',False),'includeArchived':plan.get('includeArchived',False)},limit=3)
                            if emo.get('stale'):result.update(items=[],evidence=[],stale=True)
                            elif emo.get('items'):
                                by_id={x['id']:x for x in result.get('items',[])}
                                for matched in emo['items']:by_id[matched['id']]={**by_id.get(matched['id'],{}),**matched}
                                result.update(items=list(by_id.values())[:10],abstain=False,emotionMatchedLabels=emo.get('matchedLabels',[]))
                        if result.get('items') and not result.get('stale'):
                            selected=[x['id'] for x in result['items']]
                            peers=store.related_claims({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':selected[:12],'expectedGeneration':result['generation']})
                            if not peers.get('stale'):
                                for item in peers.get('items',[]):
                                    if item['id'] not in selected and len(result['items'])<12:result['items'].append(item);selected.append(item['id'])
                            if plan.get('expandEpisodes'):
                                eps=store.episodes({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':selected[:12],'expectedGeneration':result['generation'],'includeSuperseded':plan.get('includeSuperseded',False),'includeArchived':plan.get('includeArchived',False)})
                                result['episodes']=eps.get('items',[]) if not eps.get('stale') else []
                                extra=list(dict.fromkeys(mid for ep in result['episodes'] for mid in ep['factIds'] if mid not in selected))[:max(0,8-len(selected))]
                                if extra:
                                    more=store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':extra,'expectedGeneration':result['generation'],'includeSuperseded':plan.get('includeSuperseded',False)})
                                    if not more.get('stale'):result['items'].extend(more.get('items',[]))
                            association_failed=False
                            if (memcfg.get('wormhole') or {}).get('enabled') is True and subject_ids:
                                from core.memory.AssociationRecall import expand_associations,adopt_associations
                                wbody={'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':[x['id'] for x in result['items']][:12],'expectedGeneration':result['generation'],'query':query[:1000],'originalQuery':original_query[:1000],'queryBasis':'resolved_reference' if context_accepted else 'literal_query','includeSuperseded':plan.get('includeSuperseded',False),'includeArchived':plan.get('includeArchived',False)}
                                if (memcfg.get('emotion') or {}).get('enabled') is True and len(subject_ids)==1 and isinstance(data.get('emotion'),dict):wbody['emotion']=data['emotion']
                                try:
                                    expansion=adopt_associations(store,wbody,expand_associations(store,wbody,limit=int((memcfg.get('wormhole') or {}).get('limit',2))))
                                    observe_recall('association','stale' if expansion.get('stale') else 'completed' if expansion.get('ok') is True else 'failed',outputCount=len(expansion.get('items',[])),droppedCount=len(expansion.get('identityRejectedIds',[])),validationRejected=bool(expansion.get('identityRejectedIds')),degraded=expansion.get('ok') is not True,budgetExhausted=expansion.get('budgetExhausted') if type(expansion.get('budgetExhausted')) is bool else None)
                                    association_failed=expansion.get('stale') is True or expansion.get('ok') is not True
                                    if association_failed:
                                        result['associationLinks']=[];result['wormholeLinks']=[]
                                        result['associationDiagnostics']={'error':'association_stale','fallback':'requires_independent_validation'}
                                    else:
                                        result['associationLinks']=expansion.get('links',[])
                                        result['wormholeLinks']=result['associationLinks']
                                        result['associationDiagnostics']={k:v for k,v in expansion.items() if k not in ('items','links')}
                                        current_ids={x['id'] for x in result['items']}
                                        result['items'].extend({**x,'retrievalSource':'association'} for x in expansion.get('items',[]) if x['id'] not in current_ids)
                                except Exception:
                                    observe_recall('association','failed',reason='association_error',degraded=True)
                                    # No candidate text is reused after failed validation. The independent
                                    # final read below must authorize every retained primary fact again.
                                    association_failed=True
                                    result['associationLinks']=[];result['wormholeLinks']=[]
                                    result['associationDiagnostics']={'error':'association_unavailable','fallback':'requires_independent_validation'}
                            final=store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':[x['id'] for x in result['items']][:12],'expectedGeneration':result['generation'],'includeSuperseded':plan.get('includeSuperseded',False),'includeArchived':plan.get('includeArchived',False)})
                            if final.get('stale') or final.get('ok') is not True or final.get('generation')!=result['generation']:result.update(items=[],evidence=[],episodes=[],stale=True)
                            else:
                                live={x['id']:x for x in final['items']};merged=[]
                                for x in result['items']:
                                    if x['id'] not in live:continue
                                    fresh=live[x['id']]
                                    if association_failed and fresh.get('hasEvidence') is not True:continue
                                    row={**x,**fresh}
                                    old_emotion=x.get('emotion') or {};new_emotion=fresh.get('emotion') or {}
                                    if old_emotion.get('sourceId') and new_emotion and all(old_emotion.get(k)==new_emotion.get(k) for k in ('label','observedAt','valence','arousal','dominance','intensity')):row['emotion']={**old_emotion,**new_emotion}
                                    merged.append(row)
                                result['items']=merged
                                period=plan.get('timeRange')
                                if period:
                                    result['items']=[x for x in result['items'] if (x.get('temporal') or {}).get('eventStart') and (x.get('temporal') or {}).get('eventEnd') and x['temporal']['eventStart']<=period['end'] and x['temporal']['eventEnd']>=period['start']]
                                    if not result['items']:result['abstain']=True
                                live_ids={x['id'] for x in result['items']}
                                result['associationLinks']=[l for l in result.get('associationLinks',[]) if l.get('seedId') in live_ids and l.get('memoryId') in live_ids]
                                result['wormholeLinks']=result['associationLinks']
                                linked_ids={l['memoryId'] for l in result['associationLinks']}
                                result['items']=[x for x in result['items'] if x.get('retrievalSource')!='association' or x['id'] in linked_ids]
                                if association_failed:result['associationDiagnostics'].update(fallback='independently_revalidated',retainedBaseCount=len(result['items']))
                                result['hasConflict']=any(x.get('claimState')=='disputed' for x in result['items'])
                                if (memcfg.get('emotion') or {}).get('enabled') is True and subject_ids and result['items'] and __import__('re').search('心情|情绪|难过|伤心|开心|兴奋|焦虑|生气|害怕|担心|感受',original_query):
                                    eh=store.emotion_history({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':[x['id'] for x in result['items']][:8],'expectedGeneration':result['generation'],'limit':4})
                                    if not eh.get('stale'):result['emotionHistory']=eh.get('items',[])
                        if plan.get('timeRequested'):
                            result['currentTime'] = current_time_context(retrieval['timeZone'])
                        abstain = result.get('abstain') is True
                        result['continuityItems'] = []
                        if (action == 'recall' and continuity_ids and subject_ids and
                                not result.get('items') and not result.get('stale') and
                                result.get('generation') == continuity_generation):
                            checked = store.revalidate({'accountScope': account, 'chatKey': chat,
                                'subjectIds': subject_ids, 'memoryIds': continuity_ids,
                                'expectedGeneration': continuity_generation})
                            if not checked.get('stale') and checked.get('generation') == continuity_generation:
                                result['continuityItems'] = checked.get('items', [])[:2]
                        self.server.app.record_v4_request(action, abstain=abstain)
                    else:
                        result = self.server.app.pipeline.recall(store, request, memcfg)
                        # Legacy retrieval keeps its existing response semantics.
                    from core.memory.ResidentIdentity import bind_result
                    from core.memory.ReflectionMemory import attach_reflections
                    result=attach_reflections(store,request,result)
                    result=bind_result(store,request,result)
                elif path in ('/working-set', '/v1/working-set'):
                    if data.get('coverageMode') is not None:
                        if data['coverageMode'] != 'resident_profile_v1': raise ApiError(400, 'unsupported_coverage_mode')
                        subject_ids = validate_subject_ids(data.get('subjectIds'))
                        if len(subject_ids) != 1: raise ApiError(400, 'single_subject_required')
                        if type(data.get('expectedGeneration')) is not int or data['expectedGeneration'] < 0: raise ApiError(400, 'expected_generation_required')
                        result=store.working_set({'accountScope':account,'chatKey':chat,'perspective':perspective,'subjectIds':subject_ids,'expectedGeneration':data['expectedGeneration'],'coverageMode':data['coverageMode'],'needKey':data.get('needKey')})
                    else:
                        if data.get('subjectIds') is None or not isinstance(data.get('selectors'), list) or not 1 <= len(data['selectors']) <= 12:
                            raise ApiError(400, 'invalid_working_set')
                        subject_ids = validate_subject_ids(data.get('subjectIds'))
                        expected = data.get('expectedGeneration')
                        if type(expected) is not int or expected < 0: raise ApiError(400, 'expected_generation_required')
                        limit = data.get('limit', 24)
                        if type(limit) is not int or not 1 <= limit <= 24: raise ApiError(400, 'invalid_limit')
                        selectors=[]
                        for selector in data['selectors']:
                            if not isinstance(selector, dict) or selector.get('subjectId') not in subject_ids:
                                raise ApiError(400, 'invalid_selector')
                            kind=selector.get('kind');slot=selector.get('slot')
                            if kind not in {'fact','preference','event','relation','commitment'}:
                                raise ApiError(400, 'invalid_selector_kind')
                            if slot is not None: valid_text(slot,'slot',80)
                            selectors.append({'subjectId':selector['subjectId'].lower(),'kind':kind,'slot':slot})
                        result=store.working_set({'accountScope':account,'chatKey':chat,'perspective':perspective,'subjectIds':subject_ids,
                                                 'selectors':selectors,'expectedGeneration':expected,'limit':limit})
                elif path in ('/evidence', '/v1/evidence'):
                    subject_ids=validate_subject_ids(data.get('subjectIds'))
                    memory_ids=data.get('memoryIds');expected=data.get('expectedGeneration')
                    include_superseded=data.get('includeSuperseded',False);include_archived=data.get('includeArchived',False);limit=data.get('limit',2);max_chars=data.get('maxChars',800)
                    if not isinstance(memory_ids,list) or not 1<=len(memory_ids)<=12 or any(not isinstance(x,str) or not 1<=len(x)<=128 for x in memory_ids):
                        raise ApiError(400,'invalid_memory_ids')
                    if type(expected) is not int or expected<0:raise ApiError(400,'expected_generation_required')
                    if type(include_superseded) is not bool or type(include_archived) is not bool:raise ApiError(400,'invalid_history_flags')
                    if type(limit) is not int or not 0<=limit<=8:raise ApiError(400,'invalid_limit')
                    if type(max_chars) is not int or not 0<=max_chars<=4000:raise ApiError(400,'invalid_max_chars')
                    result=store.evidence({'accountScope':account,'chatKey':chat,'perspective':perspective,'subjectIds':subject_ids,
                        'memoryIds':memory_ids,'expectedGeneration':expected,'includeSuperseded':include_superseded,'includeArchived':include_archived,
                        'limit':limit,'maxChars':max_chars,'includeOriginal':data.get('includeOriginal',False)})
                elif path.startswith('/growth/'):
                    from core.memory.GrowthMemory import GrowthMemory,has_schema
                    action=path.rsplit('/',1)[-1]
                    if action=='inherit':raise ApiError(403,'host_identity_grant_required')
                    if (memcfg.get('growth') or {}).get('enabled') is not True:raise ApiError(403,'growth_disabled')
                    payload=dict(data)
                    # Legacy producers use this default lineage marker. In a
                    # managed store the host selects the active logical identity;
                    # a request cannot select another owner or namespace.
                    if action in {'ingest','select','revalidate','revoke','facts_validate','facts_assess'} and not (action=='ingest' and payload.get('type')=='execution') and payload.get('logicalId')==hashlib.sha256((account+'\0assistant').encode()).hexdigest():
                        payload.pop('logicalId')
                    if action=='facts_validate':result=store.revalidate(payload)
                    elif action=='facts_assess':
                        from core.memory.GrowthRuntime import assess_facts
                        result=assess_facts(store,payload)
                    elif not has_schema(store._db):result={'ok':False,'supported':False,'error':'growth_schema_missing','items':[]}
                    else:
                        growth=GrowthMemory(store)
                        methods={'ingest':growth.ingest,'select':growth.select,'revalidate':growth.select,'revoke':growth.revoke,'inherit':growth.inherit}
                        if action not in methods:raise ApiError(404,'not_found')
                        result=methods[action](payload)
                elif path.startswith('/identity/'):
                    from core.memory.IdentityConstitution import IdentityConstitution
                    method=path.rsplit('/',1)[-1]
                    methods={'provision':'provision','core':'revise_core','transition':'transition','executor':'register_executor','revoke-executor':'revoke_executor','inherit':'grant','revoke-inheritance':'revoke_grant','export':'export_references','import':'import_references'}
                    if method not in methods:raise ApiError(404,'not_found')
                    result=getattr(IdentityConstitution(store),methods[method])(data)
                elif path in ('/revoke-source', '/v1/revoke-source'):
                    result = store.revoke_source({'accountScope': account, 'chatKey': chat,
                        'subjectId': data.get('subjectId'), 'sourceId': data.get('sourceId'),
                        'expectedGeneration': data.get('expectedGeneration')})
                elif path in ('/inertia/record','/v1/inertia/record'):
                    result=store.record_inertia({**data,'accountScope':account,'chatKey':chat})
                elif path in ('/inertia/admit','/v1/inertia/admit'):
                    result=store.inertia_admit({**data,'accountScope':account,'chatKey':chat})
                elif path in ('/gestalt/complete','/v1/gestalt/complete'):
                    result=store.gestalt_complete({**data,'accountScope':account,'chatKey':chat})
                elif path in ('/gestalt/list','/v1/gestalt/list'):
                    result=store.gestalt_list({**data,'accountScope':account,'chatKey':chat})
                elif path in ('/gestalt/revalidate','/v1/gestalt/revalidate'):
                    result=store.gestalt_revalidate({**data,'accountScope':account,'chatKey':chat})
                elif path in ('/source-status', '/v1/source-status'):
                    result = store.source_status({'accountScope': account, 'chatKey': chat,
                        'subjectId': data.get('subjectId'), 'sourceIds': data.get('sourceIds')})
                elif path in ('/forget', '/v1/forget'):
                    payload = {'accountScope': account, 'chatKey': chat, 'perspective': perspective}
                    if data.get('memoryId'):
                        payload['memoryId'] = valid_text(data['memoryId'], 'memory_id', 128)
                    elif data.get('subjectId'):
                        payload['subjectId'] = valid_text(data['subjectId'], 'subject_id', 256)
                    else: raise ApiError(400, 'memory_id_or_subject_id_required')
                    result = store.forget(payload)
                elif path == '/emotion-history':
                    if (memcfg.get('emotion') or {}).get('enabled') is not True:raise ApiError(409,'emotion_disabled')
                    result=store.emotion_history(data)
                elif path.startswith('/maintenance/'):
                    from core.memory.MemoryOrganization import MemoryMaintenance
                    action=path.rsplit('/',1)[-1]
                    methods={'review':'review','cluster':'cluster','archive':'archive','restore':'restore','apply':'apply_review','run':'maintain'}
                    if action not in methods: raise ApiError(404,'not_found')
                    maint=MemoryMaintenance(store,memcfg.get('organization') or {})
                    result=getattr(maint,methods[action])(data)
                elif path in ('/stats', '/v1/stats'):
                    result = store.stats({'accountScope': account, 'chatKey': chat, 'perspective': perspective})
                    with store._lock:
                        result['archived']=store._db.execute('SELECT count(*) FROM memory_archives a JOIN memories m ON m.id=a.memory_id WHERE a.account=? AND a.chat=? AND m.perspective=?',(account,chat,perspective)).fetchone()[0]
                        # Maintenance is still self-only, so its summaries are
                        # not exposed through another perspective's stats.
                        result['clusters']=store._db.execute('SELECT count(*) FROM memory_clusters WHERE account=? AND chat=?',(account,chat)).fetchone()[0] if perspective=='self' else 0
                        result['pendingReviews']=store._db.execute("SELECT count(*) FROM memory_reviews WHERE account=? AND chat=? AND status='pending'",(account,chat)).fetchone()[0] if perspective=='self' else 0
                elif path in ('/decay', '/v1/decay'): result = store.decay_all()
                else: raise ApiError(404, 'not_found')
            if path in ('/recall', '/v1/recall'): result = annotate_recall_diagnostics(result)
            if observation is not None:result={**result,'recallDiagnostics':recall_observation_snapshot(observation,result)}
            self.send_json(200, result)
        except ApiError as exc:
            result={'ok':False,'error':exc.code}
            if observation is not None:
                observe_recall('service','failed',reason='http_error');result['recallDiagnostics']=recall_observation_snapshot(observation,execution='failed',reason='http_error')
            self.send_json(exc.status,result)
        except (__import__('core.memory.IdentityConstitution',fromlist=['IdentityDenied']).IdentityDenied, __import__('core.memory.ExecutionAuthority',fromlist=['ExecutionDenied']).ExecutionDenied) as exc:
            self.send_json(403,{'ok':False,'error':str(exc)})
        except (ValueError, TypeError, KeyError):
            result={'ok':False,'error':'invalid_request'}
            if observation is not None:
                observe_recall('service','failed',reason='invalid_request');result['recallDiagnostics']=recall_observation_snapshot(observation,execution='failed',reason='invalid_request')
            self.send_json(400,result)
        except Exception:
            result={'ok':False,'error':'internal_error'}
            if observation is not None:
                observe_recall('service','failed',reason='internal_error');result['recallDiagnostics']=recall_observation_snapshot(observation,execution='failed',reason='internal_error')
            self.send_json(500,result)
        finally:
            if observation_token is not None:end_recall_observation(observation_token)

    def do_GET(self): self.dispatch_request()
    def do_POST(self): self.dispatch_request()


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--port', type=int, default=5032)
    ap.add_argument('--state-dir')
    args = ap.parse_args()
    if not 1 <= args.port <= 65535: raise SystemExit('invalid port')
    try:
        app = MemoryApplication(args.root, args.state_dir)
    except StoreFileLockError as error:
        raise SystemExit(str(error)) from None
    server = None
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
        server.daemon_threads = True
        server.app = app
        try: server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt: pass
    finally:
        try:
            if server is not None:
                server.server_close()
        finally:
            app.close()


if __name__ == '__main__': main()
