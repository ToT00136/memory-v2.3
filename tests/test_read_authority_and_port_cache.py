"""Read authority is part of the port contract; no real data/providers/services."""
from contextlib import nullcontext
from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock, patch
import unittest

from core.memory.ports import ReadPort
from core.memory.MemoryRecall import recall_from_store
from core.memory.MemoryStore import MemoryStore
from core.memory.IdentityConstitution import IdentityDenied
from tests.test_operation_ports_and_view_balance import EmptyConnection


def fake_port(authorize):
    return ReadPort(
        connection=EmptyConnection(), mutex=nullcontext(), scope=lambda body:('owner','partition'),
        perspective=lambda body:'self', generation=lambda a,c:0,
        query_vector=lambda query:None, sources=lambda *args:{}, source_references=lambda *args:[],
        clock=lambda:1800000000000, vector_cache={}, has_fts=False, embedder=None,
        semantic_threshold=.55, half_life_days=14., max_limit=12, authorize=authorize)


class ReadAuthorityTests(unittest.TestCase):
    def test_authorizer_is_required_not_an_implicit_allow(self):
        from dataclasses import fields
        port=fake_port(lambda *args:None)
        arguments={field.name:getattr(port,field.name) for field in fields(ReadPort) if field.name!='authorize'}
        with self.assertRaisesRegex(TypeError, 'authorize'):
            ReadPort(**arguments)

    def test_direct_engine_denial_precedes_generation_or_queries(self):
        authority=Mock(side_effect=IdentityDenied('synthetic_denied'))
        generation=Mock(side_effect=AssertionError('generation must not run'))
        port=replace(fake_port(authority),generation=generation)
        with patch.object(port.connection,'execute',side_effect=AssertionError('query must not run')):
            with self.assertRaises(IdentityDenied):
                recall_from_store(port,{'query':'synthetic'})
        authority.assert_called_once()
        self.assertEqual(authority.call_args.args[2],'read')
        generation.assert_not_called()
        self.assertEqual(port.connection.commits,0)

    def test_direct_engine_rechecks_authority_even_for_an_empty_result(self):
        authority=Mock(side_effect=[None,IdentityDenied('synthetic_revoked')])
        port=fake_port(authority)
        with self.assertRaises(IdentityDenied):
            recall_from_store(port,{'query':'synthetic','expectedGeneration':0})
        self.assertEqual(authority.call_count,2)

    def test_retained_managed_port_denies_after_identity_retirement(self):
        from tests.test_managed_binding_memory import Fixture,A,C,H
        fixture=Fixture()
        try:
            port=fixture.s._read_port()
            body=fixture.body(query='Rust')
            self.assertTrue(recall_from_store(port,body)['items'])  # Direct engine, NOT Store.recall decorator.
            row=fixture.i.instance(A,C,H('A'))
            fixture.i.transition(fixture.body(logicalId=H('A'),state='retired',expectedIdentityRevision=row['revision']))
            self.assertIs(fixture.s._read_port(),port)
            with self.assertRaises(IdentityDenied):recall_from_store(port,body)
        finally:fixture.close()


class ReadPortCacheTests(unittest.TestCase):
    def test_unchanged_operations_reuse_one_slotted_port_with_dynamic_callbacks(self):
        store=MemoryStore(':memory:')
        try:
            import core.memory.MemoryStore as store_module
            with patch.object(store_module,'ReadPort',wraps=ReadPort) as constructor:
                first=store._read_port()
                for _ in range(100):self.assertIs(store._read_port(),first)
                self.assertEqual(constructor.call_count,1)
            self.assertFalse(hasattr(first,'__dict__'))
            with self.assertRaises(FrozenInstanceError):first.max_limit=99
            store.now=lambda:123
            self.assertEqual(first.clock(),123)
            with patch('core.memory.IdentityConstitution.guard',side_effect=IdentityDenied('live callback')):
                with self.assertRaises(IdentityDenied):first.authorize('a'*64,'cli:test','read',{})
        finally:store.close()
        self.assertIsNone(store._read_port_cache)

    def test_port_settings_and_object_changes_invalidate_the_cache(self):
        from memory_core.contract import V2Contract
        store=MemoryStore(':memory:')
        try:
            previous=store._read_port()
            for field,value in [('embedder',object()),('contract',V2Contract()),('semantic_threshold',.7),
                                ('half_life_days',30.),('_has_fts',not store._has_fts),('inertia',object()),('_vector_cache',{})]:
                setattr(store,field,value)
                current=store._read_port()
                self.assertIsNot(current,previous,field)
                self.assertIs(store._read_port(),current)
                previous=current
        finally:store.close()
