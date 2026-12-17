"""Windows handle capture regressions; all sources are synthetic and local."""
import os
import unittest
from unittest.mock import patch

from memory_service.security import APIError
from tests.test_v23_ast import ASTFixture, SCOPE, PRINCIPAL
from tests.workspace_temp import directory_link


@unittest.skipUnless(os.name == 'nt', 'Windows handle capture')
class WindowsCaptureTests(unittest.TestCase):
    setUp = ASTFixture.setUp
    write = ASTFixture.write
    index = ASTFixture.index
    call = ASTFixture.call
    find = ASTFixture.find

    def test_pinned_handle_not_mutable_registration_path_controls_reads(self):
        self.write('api.py', 'def authorized():\n return 1\n')
        other = self.base / 'other'
        other.mkdir()
        (other / 'api.py').write_text('def not_authorized(): pass\n', encoding='utf-8')
        next(iter(self.plugin.repos.values()))['root'] = other
        self.index()
        self.assertTrue(self.find('api.authorized'))
        self.assertFalse(self.find('api.not_authorized'))

    def test_junction_is_rejected_without_publishing(self):
        self.write('api.py', 'def authorized(): pass\n')
        outside = self.base / 'other'
        outside.mkdir()
        (outside / 'api.py').write_text('raise AssertionError("must not run")\n', encoding='utf-8')
        directory_link(self.repo / 'redirect', outside)
        with self.assertRaises(APIError) as caught:
            self.index()
        self.assertEqual(caught.exception.code, 'unsafe_repository_path')
        self.assertEqual(self.plugin.db.execute('SELECT count(*) FROM generations').fetchone()[0], 0)

    def test_relative_open_rejects_junction_even_without_enumeration_check(self):
        from plugins.ast.windows import child
        outside = self.base / 'other'
        outside.mkdir()
        directory_link(self.repo / 'redirect', outside)
        handle = next(iter(self.plugin.repos.values()))['_root_handle']
        with self.assertRaises((APIError, OSError)):
            child(handle, 'redirect', directory=True)

    def test_change_during_file_read_keeps_previous_generation(self):
        from plugins.ast import windows
        self.write('api.py', 'def before(): pass\n')
        old = self.index()
        original = windows.read

        def mutate(handle, maximum):
            content = original(handle, maximum)
            self.write('api.py', 'def after_with_different_size(): pass\n')
            return content

        with patch.object(windows, 'read', side_effect=mutate), self.assertRaises(APIError) as caught:
            self.index()
        self.assertEqual(caught.exception.code, 'snapshot_unstable')
        self.assertEqual(self.call('code_query')['indexGeneration'], old['indexGeneration'])
        self.assertTrue(self.find('api.before'))

    def test_directory_enumeration_spans_multiple_buffers(self):
        from plugins.ast.windows import names
        # Long names force multiple 64 KiB directory batches; non-Python files
        # verify enumeration without needlessly parsing hundreds of modules.
        expected = {f'{i:03d}_' + 'x' * 120 + '.txt' for i in range(200)}
        for name in expected:
            (self.repo / name).write_bytes(b'synthetic')
        handle = next(iter(self.plugin.repos.values()))['_root_handle']
        self.assertEqual({name for name, _ in names(handle)}, expected)
        self.assertEqual({name for name, _ in names(handle)}, expected)

