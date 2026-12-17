"""Synthetic offline Python repository fixtures for the optional AST extension."""
import json
import os
import pathlib
import tempfile
import unittest

from memory_service.security import APIError
from plugins.ast import ASTPlugin, PythonAdapter

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCOPE = {'tenantId': 'test', 'workspaceId': 'workspace', 'namespace': 'code'}
PRINCIPAL = {'principalId': 'synthetic-indexer', 'grants': [{'scope': SCOPE,
    'capabilities': ['ast:read', 'ast:index', 'ast:snapshot'], 'subjectIds': ['repo:fixture'], 'repoIds': ['fixture']}]}


class ASTFixture(unittest.TestCase):
    def setUp(self):
        (ROOT / 'runtime/test-data').mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'runtime/test-data')
        self.addCleanup(self.temp.cleanup)
        self.base = pathlib.Path(self.temp.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.revoked = set()
        self.registered = []
        self.plugin = ASTPlugin(self.base / 'index.sqlite3', [{'scope': SCOPE, 'repoId': 'fixture', 'root': str(self.repo)}],
            source_visible=lambda scope, ref: ref['sourceId'] not in self.revoked,
            register_sources=lambda scope, refs: self.registered.extend(refs))
        self.addCleanup(self.plugin.close)
        self.version = 0

    def write(self, path, content):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())

    def call(self, operation, **body):
        return getattr(self.plugin, operation)({'scope': SCOPE, 'repoId': 'fixture', **body}, PRINCIPAL)

    def index(self, **body):
        result = self.call('index', expectedIndexGeneration=self.version,
            idempotencyKey='index-' + str(self.version), **body)
        self.version = result['indexGeneration']
        self.current = result
        return result

    def find(self, name, **body):
        return self.call('code_query', qualifiedName=name, **body)['items']

    def refs(self, name, **body):
        return self.call('query_refs', qualifiedName=name, **body)

    def assert_code(self, code, operation, **body):
        with self.assertRaises(APIError) as raised:
            self.call(operation, **body)
        self.assertEqual(raised.exception.code, code)


