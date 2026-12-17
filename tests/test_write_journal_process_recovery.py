"""Real forceful process death (SIGKILL/TerminateProcess) and SQLite lease tests; all state lives in temporary roots.

The child protocol uses pipes and explicit barriers, never sockets or models.
Synthetic clocks exercise the real 30-second lease boundary without sleeping.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.utf8_io import popen_utf8
from tests.process_barriers import read_line, kill_owned

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryOrganization import MemoryMaintenance
from core.memory.ReflectionMemory import ReflectionMemory
from core.memory.WriteJournal import WriteJournal

ACCOUNT = "a" * 64
SUBJECT = "b" * 64
SOURCE = "c" * 64
CHAT = "wechat:private:12345"
NOW = 1_800_000_000_000
TEXT = "I started learning French."
ORIGINAL = "Context: " + TEXT + " More context."
SCOPE = {"accountScope": ACCOUNT, "chatKey": CHAT}


def enqueue_body(request="process-request", source=SOURCE):
    return {**SCOPE, "requestId": request, "expectedGeneration": 0,
            "subjectIds": [SUBJECT], "sourceIds": [source], "text": TEXT,
            "observations": [{"subjectId": SUBJECT, "subject": "fixture",
                "sourceId": source, "text": TEXT, "sourceText": TEXT,
                "at": NOW, "role": "user", "timeUnknown": True,
                "originalText": ORIGINAL, "originalLength": len(ORIGINAL),
                "sourceStart": len("Context: "), "truncated": True}]}


def commit_body(claim):
    records = []
    for observation in claim["task"]["observations"]:
        record = dict(observation)
        record["text"] = record.pop("sourceText")
        record["observedAt"] = record.pop("at")
        records.append(record)
    return {**SCOPE, "requestId": claim["requestId"],
            "expectedGeneration": claim["generation"],
            "writeJobId": claim["jobId"], "writeLeaseToken": claim["leaseToken"],
            "items": [{"subjectId": SUBJECT, "subject": "fixture", "kind": "fact",
                "content": TEXT, "sourceIds": claim["task"]["sourceIds"],
                "observedAt": NOW}], "sourceRecords": records}


VIEWS = ('self', 'user', 'third-person', 'hypothetical')
GUIDANCE = 'Check the source before discussing: ' + TEXT
EMPTY_TABLES = (
    'memories', 'sources', 'source_records', 'memory_source_support',
    'memory_claims', 'memory_time', 'episodes', 'episode_facts',
    'memory_supersessions', 'memory_emotions', 'memory_emotion_events',
    'memory_archives', 'memory_clusters', 'memory_cluster_members',
    'memory_reviews', 'memory_inertia', 'memory_gestalts',
    'memory_gestalt_sources', 'requests', 'perspective_requests',
)


class LocalVectors:
    """Fixed numeric vectors exercise persistence and caches without a model."""
    name, dimension, np = 'journal-revoke-fixture', 2, None

    def encode(self, texts):
        return [[1., 0.] for _ in texts]


def snapshot(store):
    db = store._db
    generation = store.stats(SCOPE)['generation']
    reflections = ReflectionMemory(store)
    reads = {}
    for view in VIEWS:
        body = {**SCOPE, 'perspective': view, 'subjectIds': [SUBJECT],
                'expectedGeneration': generation}
        mids = [r[0] for r in db.execute(
            'SELECT id FROM memories WHERE perspective=?', (view,))]
        body['memoryIds'] = mids or ['absent-fixture-memory']
        reads[view] = {
            'recall': store.recall({**body, 'query': TEXT, 'includeSuperseded': True,
                                  'includeArchived': True})['items'],
            'evidence': store.evidence(body)['items'],
            'gestalt': store.gestalt_list(body)['items'],
            'reflection': reflections.select(body)['items'],
        }
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    dump = '\n'.join(db.iterdump())
    return {
        'generation': generation, 'reads': reads,
        'counts': {name: db.execute('SELECT count(*) FROM ' + name).fetchone()[0]
                   for name in EMPTY_TABLES},
        'ftsAvailable': 'memory_fts' in tables,
        'ftsRows': db.execute('SELECT count(*) FROM memory_fts').fetchone()[0]
                   if 'memory_fts' in tables else 0,
        'ftsHits': db.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'French'").fetchone()[0]
                   if 'memory_fts' in tables else 0,
        'reflections': [dict(r) for r in db.execute('SELECT status,content FROM memory_reflections')],
        'jobs': [dict(r) for r in db.execute(
            'SELECT status,payload,worker_id,lease_token,lease_until FROM memory_write_jobs')],
        'cacheEntries': len(store._vector_cache),
        'retainedText': [text for text in (TEXT, ORIGINAL, GUIDANCE) if text in dump],
        'revoked': store.source_status({**SCOPE, 'subjectId': SUBJECT,
                                       'sourceIds': [SOURCE]})['revokedSourceIds'],
        'integrity': db.execute('PRAGMA integrity_check').fetchone()[0],
        'foreignKeys': [tuple(r) for r in db.execute('PRAGMA foreign_key_check')],
    }


def seed_derivatives(store):
    """Populate canonical, cognitive and maintenance data through real operations."""
    db = store._db
    base = db.execute("SELECT id FROM memories WHERE perspective='self' ORDER BY rowid").fetchall()
    mids = [r[0] for r in base]
    items = [dict(r) for r in db.execute(
        "SELECT subject_id AS subjectId,subject,kind,content,slot,confidence,importance "
        "FROM memories WHERE perspective='self' ORDER BY rowid")]
    api = ReflectionMemory(store)
    reflection = None
    for view in VIEWS:
        if view != 'self':
            # Journal workers are self-only. Exercise sibling perspective
            # provenance through a separate ordinary Store on the same temp DB.
            sibling = MemoryStore(store.db_path, now=store.now, embedder=LocalVectors())
            try:
                result = sibling.remember({**SCOPE, 'perspective': view,
                    'expectedGeneration': 0, 'requestId': 'view-' + view,
                    'items': [dict(item, sourceIds=[SOURCE]) for item in items]})
            finally:
                sibling.close()
            view_mids = result['memoryIds']
        else:
            view_mids = mids
        body = {**SCOPE, 'perspective': view, 'expectedGeneration': 0}
        store.gestalt_complete({**body, 'memoryId': view_mids[0]})
        generated = api.generate({**body, 'subjectId': SUBJECT,
                                  'memoryIds': view_mids})['reflection']
        api.admit({**body, 'reflectionId': generated['id']})
        if view == 'self':
            reflection = generated
    store.record_inertia({**SCOPE, 'expectedGeneration': 0, 'eventId': 'fixture-turn',
        'contextKey': 'French', 'items': [{'subjectId': SUBJECT, 'memoryId': mid,
                                          'signal': 'recall'} for mid in mids]})
    maintenance = MemoryMaintenance(store)
    maintenance.cluster({**SCOPE, 'subjectIds': [SUBJECT], 'expectedGeneration': 0})
    maintenance.review({**SCOPE, 'subjectIds': [SUBJECT], 'expectedGeneration': 0})
    # Explicit correction can carry literal source wording; erasure must also
    # cover superseded/candidate reflection content, not just selected guidance.
    corrected = api.correct({**SCOPE, 'expectedGeneration': 0,
        'reflectionId': reflection['id'], 'content': GUIDANCE})['reflection']
    api.admit({**SCOPE, 'expectedGeneration': 1, 'reflectionId': corrected['id']})
    return snapshot(store)


def dispatch(store, journal, operation, command):
    if operation == 'snapshot':
        return snapshot(store)
    if operation == 'derive':
        return seed_derivatives(store)
    if operation == 'revoke':
        return store.revoke_source({**SCOPE, 'subjectId': SUBJECT, 'sourceId': SOURCE,
                                   'expectedGeneration': command.get('generation', 0)})
    if operation == 'finish':
        return journal.finish(command['body'])
    if operation == 'replay':
        ready = journal.pending_chats(SCOPE['accountScope'], [CHAT])
        receipts = []
        while True:
            claims = journal.claim({**SCOPE, 'workerId': 'restarted-offline-worker',
                                    'leaseMs': 30000})['items']
            if not claims:
                break
            # Deterministic extraction replaces only the model; admission,
            # leases, remember, receipts and terminalization are all real.
            receipts.extend(store.remember(commit_body(claim)) for claim in claims)
        return {'pendingChats': ready, 'receipts': receipts}
    raise ValueError('unknown revocation fixture operation')


def _emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def _worker(path, now, startup_stage="immediate", revocation=False):
    """An independent interpreter opens the real store and journal."""
    if startup_stage == "startup":
        _emit({"barrier": "startup"})
        sys.stdin.readline()
    options = {}
    if revocation:
        options = dict(embedder=LocalVectors(), inertia={'enabled': True},
                       gestalt={'enabled': True})
    store = MemoryStore(path, now=lambda: now, **options)
    if startup_stage == "journal":
        _emit({"barrier": "journal"})
        sys.stdin.readline()
    journal = WriteJournal(store)
    _emit({"ready": True})
    try:
        for line in sys.stdin:
            command = json.loads(line)
            try:
                operation = command["operation"]
                if operation == "enqueue":
                    result = journal.enqueue(command["body"])
                elif operation == "claim":
                    result = journal.claim({**SCOPE, "workerId": str(os.getpid()),
                        "leaseMs": 30000})
                elif operation == "remember":
                    barrier = command.get("barrier")
                    if barrier == "before_commit":
                        def trace(sql):
                            if sql == "COMMIT":
                                _emit({"barrier": "before_commit",
                                       "inTransaction": store._db.in_transaction})
                                sys.stdin.readline()
                        store._db.set_trace_callback(trace)
                    elif barrier == "encoder":
                        def encode(texts):
                            _emit({"barrier": "encoder"})
                            sys.stdin.readline()
                            return None, None, []
                        store._encode = encode
                    result = store.remember(command["body"])
                    store._db.set_trace_callback(None)
                    if barrier == "after_commit":
                        _emit({"barrier": "after_commit",
                               "inTransaction": store._db.in_transaction})
                        sys.stdin.readline()
                elif revocation:
                    result = dispatch(store, journal, operation, command)
                else:
                    raise ValueError("unknown operation")
                _emit({"result": result})
            except Exception as error:
                _emit({"error": type(error).__name__, "message": str(error)})
    finally:
        store._db.close()


class _Child:
    def __init__(self, test, path, now=NOW, startup_barrier=False, revocation=False):
        stage = "journal" if startup_barrier == "journal" else "startup" if startup_barrier else "immediate"
        self.process = popen_utf8(
            [sys.executable, "-u", str(Path(__file__).resolve()), "--worker", str(path), str(now),
             stage, "revocation" if revocation else "recovery"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=ROOT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        test.addCleanup(self.close)
        self.test = test
        self.test.assertEqual(self.read(), {"barrier": stage} if startup_barrier else {"ready": True})

    def send(self, operation, **arguments):
        self.process.stdin.write(json.dumps({"operation": operation, **arguments}) + "\n")
        self.process.stdin.flush()

    def read(self):
        line = read_line(self.process)
        if not line:
            self.process.wait(timeout=5)
            self.test.fail("child exited: " + self.process.stderr.read())
        return json.loads(line)

    def call(self, operation, **arguments):
        self.send(operation, **arguments)
        response = self.read()
        self.test.assertNotIn("error", response, response)
        return response["result"]

    def kill(self):
        code = kill_owned(self.process)
        self.test.assertNotEqual(code, 0)

    def release(self):
        self.process.stdin.write("\n")
        self.process.stdin.flush()

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate(timeout=5)



class WriteJournalProcessRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="memory-journal-process-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "memory.sqlite3"

    def inspect(self, memories, sources, requests, status):
        store = MemoryStore(self.path, now=lambda: NOW + 30000)
        self.addCleanup(store._db.close)
        journal = WriteJournal(store)
        self.assertEqual(store._db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(store._db.execute("PRAGMA foreign_key_check").fetchall(), [])
        for table, count in (("memories", memories), ("sources", sources),
                             ("source_records", sources), ("requests", requests)):
            self.assertEqual(store._db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], count, table)
        self.assertEqual(journal.status({**SCOPE, "requestId": "process-request"})["status"], status)
        if sources:
            record = dict(store._db.execute("SELECT * FROM source_records LIMIT 1").fetchone())
            self.assertEqual((record["text"], record["original_text"], record["role"], record["time_unknown"]),
                             (TEXT, ORIGINAL, "user", 1))
            self.assertEqual((record["source_start"], record["source_length"], record["truncated"]),
                             (len("Context: "), len(ORIGINAL), 1))

    def test_sigkill_after_enqueue_recovers_pending_payload_and_provenance(self):
        child = _Child(self, self.path)
        enqueued = child.call("enqueue", body=enqueue_body())
        child.kill()
        restarted = _Child(self, self.path)
        claim = restarted.call("claim")["items"][0]
        self.assertEqual(claim["jobId"], enqueued["jobId"])
        self.assertEqual(claim["task"]["observations"][0]["originalText"], ORIGINAL)
        self.assertTrue(claim["task"]["observations"][0]["timeUnknown"])
        receipt = restarted.call("remember", body=commit_body(claim))
        self.assertEqual(receipt["stored"], 1)
        restarted.kill()
        self.inspect(1, 1, 1, "stored")

    def test_sigkill_with_open_remember_transaction_rolls_back_and_reclaims(self):
        child = _Child(self, self.path)
        child.call("enqueue", body=enqueue_body())
        claim = child.call("claim")["items"][0]
        child.send("remember", body=commit_body(claim), barrier="before_commit")
        self.assertEqual(child.read(), {"barrier": "before_commit", "inTransaction": True})
        child.kill()
        self.inspect(0, 0, 0, "processing")
        restarted = _Child(self, self.path, now=NOW + 30000)
        recovered = restarted.call("claim")["items"][0]
        self.assertEqual(recovered["jobId"], claim["jobId"])
        self.assertEqual(recovered["attempt"], 2)
        self.assertNotEqual(recovered["leaseToken"], claim["leaseToken"])
        restarted.call("remember", body=commit_body(recovered))
        restarted.kill()
        self.inspect(1, 1, 1, "stored")

    def test_sigkill_after_commit_replays_durable_receipt_without_duplicate_fact(self):
        child = _Child(self, self.path)
        child.call("enqueue", body=enqueue_body())
        claim = child.call("claim")["items"][0]
        body = commit_body(claim)
        child.send("remember", body=body, barrier="after_commit")
        self.assertEqual(child.read(), {"barrier": "after_commit", "inTransaction": False})
        child.kill()
        restarted = _Child(self, self.path)
        self.assertEqual(restarted.call("claim")["items"], [])
        receipt = restarted.call("remember", body=body)
        self.assertEqual(receipt["stored"], 1)
        self.assertEqual(restarted.call("remember", body=body), receipt)
        duplicate = restarted.call("enqueue", body=enqueue_body())
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["status"], "stored")
        restarted.kill()
        self.inspect(1, 1, 1, "stored")

    def test_concurrent_process_claim_is_exclusive_and_fact_dedup_is_atomic(self):
        first = _Child(self, self.path)
        second = _Child(self, self.path)
        first.call("enqueue", body=enqueue_body())
        first.send("claim")
        second.send("claim")
        claims = [child.read()["result"]["items"] for child in (first, second)]
        self.assertEqual(sorted(map(len, claims)), [0, 1])
        winner = first if claims[0] else second
        other = second if claims[0] else first
        claimed = (claims[0] or claims[1])[0]
        other.call("enqueue", body=enqueue_body("other-request", "d" * 64))
        other_claim = other.call("claim")["items"][0]
        winner.send("remember", body=commit_body(claimed))
        other.send("remember", body=commit_body(other_claim))
        responses = [child.read() for child in (winner, other)]
        for response in responses:
            self.assertNotIn("error", response, response)
        self.assertEqual(sum(response["result"]["stored"] for response in responses), 1)
        self.assertEqual(responses[0]["result"]["memoryIds"], responses[1]["result"]["memoryIds"])
        first.kill()
        second.kill()
        self.inspect(1, 2, 2, "stored")

    def test_old_process_cannot_commit_after_expired_lease_takeover(self):
        old = _Child(self, self.path)
        old.call("enqueue", body=enqueue_body())
        old_claim = old.call("claim")["items"][0]
        old.send("remember", body=commit_body(old_claim), barrier="encoder")
        self.assertEqual(old.read(), {"barrier": "encoder"})
        replacement = _Child(self, self.path, now=NOW + 30000)
        new_claim = replacement.call("claim")["items"][0]
        self.assertNotEqual(old_claim["leaseToken"], new_claim["leaseToken"])
        old.release()
        rejected = old.read()
        self.assertEqual(rejected["error"], "ValueError")
        self.assertIn("stale write lease", rejected["message"])
        replacement.call("remember", body=commit_body(new_claim))
        old.kill()
        replacement.kill()
        self.inspect(1, 1, 1, "stored")

    def test_simultaneous_fresh_store_and_journal_initialization(self):
        for attempt in range(5):
            with self.subTest(attempt=attempt):
                fresh_path = self.path.parent / ("fresh-" + str(attempt)) / "memory.sqlite3"
                first = _Child(self, fresh_path, startup_barrier=True)
                second = _Child(self, fresh_path, startup_barrier=True)
                first.release()
                second.release()
                self.assertEqual(first.read(), {"ready": True})
                self.assertEqual(second.read(), {"ready": True})
                first.call("enqueue", body=enqueue_body())
                self.assertEqual(len(second.call("claim")["items"]), 1)
                first.kill()
                second.kill()
                store = MemoryStore(fresh_path, now=lambda: NOW)
                try:
                    self.assertEqual(store._db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    store._db.close()

    def test_simultaneous_fresh_journal_initialization(self):
        for attempt in range(5):
            with self.subTest(attempt=attempt):
                fresh_path = self.path.parent / ("journal-" + str(attempt)) / "memory.sqlite3"
                first = _Child(self, fresh_path, startup_barrier="journal")
                second = _Child(self, fresh_path, startup_barrier="journal")
                first.release()
                second.release()
                self.assertEqual(first.read(), {"ready": True})
                self.assertEqual(second.read(), {"ready": True})
                first.call("enqueue", body=enqueue_body())
                self.assertEqual(len(second.call("claim")["items"]), 1)
                first.kill()
                second.kill()



class WriteJournalSourceRevocationRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='journal-source-revocation-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'state' / 'memory.sqlite3'

    def child(self, **kw):
        return _Child(self, self.path, revocation=True, **kw)

    def assert_erased(self, child, *, generation=1, job_status='cancelled', reflections=False):
        state = child.call('snapshot')
        self.assertEqual(state['generation'], generation)
        self.assertEqual(state['revoked'], [SOURCE])
        self.assertEqual(state['integrity'], 'ok')
        self.assertEqual(state['foreignKeys'], [])
        self.assertEqual(state['retainedText'], [])
        for table in EMPTY_TABLES:
            self.assertEqual(state['counts'][table], 0, table)
        self.assertTrue(state['ftsAvailable'], 'fixture must exercise a real FTS table')
        self.assertEqual(state['ftsRows'], 0)
        self.assertEqual(state['ftsHits'], 0)
        self.assertEqual(state['cacheEntries'], 0)
        for view in VIEWS:
            for channel, items in state['reads'][view].items():
                self.assertEqual(items, [], (view, channel))
        self.assertEqual(state['jobs'], [{'status': job_status, 'payload': None,
            'worker_id': None, 'lease_token': None, 'lease_until': None}])
        # Keep the established reflection tombstone contract, with no guidance.
        self.assertEqual(bool(state['reflections']), reflections)
        for row in state['reflections']:
            self.assertEqual(row, {'status': 'revoked', 'content': ''})

    def assert_replay_empty(self, child):
        self.assertEqual(child.call('replay'), {'pendingChats': [], 'receipts': []})

    def assert_late_writes_fenced(self, child, claim=None, *, generation=1):
        if claim:
            body = commit_body(claim)
            rejected = child.call('remember', body=body)
            self.assertTrue(rejected['stale'])
            self.assertEqual(rejected['stored'], 0)
            # Even rebasing an old worker's generation cannot revive its lease.
            child.send('remember', body={**body, 'expectedGeneration': generation})
            response = child.read()
            self.assertEqual(response.get('error'), 'ValueError', response)
            self.assertIn('stale write lease', response['message'])
        for request in ('process-request', 'new-revoked-request'):
            result = child.call('enqueue', body={**enqueue_body(request),
                                                'expectedGeneration': generation})
            self.assertTrue(result['sourceRevoked'])
            self.assertEqual(result['status'], 'cancelled')

    def test_revoke_queued_and_leased_sources_before_restart_replay(self):
        state_dir = self.path.parent
        for status in ('pending', 'processing', 'retry_wait'):
            with self.subTest(status=status):
                self.path = state_dir / status / 'memory.sqlite3'
                writer = self.child()
                self.assertEqual(writer.call('enqueue', body=enqueue_body())['status'], 'pending')
                claim = None
                if status != 'pending':
                    claim = writer.call('claim')['items'][0]
                    if status == 'retry_wait':
                        writer.call('finish', body={**SCOPE, 'jobId': claim['jobId'],
                            'leaseToken': claim['leaseToken'], 'expectedGeneration': 0,
                            'status': 'retry_wait', 'errorCode': 'temporary'})
                before = writer.call('snapshot')
                self.assertEqual(before['jobs'][0]['status'], status)
                self.assertIn(ORIGINAL, before['jobs'][0]['payload'])
                self.assertTrue(writer.call('revoke')['sourceRevoked'])
                self.assert_erased(writer)
                writer.kill()
                restarted = self.child(now=NOW + 30000)
                self.assert_replay_empty(restarted)
                self.assert_late_writes_fenced(restarted, claim)
                self.assert_erased(restarted)
                restarted.kill()

    def test_nonrevoked_pending_write_actually_replays_after_sigkill(self):
        writer = self.child()
        writer.call('enqueue', body=enqueue_body())
        writer.kill()
        restarted = self.child(now=NOW + 30000)
        replay = restarted.call('replay')
        self.assertEqual(replay['pendingChats'], [SCOPE['chatKey']])
        self.assertEqual(len(replay['receipts']), 1)
        self.assertEqual(replay['receipts'][0]['stored'], 1)
        state = restarted.call('snapshot')
        for table in ('memories', 'sources', 'source_records', 'requests'):
            self.assertEqual(state['counts'][table], 1, table)
        self.assertEqual(state['jobs'][0]['status'], 'stored')
        self.assertIsNone(state['jobs'][0]['payload'])
        self.assertIn(ORIGINAL, state['retainedText'])
        self.assertTrue(state['reads']['self']['recall'])
        self.assertTrue(state['reads']['self']['evidence'])

    def test_revoke_while_encoder_is_pending_then_kill_and_replay(self):
        writer = self.child()
        writer.call('enqueue', body=enqueue_body())
        claim = writer.call('claim')['items'][0]
        writer.send('remember', body=commit_body(claim), barrier='encoder')
        self.assertEqual(writer.read(), {'barrier': 'encoder'})
        revoker = self.child()
        self.assertTrue(revoker.call('revoke')['sourceRevoked'])
        self.assert_erased(revoker)
        # Kill the genuinely in-flight writer, with no graceful store close.
        writer.kill()
        revoker.kill()
        restarted = self.child(now=NOW + 30000)
        self.assert_replay_empty(restarted)
        self.assert_late_writes_fenced(restarted, claim)
        self.assert_erased(restarted)

    def test_revoke_after_commit_before_receipt_then_kill_and_replay(self):
        writer = self.child()
        queued = enqueue_body()
        source_text = TEXT + ' 2026-10-24 with companions'
        original = 'Context: ' + source_text + ' More context.'
        queued['observations'][0].update(sourceText=source_text,
            originalText=original, originalLength=len(original))
        writer.call('enqueue', body=queued)
        claim = writer.call('claim')['items'][0]
        body = commit_body(claim)
        body['items'][0]['kind'] = 'event'
        body['items'].append({**body['items'][0], 'kind': 'event',
            'content': source_text, 'slot': 'study_language'})
        writer.send('remember', body=body, barrier='after_commit')
        self.assertEqual(writer.read(), {'barrier': 'after_commit', 'inTransaction': False})
        revoker = self.child()
        before = revoker.call('derive')
        # Positive controls make erasure of every derived family meaningful.
        for table in ('memories', 'sources', 'source_records', 'memory_source_support',
                      'requests', 'perspective_requests', 'memory_time', 'episodes',
                      'episode_facts', 'memory_inertia', 'memory_gestalts',
                      'memory_gestalt_sources', 'memory_clusters',
                      'memory_cluster_members', 'memory_reviews'):
            self.assertGreater(before['counts'][table], 0, table)
        self.assertGreater(before['cacheEntries'], 0)
        self.assertGreater(before['ftsRows'], 0)
        self.assertGreater(before['ftsHits'], 0)
        self.assertTrue(any(row['content'] for row in before['reflections']))
        self.assertEqual(before['jobs'][0]['status'], 'stored')
        self.assertEqual(before['generation'], 1)
        self.assertTrue(revoker.call('revoke', generation=1)['sourceRevoked'])
        self.assert_erased(revoker, generation=2, job_status='stored', reflections=True)
        writer.kill()
        revoker.kill()
        restarted = self.child(now=NOW + 30000)
        self.assert_replay_empty(restarted)
        self.assert_late_writes_fenced(restarted, claim, generation=2)
        self.assert_erased(restarted, generation=2, job_status='stored', reflections=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        _worker(sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else "immediate",
                len(sys.argv) > 5 and sys.argv[5] == "revocation")
    else:
        unittest.main()
