"""Exercise Git export only in new synthetic repositories, never real history."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from core.utf8_io import run_utf8
from scripts.export_clean_bundle import export_clean_bundle

ROOT = Path(__file__).resolve().parents[1]


class CleanBundleTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / 'runtime/test-data'; scratch.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git('init', '-q')
        (self.root / '.gitignore').write_text('runtime/\n', encoding='utf-8')
        (self.root / 'source.py').write_text('SYNTHETIC = True\n', encoding='utf-8')
        self.git('add', '--', '.gitignore', 'source.py'); self.git('commit', '-qm', 'synthetic initial tree')

    def git(self, *args, directory=None):
        return run_utf8(['git', '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@invalid',
            '-c', 'commit.gpgsign=false', *args], cwd=directory or self.root,
            capture_output=True, check=True, timeout=20).stdout.strip()

    def add_old_export(self):
        private = self.root / 'visualization/synthetic/offline-memory.js'
        private.parent.mkdir(parents=True)
        private.write_text('// fictional export only, no user data\n', encoding='utf-8')
        self.git('add', '--', 'visualization/synthetic/offline-memory.js')
        self.git('commit', '-qm', 'synthetic inherited export')
        return private

    def test_independent_bundle_clones_without_old_history_and_preserves_original_branch(self):
        self.add_old_export()
        self.git('rm', '-q', '--', 'visualization/synthetic/offline-memory.js')
        self.git('commit', '-qm', 'synthetic sanitized tree')
        original = self.git('rev-parse', 'HEAD')
        result = export_clean_bundle(self.root, name='synthetic-clean-v1')
        self.assertEqual(self.git('rev-parse', 'HEAD'), original)
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '3')
        clone = self.root / 'runtime/clone'
        self.git('clone', '-q', '--branch', 'export/synthetic-clean-v1', result['bundle'], str(clone))
        self.assertEqual(self.git('rev-list', '--count', '--all', directory=clone), '1')
        self.assertEqual(self.git('rev-parse', 'HEAD^{tree}', directory=clone), self.git('rev-parse', 'HEAD^{tree}'))
        self.assertNotIn('offline-memory.js', self.git('ls-tree', '-r', '--name-only', 'HEAD', directory=clone))
        with self.assertRaisesRegex(ValueError, 'already exists'):
            export_clean_bundle(self.root, name='synthetic-clean-v1')

    def test_current_unsafe_tracked_paths_are_rejected_without_opening_their_contents(self):
        self.add_old_export()
        with self.assertRaisesRegex(ValueError, 'unsafe export tree path'):
            export_clean_bundle(self.root, name='synthetic-rejected')
        self.assertEqual(self.git('for-each-ref', 'refs/heads/export/'), '')

    def test_dirty_untracked_and_invalid_export_names_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'invalid export name'):
            export_clean_bundle(self.root, name='../not-an-export')
        (self.root / 'source.py').write_text('SYNTHETIC = False\n', encoding='utf-8')
        with self.assertRaises(subprocess.CalledProcessError):
            export_clean_bundle(self.root, name='synthetic-dirty')
        self.git('restore', '--', 'source.py')
        (self.root / 'new-source.py').write_text('SYNTHETIC = True\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'untracked'):
            export_clean_bundle(self.root, name='synthetic-untracked')
        result = export_clean_bundle(self.root, name='synthetic-local-only', local_only=['new-source.py'])
        self.assertTrue((self.root/'new-source.py').exists())
        self.assertNotIn('new-source.py',self.git('ls-tree','-r','--name-only',result['ref']))
        self.assertEqual(result['excludedUntrackedPaths'],['new-source.py'])
