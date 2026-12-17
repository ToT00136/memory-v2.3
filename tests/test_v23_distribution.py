
from core.utf8_io import run_utf8
from pathlib import Path
import csv
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile

from scripts.build_distribution import build_wheel, build_sdist, build_zipapp, get_requires_for_build_wheel
from tests.test_v23_package import isolated_code

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_pyproject_backend_wheel_metadata_resources_and_exclusions(self):
        config = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
        self.assertEqual(config['build-system']['build-backend'], 'scripts.build_distribution')
        self.assertEqual(get_requires_for_build_wheel(), [])
        with tempfile.TemporaryDirectory() as directory:
            wheel = Path(directory) / build_wheel(directory)
            with zipfile.ZipFile(wheel) as archive:
                names = archive.namelist()
                self.assertIn('memory_sdk/v2.schema.json', names)
                self.assertIn('sdk/js/index.mjs', names)
                self.assertIn('adapters/dsh-native.mjs', names)
                self.assertFalse(any(n.split('/')[0] in ('runtime', 'state', 'models', 'tests', 'platform') for n in names))
                record = next(n for n in names if n.endswith('.dist-info/RECORD'))
                rows = list(csv.reader(io.StringIO(archive.read(record).decode())))
                self.assertEqual({r[0] for r in rows}, set(names))
                self.assertIn('memory-migrate', archive.read(next(n for n in names if n.endswith('entry_points.txt'))).decode())

    def test_extracted_wheel_runs_core_without_source_tree_or_site_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); package = root / 'installed'; package.mkdir()
            with zipfile.ZipFile(root / build_wheel(root)) as archive:
                archive.extractall(package)
            code = '''
from memory_service.configuration import RegisteredConfiguration
from memory_service.v2 import V2Service
from memory_sdk import MemoryClient
from urllib.parse import urlsplit
scope = {'tenantId':'synthetic','workspaceId':'wheel','namespace':'notes'}
cfg = RegisteredConfiguration({'scopes':[{'scope':scope}], 'credentials':[{'principalId':'host','token':'synthetic',
    'grants':[{'scope':scope,'subjectIds':['project:test'],'capabilities':['memory:read','memory:write']}]}]})
service = V2Service('./synthetic-data', cfg)
def transport(method,url,headers,body):
    out=[]; parsed=urlsplit(url)
    service.handle(method,parsed.path+('?' + parsed.query if parsed.query else ''),headers,body,lambda s,r: out.extend((s,r)))
    return tuple(out)
client=MemoryClient('http://synthetic.invalid',lambda:'synthetic',transport=transport)
try:
    assert client.capabilities(scope)['memoryGeneration'] == 0
    ref={'subjectId':'project:test','sourceId':'synthetic-source'}
    saved=client.remember({'scope':scope,'expectedGeneration':0,'idempotencyKey':'wheel',
        'items':[{'subjectId':'project:test','kind':'fact','content':'synthetic wheel memory','sourceRefs':[ref]}],
        'sourceRecords':[{**ref,'kind':'synthetic','content':'synthetic wheel memory','observedAt':'2026-01-01T00:00:00Z'}]})
    assert client.recall({'scope':scope,'query':'wheel'})['data']['items']
finally:
    service.close()
'''
            result = run_utf8([sys.executable, '-S', '-c', isolated_code(ROOT, code)], cwd=package,
                capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_zipapp_help_and_sdist_can_rebuild_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); app = root / 'memory.pyz'
            build_zipapp(app)
            result = run_utf8([sys.executable, str(app), '--help'], cwd=root, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--config', result.stdout)
            with tarfile.open(root / build_sdist(root)) as archive:
                archive.extractall(root / 'source', filter='data')
            source = next((root / 'source').iterdir())
            result = run_utf8([sys.executable, '-S', '-c',
                "import sys,os;sys.path.insert(0,os.getcwd());from scripts.build_distribution import build_wheel;print(build_wheel('dist'))"],
                cwd=source, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(list((source / 'dist').glob('*.whl')))
