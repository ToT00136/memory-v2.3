"""Independent AST boundary review, using synthetic files and in-memory HTTP."""
import copy
import json
import pathlib
import os
import unittest
from unittest.mock import patch

from memory_service.security import APIError
from plugins.ast import ASTPlugin
import tests.test_v23_ast as plugin_fixture
import tests.test_v23_ast_api as api_fixture


class ASTGatewayReviewTests(unittest.TestCase):
    setUp = api_fixture.ASTApiTests.setUp
    call = api_fixture.ASTApiTests.call
    capabilities = api_fixture.ASTApiTests.capabilities
    ast = api_fixture.ASTApiTests.ast
    index = api_fixture.ASTApiTests.index
    code = api_fixture.ASTApiTests.code

    def test_zero_evidence_limit_returns_no_source_text_fields(self):
        indexed = self.index()
        hit = next(h for h in self.code(indexed)[1]['data']['codeItems'] if h['name'] == 'send')
        status, result = self.call('evidence', {'subjectIds': ['repo:demo'], 'expectedGeneration': 0,
            'evidenceIds': [hit['evidence']['evidenceId']], 'limit': 0, 'maxChars': 4000})
        self.assertEqual(status, 200, result)
        self.assertTrue(result['data']['items'])
        for item in result['data']['items']:
            self.assertFalse(item.get('content'))
            self.assertEqual(item['excerpt'], '')
            self.assertFalse(item.get('original'))

    def test_explicit_subject_selection_also_limits_code_items(self):
        indexed = self.index()
        status, result = self.call('recall', {'subjectIds': ['project:demo'], 'query': 'send',
            'retrieval': {'code': {'repoId': 'demo', 'snapshotId': indexed['data']['snapshotId'],
                'indexGeneration': 1, 'paths': ['api.py']}}}, headers={'X-Memory-Preview': 'ast-2026-11'})
        self.assertEqual(status, 403, result)
        self.assertNotIn('def send', json.dumps(result))

    def test_revoked_old_snapshot_diff_with_paused_cleanup_cannot_release_old_text(self):
        old = self.index()
        hit = next(h for h in self.code(old)[1]['data']['codeItems'] if h['name'] == 'send')
        (self.repo / 'api.py').write_text('# replacement\ndef send(value):\n return value + 2\n', encoding='utf-8')
        status, new = self.ast('index', expectedIndexGeneration=1, idempotencyKey='review-index-2')
        self.assertEqual(status, 200, new)
        status, revoked = self.call('revoke-source', {'expectedGeneration': 0, 'idempotencyKey': 'review-revoke',
            'sourceRefs': [hit['sourceRef']]})
        self.assertEqual(status, 200, revoked)
        plugin = next(iter(self.app.v2.plugins.values()))
        with patch.object(plugin, 'purge_sources', side_effect=OSError('synthetic paused cleanup')):
            status, result = self.ast('snapshot-diff', baseSnapshotId=old['data']['snapshotId'], baseIndexGeneration=1,
                targetSnapshotId=new['data']['snapshotId'], targetIndexGeneration=2)
        self.assertEqual(status, 200, result)
        self.assertTrue(result['data']['coverageGap'])
        self.assertNotIn('synthetic API', json.dumps(result))
        self.assertNotIn('return value\\n', json.dumps(result))


