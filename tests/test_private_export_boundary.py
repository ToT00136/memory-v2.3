"""Never read the discovered private dump: inspect names/entry points only."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from services.MemoryGraphService import MemoryGraphApplication, ASSETS
from scripts.build_distribution import sources
from scripts.export_clean_bundle import DENIED

ROOT = Path(__file__).resolve().parents[1]


class PrivateExportBoundaryTests(unittest.TestCase):
    def test_private_export_is_not_in_current_git_index(self):
        result = subprocess.run(['git', 'ls-files', '-z', '--', 'visualization/**/offline-memory.js', 'examples/router.local.json'],
                                cwd=ROOT, capture_output=True, check=True)
        self.assertEqual(result.stdout, b'', 'private export must be removed from the index; do not dump its contents')
        tracked = subprocess.run(['git', '-c', 'core.quotepath=false', 'ls-files', '-z'],
                                 cwd=ROOT, capture_output=True, check=True).stdout.decode('utf-8').split('\0')
        self.assertEqual([name for name in tracked if name and DENIED.search(name)], [],
                         'current source index must satisfy the clean-export path boundary')

    def test_private_dump_is_not_a_static_asset_or_page_script(self):
        self.assertNotIn('/offline-memory.js', ASSETS)
        html = (ROOT / 'visualization/memory-graph/index.html').read_text(encoding='utf-8')
        self.assertNotIn('src="offline-memory.js"', html)
        app = MemoryGraphApplication(ROOT / 'runtime/test-data/nonexistent-synthetic.sqlite3')
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('must not open private dump')):
            status, _, _ = app.response('GET', '/offline-memory.js', {'Host': '127.0.0.1:5033'}, '127.0.0.1:5033')
        self.assertEqual(status, 404)

    def test_distributions_have_no_visualization_or_runtime_data(self):
        names = set(sources())
        self.assertFalse(any('/offline-memory.js' in name or name.startswith(('state/', 'platform/', 'visualization/', 'runtime/', 'work/')) for name in names))
        self.assertIn('core/contracts/memory-v2.schema.json', names)

    def test_ignore_and_staged_guards_cover_disguised_js_exports(self):
        self.assertIn('visualization/**/offline-memory.js', (ROOT / '.gitignore').read_text(encoding='utf-8'))
        self.assertIn('examples/router.local.json', (ROOT / '.gitignore').read_text(encoding='utf-8'))
        for script in ('scripts/check-no-private-data.ps1', 'scripts/check-no-private-data.sh'):
            self.assertIn('offline-memory', (ROOT / script).read_text(encoding='utf-8'))
            self.assertIn('router', (ROOT / script).read_text(encoding='utf-8'))
