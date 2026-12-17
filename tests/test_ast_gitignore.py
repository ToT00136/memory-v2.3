"""Ignore policy is evaluated before source bytes/budgets, over synthetic repos only."""
import unittest
from unittest.mock import patch

from memory_service.security import APIError
from plugins.ast.ignore import GitIgnore
from plugins.ast.worker import IndexWorker, RepositoryWatcher
from tests.test_v23_ast import ASTFixture, PRINCIPAL, SCOPE
import tests.test_v23_ast_extended as extended
from tests.test_v23_ast_extended import git_object


class GitIgnoreRuleTests(unittest.TestCase):
    def test_local_git_semantics_nested_rules_negation_and_escaped_names(self):
        rules = GitIgnore()
        rules.add('', b'*.js\n!keep.js\n/root.py\ncache/\n!cache/keep.py\n\\#notes.py\n\\!literal.py\nspaced.py   \n')
        for path in ('a.js', 'pkg/a.js', 'root.py', 'cache/keep.py', '#notes.py', '!literal.py', 'spaced.py'):
            self.assertTrue(rules.ignored(path), path)
        for path in ('keep.js', 'pkg/keep.js', 'pkg/root.py', 'ordinary.py'):
            self.assertFalse(rules.ignored(path), path)
        rules.add('pkg', b'keep.js\n!special.js\n')
        self.assertTrue(rules.ignored('pkg/keep.js'))
        self.assertFalse(rules.ignored('pkg/special.js'))
        other = GitIgnore()
        other.add('', b'visualization/**/export.js\n')
        self.assertTrue(other.ignored('visualization/export.js'))
        self.assertTrue(other.ignored('visualization/a/b/export.js'))
        self.assertFalse(other.ignored('elsewhere/export.js'))

    def test_invalid_or_unbounded_policy_fails_closed(self):
        for raw, code in ((b'\xff', 'invalid_gitignore'), (b'x' * 65537, 'gitignore_budget_exhausted'),
                          (b'**/' * 65 + b'private.py', 'gitignore_budget_exhausted'),
                          (b'[[:digit:]].py', 'unsupported_gitignore_pattern')):
            with self.subTest(code=code), self.assertRaises(APIError) as error:
                GitIgnore().add('', raw)
            self.assertEqual(error.exception.code, code)


class ASTGitignoreTests(ASTFixture):
    def test_ignored_sources_do_not_use_size_or_file_budget_or_register_provenance(self):
        self.write('.gitignore', 'private.py\nexport*.js\n')
        self.write('private.py', '-----BEGIN PRIVATE KEY-----\nSYNTHETIC_SENTINEL')
        self.write('export-data.js', b'x' * (4194304 + 1))
        self.write('api.py', 'def allowed():\n pass\n')
        next(iter(self.plugin.repos.values()))['limits'] = {'maxFiles': 1, 'maxFileBytes': 128, 'maxTotalBytes': 128}
        result = self.index()
        self.assertEqual(result['coverageDetails']['filesIndexed'], 1)
        self.assertEqual({row['path'] for row in self.registered}, {'api.py'})
        self.assertEqual([r[0] for r in self.plugin.db.execute('SELECT path FROM files')], ['api.py'])

    def test_nested_negation_and_watcher_react_to_policy_changes(self):
        self.write('.gitignore', '*.js\n')
        self.write('src/.gitignore', '!allowed.js\n')
        self.write('src/allowed.js', 'export function allowed() {}')
        self.write('blocked.js', 'function blocked() {}')
        self.assertEqual(self.index()['coverageDetails']['filesIndexed'], 1)
        self.write('src/.gitignore', '*.js\n')
        worker = IndexWorker(self.plugin)
        self.addCleanup(worker.close)
        watcher = RepositoryWatcher(self.plugin, worker, {'scope': SCOPE, 'repoId': 'fixture'}, PRINCIPAL)
        job = watcher.poll()
        worker.queue.join()
        self.assertEqual(self.call('get_job', jobId=job['jobId'])['status'], 'succeeded')
        self.assertFalse(self.find('allowed'))

    def test_private_export_name_is_hard_denied_even_without_gitignore(self):
        self.write('visualization/memory-graph/offline-memory.js', b'x' * (4194304 + 1))
        self.write('api.py', 'def allowed():\n pass\n')
        self.assertEqual(self.index()['coverageDetails']['filesIndexed'], 1)

    def test_policy_mutation_during_pinned_read_rejects_snapshot(self):
        self.write('.gitignore', 'private.py\n')
        self.write('api.py', 'def allowed():\n pass\n')
        original = GitIgnore.add
        def mutate(policy, base, raw):
            original(policy, base, raw)
            self.write('.gitignore', '')
        with patch.object(GitIgnore, 'add', mutate):
            self.assert_code('snapshot_unstable', 'index', expectedIndexGeneration=0, idempotencyKey='mutation')
        self.assertEqual(self.plugin.db.execute('SELECT COUNT(*) FROM generations').fetchone()[0], 0)

    def test_git_revision_uses_committed_rules_before_reading_ignored_blobs(self):
        extended.GitSnapshotTests.make_git(self)
        directory = self.repo / 'synthetic-git'
        blobs = {name: git_object(directory, 'blob', raw) for name, raw in {
            '.gitignore': b'exported.js\n', 'api.py': b'def committed_allowed():\n pass\n',
            'exported.js': b'x' * 1024}.items()}
        tree = git_object(directory, 'tree', b''.join(b'100644 ' + name.encode() + b'\0' + bytes.fromhex(oid)
            for name, oid in sorted(blobs.items())))
        commit = git_object(directory, 'commit', (f'tree {tree}\nauthor Synthetic <s@example.invalid> 1767225600 +0000\n'
            'committer Synthetic <s@example.invalid> 1767225600 +0000\n\nSynthetic\n').encode())
        (directory / 'refs/heads/main').write_text(commit + '\n', encoding='utf-8')
        self.write('.gitignore', 'api.py\n')  # Worktree rules must not replace the selected revision's policy.
        next(iter(self.plugin.repos.values()))['limits'] = {'maxFiles': 1, 'maxFileBytes': 128, 'maxTotalBytes': 128}
        from plugins.ast import git
        original = git.bounded_git
        def guarded(root, args, **kwargs):
            if args[:2] == ['cat-file', 'blob']:
                self.assertNotEqual(args[2], blobs['exported.js'])
            return original(root, args, **kwargs)
        with patch.object(git, 'bounded_git', guarded):
            self.assertEqual(self.index(revision='HEAD')['coverageDetails']['filesIndexed'], 1)
        self.assertTrue(self.find('committed_allowed'))

    def test_bad_worktree_policy_is_not_silently_ignored(self):
        self.write('.gitignore', b'\xff')
        self.write('api.py', 'def allowed():\n pass\n')
        self.assert_code('invalid_gitignore', 'index', expectedIndexGeneration=0, idempotencyKey='bad-policy')