class PythonStructureTests(ASTFixture):
    def test_alias_callers_exclude_unrelated_same_name(self):
        self.write('api.py', 'def send(value):\n return value\n')
        self.write('other.py', 'def send(value):\n return value * 2\ndef unrelated():\n return send(9)\n')
        self.write('client.py', 'from api import send as deliver\ndef client():\n return deliver(3)\n')
        self.index()
        result = self.refs('api.send', relations=['calls'])
        self.assertEqual(result['targetStatus'], 'resolved')
        self.assertEqual([e['path'] for e in result['edges']], ['client.py'])
        self.assertEqual(result['edges'][0]['bindingResolution'], 'exact')

    def test_relative_package_reexport_and_module_alias(self):
        self.write('pkg/__init__.py', 'from .api import send\n')
        self.write('pkg/api.py', 'def send(value):\n return value\n')
        self.write('client.py', 'import pkg as p\ndef client():\n return p.send(3)\n')
        self.index()
        self.assertEqual(len(self.refs('pkg.api.send', relations=['calls'])['edges']), 1)

    def test_nested_scope_and_capture(self):
        self.write('mod.py', '''RATE = 3
def outer(scale):
 def inner(amount):
  return scale * amount * RATE
 return inner(2)
def other():
 def inner(amount):
  return amount
 return inner(3)
''')
        self.index()
        result = self.refs('mod.outer.inner', relations=['calls'])
        self.assertEqual(len(result['edges']), 1)
        dependencies = self.refs('mod.outer.inner', direction='outgoing', relations=['reads', 'captures'])
        self.assertTrue(any(e['relation'] == 'captures' for e in dependencies['edges']))
        self.assertEqual(self.refs('inner')['targetStatus'], 'ambiguous')

    def test_class_scope_is_not_enclosing_function_scope(self):
        self.write('mod.py', '''def send():
 return 1
class C:
 def send():
  return 2
 def method(self):
  return send()
''')
        self.index()
        self.assertEqual(len(self.refs('mod.send', relations=['calls'])['edges']), 1)
        self.assertEqual(len(self.refs('mod.C.send', relations=['calls'])['edges']), 0)

    def test_dynamic_dispatch_is_unresolved(self):
        self.write('mod.py', 'def send():\n return 1\ndef run(obj):\n return obj.send()\n')
        self.index()
        result = self.refs('mod.send', relations=['calls'])
        self.assertEqual(result['edges'], [])
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(any(e['diagnostic'] == 'dynamic_dispatch' for e in result['unresolved']))

    def test_callable_parameter_not_mistaken_for_function_target(self):
        self.write('mod.py', 'def f(callback):\n return callback()\n')
        self.index()
        result = self.refs('mod.f', direction='outgoing', relations=['calls'])
        self.assertEqual(result['edges'][0]['resolution'], 'unresolved')

    def test_comment_docstring_definition_and_annotation_regions(self):
        self.write('mod.py', '''# pretend send(100)
def seed():
 return 3
def f(value: int = seed()):
 """send(20) is documentation"""
 return value
''')
        self.index()
        callers = self.refs('mod.seed', relations=['calls'])
        self.assertEqual(len(callers['edges']), 1)
        self.assertEqual(callers['edges'][0]['executionPhase'], 'definition_time')
        regions = self.call('code_query', qualifiedName='mod', tags=['comment', 'docstring', 'declaration', 'definition_time_logic', 'annotation', 'implementation'])['items'][0]['regions']
        self.assertEqual({r['tag'] for r in regions}, {'comment', 'docstring', 'declaration', 'definition_time_logic', 'annotation', 'implementation'})

    def test_decorator_preserves_unknown_runtime_target(self):
        self.write('mod.py', 'def deco(f):\n return f\n@deco\ndef f():\n return 1\nf()\n')
        self.index()
        edge = self.refs('mod.f', relations=['calls'])['edges'][0]
        self.assertEqual(edge['bindingResolution'], 'exact')
        self.assertEqual(edge['runtimeResolution'], 'unknown')

    def test_global_nonlocal_and_comprehension_bindings(self):
        self.write('mod.py', '''counter = 0
def outer(value):
 def inner():
  global counter
  nonlocal value
  counter += 1
  value += 2
  return [value * item for item in [1,2]]
 return inner
''')
        self.index()
        global_refs = self.refs('mod.counter', relations=['reads', 'writes'])
        self.assertTrue(any(e['relation'] == 'writes' for e in global_refs['edges']))
        self.assertTrue(any(e['relation'] == 'reads' for e in global_refs['edges']))

    def test_unicode_crlf_byte_ranges(self):
        self.write('mod.py', '# 😀\r\ndef 调用(值):\r\n return 值\r\ndef run():\r\n return 调用("汉字")\r\n')
        self.index()
        edge = self.refs('mod.调用', relations=['calls'])['edges'][0]
        raw = (self.repo / 'mod.py').read_bytes()
        span = edge['evidence']['range']
        self.assertEqual(raw[span['startByte']:span['endByte']].decode(), '调用("汉字")')
        self.assertEqual(span['startColumn'], 9)

    def test_non_utf8_source_decoding(self):
        self.write('mod.py', '# coding: latin-1\n# café\ndef café():\n return 1\ncafé()\n'.encode('latin-1'))
        self.index()
        item = self.find('mod.café')[0]
        self.assertIn('def café', item['content'])
        self.assertEqual(len(self.refs('mod.café', relations=['calls'])['edges']), 1)

    def test_conditional_imports_remain_unresolved(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.write('mod.py', 'if TYPE_CHECKING:\n from api import send\ndef f():\n return send()\n')
        self.index()
        self.assertEqual(self.refs('api.send', relations=['calls'])['edges'], [])
        self.assertEqual(self.refs('api.send', relations=['calls'])['status'], 'partial')


class SnapshotAndImpactTests(ASTFixture):
    def test_freeze_is_immutable_and_can_be_indexed_later(self):
        self.write('api.py', 'def send():\n return 1\n')
        frozen = self.call('create_snapshot', mode='freeze', idempotencyKey='freeze')
        self.assertNotIn('indexGeneration', frozen)
        self.assertEqual(frozen['indexStatus'], 'pending')
        self.write('api.py', 'def send():\n return 2\n')
        result = self.index(snapshotId=frozen['snapshotId'])
        self.assertIn('return 1', self.find('api.send')[0]['content'])
        self.assertEqual(self.call('get_job', jobId=result['jobId'])['status'], 'succeeded')

    def test_incremental_reconciles_missed_events_and_same_shape_rename(self):
        self.write('api.py', 'def one():\n return 1\ndef two():\n return 2\n')
        self.write('client.py', 'from api import one\ndef f():\n return one()\n')
        self.index()
        self.write('client.py', 'from api import two\ndef f():\n return two()\n')
        result = self.index(changedFiles=[])
        self.assertEqual(result['filesParsed'], 1)
        self.assertEqual(result['filesReused'], 1)
        self.assertEqual(self.refs('api.one', relations=['calls'])['edges'], [])
        self.assertEqual(len(self.refs('api.two', relations=['calls'])['edges']), 1)

    def test_parse_failure_does_not_publish_mixed_generation(self):
        self.write('api.py', 'def one():\n return 1\n')
        initial = self.index()
        self.write('api.py', 'def one(:\n')
        self.assert_code('ast_parse_failed', 'index', expectedIndexGeneration=1, idempotencyKey='bad')
        self.assertIn('return 1', self.find('api.one')[0]['content'])
        self.assertEqual(self.call('code_query')['indexGeneration'], initial['indexGeneration'])

    def test_generation_and_idempotency_conflicts(self):
        self.write('api.py', 'def one():\n return 1\n')
        first = self.index()
        repeated = self.call('index', expectedIndexGeneration=0, idempotencyKey='index-0')
        self.assertEqual(first['indexGeneration'], repeated['indexGeneration'])
        self.assert_code('idempotency_key_reused', 'index', expectedIndexGeneration=0, idempotencyKey='index-0', mode='full')
        self.assert_code('index_generation_conflict', 'index', expectedIndexGeneration=0, idempotencyKey='new')

    def test_signature_impact_reports_calls_import_alias_and_transitive_dependency(self):
        self.write('api.py', 'def send(value):\n return value\n')
        self.write('client.py', 'from api import send as deliver\ndef first():\n return deliver(1)\ndef second():\n return first()\n')
        version = self.index()
        result = self.call('impact', baseSnapshotId=version['snapshotId'], baseIndexGeneration=1,
            qualifiedName='api.send', proposedSignature={'parameters': [
                {'name': 'value', 'kind': 'positional_or_keyword', 'required': True},
                {'name': 'scope', 'kind': 'keyword_only', 'required': True}]})
        self.assertTrue(any('missing_required_keyword:scope' in c['reasons'] for c in result['confirmedAffected']))
        self.assertTrue(any(c['depth'] == 2 for c in result['potentiallyAffected']))
        self.assertNotIn('targetSnapshotId', result)

    def test_impact_star_arguments_potential_and_bounded_frontier(self):
        self.write('api.py', 'def send(value):\n return value\ndef f(*args):\n return send(*args)\n')
        version = self.index()
        args = dict(baseSnapshotId=version['snapshotId'], baseIndexGeneration=1, qualifiedName='api.send',
            proposedSignature={'parameters': [{'name': 'x', 'kind': 'positional_only', 'required': True}]})
        result = self.call('impact', **args)
        self.assertTrue(result['potentiallyAffected'])
        limited = self.call('impact', **args, maxDepth=0)
        self.assertTrue(limited['truncated'])
        self.assertTrue(limited['frontier'])
        self.assertIsNone(limited['nextCursor'])

    def test_signature_posonly_and_keyword_rename(self):
        self.write('api.py', 'def send(value):\n return value\nsend(value=3)\n')
        version = self.index()
        result = self.call('impact', baseSnapshotId=version['snapshotId'], baseIndexGeneration=1,
            qualifiedName='api.send', proposedSignature={'parameters': [{'name': 'value', 'kind': 'positional_only', 'required': True}]})
        self.assertIn('unknown_keyword', result['confirmedAffected'][0]['reasons'])

    def test_diff_distinguishes_comment_declaration_and_implementation(self):
        self.write('api.py', '# old\ndef send(value):\n """old doc"""\n return value\n')
        old = self.index()
        self.write('api.py', '# new\ndef send(value, extra=0):\n """new doc"""\n return value + extra\n')
        new = self.index()
        result = self.call('snapshot_diff', baseSnapshotId=old['snapshotId'], baseIndexGeneration=1,
            targetSnapshotId=new['snapshotId'], targetIndexGeneration=2)
        types = {t for change in result['changes'] for t in change['changes']}
        self.assertTrue({'comment_changed', 'docstring_changed', 'declaration_changed', 'implementation_changed'} <= types)

    def test_published_snapshot_label_is_immutable(self):
        self.write('api.py', 'def send():\n return 1\n')
        first = self.index()
        self.call('create_snapshot', mode='published-generation', indexGeneration=1, label='release', idempotencyKey='label-1')
        self.write('api.py', 'def send():\n return 2\n')
        self.index()
        self.assert_code('snapshot_label_conflict', 'create_snapshot', mode='published-generation', indexGeneration=2, label='release', idempotencyKey='label-2')


class ASTSecurityAndRetrievalTests(ASTFixture):
    def test_sources_registered_without_raw_code(self):
        self.write('api.py', 'def send():\n return "synthetic data"\n')
        self.index()
        self.assertTrue(self.registered)
        self.assertNotIn('synthetic data', json.dumps(self.registered))
        self.assertEqual(self.registered[0]['sourceRef']['subjectId'], 'repo:fixture')

    def test_scope_and_repo_grants_are_required(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.index()
        with self.assertRaises(APIError):
            self.plugin.code_query({'scope': {**SCOPE, 'workspaceId': 'other'}, 'repoId': 'fixture'}, PRINCIPAL)
        with self.assertRaises(APIError):
            self.plugin.code_query({'scope': SCOPE, 'repoId': 'fixture'}, {'principalId': 'other', 'grants': []})

    def test_unsafe_paths_and_symlinks_are_rejected(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.assert_code('invalid_request', 'index', expectedIndexGeneration=0, idempotencyKey='path', changedFiles=['../secret.py'])
        if os.name == 'nt':
            from tests.workspace_temp import directory_link
            target = self.base / 'outside'
            target.mkdir()
            (target / 'api.py').write_text('def outside(): pass\n', encoding='utf-8')
            directory_link(self.repo / 'link', target)
        else:
            (self.repo / 'link.py').symlink_to(self.base / 'outside.py')
        self.assert_code('unsafe_repository_path', 'index', expectedIndexGeneration=0, idempotencyKey='link')

    def test_ignored_secret_and_cache_directories_not_indexed(self):
        self.write('.venv/bad.py', 'this is not python syntax !!!!')
        self.write('.env.hidden.py', 'bad syntax !!!')
        self.write('api.py', 'def send():\n return 1\n')
        result = self.index()
        self.assertEqual(result['coverageDetails']['filesIndexed'], 1)

    def test_source_code_is_never_executed(self):
        marker = self.base / 'must-not-exist'
        self.write('api.py', f'open({str(marker)!r}, "w").write("executed")\n')
        self.index()
        self.assertFalse(marker.exists())

    def test_revocation_blocks_refs_code_evidence_snapshots_and_diff_before_cleanup(self):
        self.write('api.py', 'def send():\n return 1\nsend()\n')
        old = self.index()
        symbol = self.find('api.send')[0]
        evidence = symbol['evidence']['evidenceId']
        ref = symbol['sourceRef']
        self.write('api.py', 'def send():\n return 2\nsend()\n')
        new = self.index()
        self.revoked.add(ref['sourceId'])
        self.assertEqual(self.call('code_query', snapshotId=old['snapshotId'], indexGeneration=1)['items'], [])
        self.assertEqual(self.call('evidence', snapshotId=old['snapshotId'], indexGeneration=1, evidenceIds=[evidence], includeOriginal=True)['items'], [])
        self.assertEqual(self.refs('api.send', snapshotId=old['snapshotId'], indexGeneration=1)['targetStatus'], 'not_found')
        self.assert_code('snapshot_unavailable', 'get_snapshot', snapshotId=old['snapshotId'])
        diff = self.call('snapshot_diff', baseSnapshotId=old['snapshotId'], baseIndexGeneration=1,
            targetSnapshotId=new['snapshotId'], targetIndexGeneration=2)
        self.assertEqual(diff['changes'], [])
        self.assertTrue(diff['coverageGap'])
        first = self.plugin.purge_sources(SCOPE, [ref])
        second = self.plugin.purge_sources(SCOPE, [ref])
        self.assertEqual(first['purgedFileVersions'], 1)
        self.assertEqual(second['purgedFileVersions'], 0)

    def test_missing_source_authority_fails_closed(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.plugin.source_visible = None
        self.assert_code('safety_fence_unavailable', 'index', expectedIndexGeneration=0, idempotencyKey='closed')

    def test_vector_candidates_cannot_bypass_structure_or_version(self):
        self.write('api.py', 'def send():\n return 1\ndef caller():\n return send()\ndef unrelated():\n return 1\n')
        version = self.index()
        target, unrelated = self.find('api.send')[0], self.find('api.unrelated')[0]
        body = {'scope': SCOPE, 'repoId': 'fixture', 'symbolIds': [target['symbolId']], 'relation': 'calls'}
        vector = [{**version, 'scope': SCOPE, 'symbolId': unrelated['symbolId'], 'score': 99999}]
        result = self.plugin.code_query(body, PRINCIPAL, vector_candidates=vector)
        self.assertEqual([x['qualifiedName'] for x in result['items']], ['api.caller'])

    def test_cursor_bound_to_query_principal_and_source_visibility(self):
        self.write('api.py', 'def send():\n return 1\ndef first():\n return send()\ndef second():\n return send()\n')
        self.index()
        result = self.refs('api.send', relations=['calls'], limit=1)
        self.assertTrue(result['nextCursor'])
        page = self.refs('api.send', relations=['calls'], limit=1, cursor=result['nextCursor'])
        self.assertEqual(len(page['edges']), 1)
        self.assert_code('cursor_expired', 'query_refs', qualifiedName='api.send', relations=['reads'], limit=1, cursor=result['nextCursor'])
        self.revoked.add(self.find('api.send')[0]['sourceRef']['sourceId'])
        self.assert_code('cursor_expired', 'query_refs', qualifiedName='api.send', relations=['calls'], limit=1, cursor=result['nextCursor'])

    def test_not_found_does_not_claim_zero_callers(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.index()
        self.assertEqual(self.refs('absent')['targetStatus'], 'not_found')

    def test_unknown_fields_are_not_accepted(self):
        self.assert_code('unknown_field', 'index', expectedIndexGeneration=0, idempotencyKey='evil', root='/etc')


if __name__ == '__main__':
    unittest.main()

class ASTAdditionalContracts(ASTFixture):
    def test_region_and_comment_evidence_can_expand(self):
        self.write('api.py', '# before\ndef send():\n return 1\n')
        old = self.index()
        self.write('api.py', '# after\ndef send():\n return 1\n')
        new = self.index()
        diff = self.call('snapshot_diff', baseSnapshotId=old['snapshotId'], baseIndexGeneration=1,
            targetSnapshotId=new['snapshotId'], targetIndexGeneration=2)
        comment = next(c for c in diff['changes'] if 'comment_changed' in c['changes'])['after'][0]
        evidence = self.call('evidence', snapshotId=new['snapshotId'], indexGeneration=2, evidenceIds=[comment['evidenceId']])
        self.assertEqual(evidence['items'][0]['content'], '# after')
        region = self.call('code_query', qualifiedName='api.send', tags=['implementation'])['items'][0]['regions'][0]
        evidence = self.call('evidence', snapshotId=new['snapshotId'], indexGeneration=2, evidenceIds=[region['evidence']['evidenceId']])
        self.assertEqual(evidence['items'][0]['content'], 'return 1')

    def test_old_generation_keeps_original_parser_version(self):
        self.write('api.py', 'def send():\n return 1\n')
        original = self.index()
        self.plugin.adapter = PythonAdapter()
        self.plugin.adapter.grammar_version = 'upgraded-grammar'
        self.plugin.adapter.resolver_version = 'upgraded-resolver'
        self.index()
        result = self.call('code_query', indexGeneration=1, snapshotId=original['snapshotId'])
        self.assertNotEqual(result['items'][0]['evidence']['grammarVersion'], 'upgraded-grammar')
        self.assertEqual(result['items'][0]['evidence']['grammarVersion'], original['grammarVersion'])

    def test_unique_move_retains_symbol_identity(self):
        self.write('before.py', 'def send(value):\n return value + 7\n')
        old = self.index()
        symbol = self.find('before.send')[0]['symbolId']
        (self.repo / 'before.py').rename(self.repo / 'after.py')
        new = self.index()
        self.assertEqual(self.find('after.send')[0]['symbolId'], symbol)
        diff = self.call('snapshot_diff', baseSnapshotId=old['snapshotId'], baseIndexGeneration=1,
            targetSnapshotId=new['snapshotId'], targetIndexGeneration=2)
        self.assertTrue(any('moved' in c['changes'] for c in diff['changes']))

    def test_duplicate_move_is_ambiguous(self):
        self.write('before.py', 'def send(value):\n return value + 7\n')
        self.index()
        symbol = self.find('before.send')[0]['symbolId']
        (self.repo / 'before.py').unlink()
        self.write('copy_a.py', 'def send(value):\n return value + 7\n')
        self.write('copy_b.py', 'def send(value):\n return value + 7\n')
        self.index()
        a = self.find('copy_a.send')[0]
        self.assertNotEqual(a['symbolId'], symbol)
        self.assertEqual(a['lineageState'], 'ambiguous')
        self.assertIn(symbol, a['possiblePredecessors'])

    def test_parse_cache_is_reused_after_restart(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.index()
        self.plugin.close()
        self.plugin = ASTPlugin(self.base / 'index.sqlite3', [{'scope': SCOPE, 'repoId': 'fixture', 'root': str(self.repo)}],
            source_visible=lambda scope, ref: True)
        # Replace the bound cleanup callback, retaining temporary-directory cleanup.
        self._cleanups = [item for item in self._cleanups if getattr(item[0], '__name__', '') != 'close']
        self.addCleanup(self.plugin.close)
        result = self.index()
        self.assertEqual(result['filesReused'], 1)

    def test_size_budget_rejects_before_publish(self):
        registration = next(iter(self.plugin.repos.values()))
        registration['limits'] = {'maxFileBytes': 10}
        self.write('api.py', 'def send():\n return 1\n')
        self.assert_code('request_too_large', 'index', expectedIndexGeneration=0, idempotencyKey='large')

    def test_indexing_never_accepts_arbitrary_revision_or_root(self):
        self.assert_code('unsupported_revision', 'index', expectedIndexGeneration=0, idempotencyKey='revision', revision='some-user-path')
