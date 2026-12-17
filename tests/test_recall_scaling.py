"""SQL growth, bounded projections, housekeeping and generic storage regressions."""
from pathlib import Path
import tempfile
import threading
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore
from core.memory.CognitiveSupport import recall_sources_batch
from tests.experiments.recall_scale import seed, SCOPE, ROOT
import tests.test_v23_api as api


class RecallScalingTests(unittest.TestCase):
    def test_daily_scope_query_count_does_not_grow_per_memory(self):
        counts=[]
        for size in (1000,3000):
            with tempfile.TemporaryDirectory(dir=ROOT/'runtime/test-data') as directory:
                store=MemoryStore(Path(directory)/'synthetic.sqlite3')
                try:
                    seed(store,size)
                    statements=[];store._db.set_trace_callback(statements.append)
                    result=store.recall({**SCOPE,'query':'论文','limit':8})
                    store._db.set_trace_callback(None)
                    counts.append(sum(not q.startswith('--') for q in statements))
                    self.assertEqual(len(result['items']),8)
                    self.assertTrue(result['budgetExhausted'])
                    body_queries=[q for q in statements if q.startswith('SELECT rowid,id,account')]
                    self.assertEqual(len(body_queries),1)
                    self.assertIn('id IN (',body_queries[0])
                    self.assertLess(counts[-1],90)  # structural SQL budget, NOT wall-clock
                finally:store.close()
        self.assertEqual(counts[0],counts[1])

    def test_batch_provenance_cannot_cross_subject_or_view(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'runtime/test-data') as directory:
            store=MemoryStore(Path(directory)/'synthetic.sqlite3')
            try:
                seed(store,1); row=store._db.execute('SELECT id,subject_id FROM memories').fetchone()
                self.assertTrue(recall_sources_batch(store,SCOPE['accountScope'],SCOPE['chatKey'],[row],'self')[row['id']])
                for subject,view in [('c'*64,'self'),('b'*64,'user')]:
                    self.assertFalse(recall_sources_batch(store,SCOPE['accountScope'],SCOPE['chatKey'],
                        [{'id':row['id'],'subject_id':subject}],view)[row['id']])
            finally:store.close()
        # A read-only pre-perspective artifact stays self-only, never auto-migrated.
        db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
        try:
            db.executescript('CREATE TABLE memories(id,account,chat,subject_id);'
                'CREATE TABLE sources(memory_id,account,chat,subject_id,source_id);'
                'CREATE TABLE source_records(account,chat,subject_id,source_id);'
                'CREATE TABLE source_record_tombstones(account,chat,subject_id,source_id);'
                "INSERT INTO memories VALUES('m','a','c','s');INSERT INTO sources VALUES('m','a','c','s','legacy');")
            facade=SimpleNamespace(_db=db)
            self.assertTrue(recall_sources_batch(facade,'a','c',[{'id':'m','subject_id':'s'}],'self')['m'])
            self.assertFalse(recall_sources_batch(facade,'a','c',[{'id':'m','subject_id':'s'}],'user')['m'])
        finally:db.close()

    def test_non_wechat_partitions_work_without_a_channel_configuration(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'runtime/test-data') as directory:
            store=MemoryStore(Path(directory)/'synthetic.sqlite3')
            try:
                scope={**SCOPE,'chatKey':'qq:private:synthetic'}
                store.remember({**scope,'requestId':'generic','expectedGeneration':0,'items':[
                    {'subjectId':'b'*64,'subject':'Synthetic','kind':'fact','content':'generic host fact','sourceIds':['c'*64]}]})
                self.assertTrue(store.recall({**scope,'query':'generic'})['items'])
                self.assertFalse(store.recall({**scope,'chatKey':'cli:project:notes','query':'generic'})['items'])
            finally:store.close()


class RequestMaintenanceTests(unittest.TestCase):
    setUp=api.V2ApiTests.setUp
    call=api.V2ApiTests.call
    capabilities=api.V2ApiTests.capabilities
    save=api.V2ApiTests.save
    payload=api.V2ApiTests.payload

    def test_warm_requests_do_not_sweep_or_stat_models(self):
        self.save();self.capabilities()
        runtime=next(iter(self.app.v2.runtimes.values()));runtime.maintenance.close()
        with patch.object(runtime,'prune_retention',side_effect=AssertionError('request sweep')), \
             patch.object(runtime,'expire_candidates',side_effect=AssertionError('request expiry sweep')), \
             patch('core.memory.StoreFactory.embedding_signature',side_effect=AssertionError('request model stat')):
            self.assertEqual(self.call('recall',{'query':'合成'})[0],200)
            self.assertEqual(self.capabilities()[0],200)

    def test_busy_publication_defers_background_maintenance(self):
        self.save(); runtime=next(iter(self.app.v2.runtimes.values()));runtime.maintenance.close()
        result=[]
        with runtime.gate:
            thread=threading.Thread(target=lambda:result.append(runtime.maintenance.run_once()))
            thread.start();thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(result,[False])

    def test_background_model_signature_is_computed_outside_both_locks(self):
        self.save();runtime=next(iter(self.app.v2.runtimes.values()));runtime.maintenance.close()
        from core.memory.StoreFactory import embedding_signature
        def signature(*args):
            self.assertFalse(runtime.gate._is_owned())
            self.assertFalse(runtime.store._lock._is_owned())
            return embedding_signature(*args)
        with patch('core.memory.StoreFactory.embedding_signature',side_effect=signature):
            self.assertTrue(runtime.maintenance.run_once())