class ASTPluginReviewTests(unittest.TestCase):
    setUp = plugin_fixture.ASTFixture.setUp
    write = plugin_fixture.ASTFixture.write
    call = plugin_fixture.ASTFixture.call
    index = plugin_fixture.ASTFixture.index
    find = plugin_fixture.ASTFixture.find
    refs = plugin_fixture.ASTFixture.refs

    def test_signature_analysis_reports_checked_calls_and_rejects_impossible_order(self):
        self.write('api.py', 'def send(value):\n return value\nsend(1)\n')
        indexed = self.index()
        target = self.find('api.send')[0]['symbolId']
        context = {'baseSnapshotId': indexed['snapshotId'], 'baseIndexGeneration': 1, 'symbolId': target}
        proposed = {'parameters': [{'name': 'value', 'kind': 'positional_or_keyword', 'required': True}]}
        result = self.call('impact', **context, proposedSignature=proposed)
        self.assertEqual(len(result['checkedCompatible']), 1)
        self.assertFalse(result['confirmedAffected'])
        self.assertLessEqual(result['visitedCount'], result['budgets']['maxNodes'])
        for parameters in ([{'name': 'kw', 'kind': 'keyword_only', 'required': True}, *proposed['parameters']],
                [{'name': 'a', 'kind': 'var_positional', 'required': False},
                 {'name': 'b', 'kind': 'var_positional', 'required': False}]):
            with self.subTest(parameters=parameters), self.assertRaises(APIError) as caught:
                self.call('impact', **context, proposedSignature={'parameters': parameters})
            self.assertEqual(caught.exception.status, 400)

    def test_standalone_plugin_checks_repo_subject_grant(self):
        self.write('api.py', 'def send():\n return 1\n')
        self.index()
        principal = copy.deepcopy(plugin_fixture.PRINCIPAL)
        principal['grants'][0]['subjectIds'] = ['project:unrelated']
        with self.assertRaises(APIError) as caught:
            self.plugin.code_query({'scope': plugin_fixture.SCOPE, 'repoId': 'fixture'}, principal)
        self.assertIn(caught.exception.status, (403, 404))

    def test_replacing_root_ancestor_with_symlink_cannot_read_another_repository(self):
        holder = self.base / 'holder'
        holder.mkdir()
        root = holder / 'repo'
        root.mkdir()
        (root / 'api.py').write_text('def authorized():\n return 1\n', encoding='utf-8')
        outside = self.base / 'other'
        (outside / 'repo').mkdir(parents=True)
        (outside / 'repo' / 'api.py').write_text('def outside_registered_root():\n return 99\n', encoding='utf-8')
        plugin = ASTPlugin(self.base / 'root-review.sqlite3',
            [{'scope': plugin_fixture.SCOPE, 'repoId': 'fixture', 'root': str(root)}],
            source_visible=lambda scope, ref: True)
        self.addCleanup(plugin.close)
        body = {'scope': plugin_fixture.SCOPE, 'repoId': 'fixture', 'expectedIndexGeneration': 0,
                'idempotencyKey': 'root-replacement'}
        try:
            holder.rename(self.base / 'original-holder')
        except PermissionError:
            if os.name != 'nt':
                raise
            # Windows may deny renaming an ancestor while its child is pinned.
            # Verify the protected tree remains usable, rather than skipping it.
            plugin.index(body, plugin_fixture.PRINCIPAL)
            result = plugin.code_query({'scope': plugin_fixture.SCOPE, 'repoId': 'fixture'}, plugin_fixture.PRINCIPAL)
            self.assertIn('authorized', json.dumps(result))
            self.assertNotIn('outside_registered_root', json.dumps(result))
            return
        from tests.workspace_temp import directory_link
        directory_link(holder, outside)
        try:
            plugin.index(body, plugin_fixture.PRINCIPAL)
        except (APIError, OSError):
            return
        result = plugin.code_query({'scope': plugin_fixture.SCOPE, 'repoId': 'fixture'}, plugin_fixture.PRINCIPAL)
        self.assertNotIn('outside_registered_root', json.dumps(result))

    def test_dynamic_instance_dispatch_is_never_a_verified_static_caller(self):
        self.write('api.py', 'class Worker:\n def send(self):\n  return 1\ndef caller(obj):\n return obj.send()\n')
        self.index()
        result = self.refs('api.Worker.send', relations=['calls'])
        self.assertEqual(result['edges'], [])
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(result['unresolved'])

    def test_same_repo_content_cannot_escape_revocation_by_root_relocation(self):
        content = 'def send():\n return 1\n'
        self.write('api.py', content)
        self.index()
        source_id = self.find('api.send')[0]['sourceRef']['sourceId']
        self.revoked.add(source_id)
        relocated = self.base / 'relocated-repo'
        relocated.mkdir()
        (relocated / 'api.py').write_bytes(content.encode('utf-8'))
        plugin = ASTPlugin(self.base / 'relocated-index.sqlite3',
            [{'scope': plugin_fixture.SCOPE, 'repoId': 'fixture', 'root': str(relocated)}],
            source_visible=lambda scope, ref: ref['sourceId'] not in self.revoked)
        self.addCleanup(plugin.close)
        with self.assertRaises(APIError) as caught:
            plugin.index({'scope': plugin_fixture.SCOPE, 'repoId': 'fixture', 'expectedIndexGeneration': 0,
                          'idempotencyKey': 'relocated'}, plugin_fixture.PRINCIPAL)
        self.assertEqual(caught.exception.code, 'source_revoked')
