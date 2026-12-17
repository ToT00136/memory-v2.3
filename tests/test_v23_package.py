
from core.utf8_io import run_utf8
import pathlib
import tempfile
import unittest
import shutil
import subprocess
import sys
import os
from memory_core import MemoryStore
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
from tests.v23_helpers import request


def isolated_code(root, code):
    # The bundled Windows interpreter ignores PYTHONPATH and its ._pth includes
    # the original checkout. Remove that entry explicitly so this test cannot
    # accidentally import the full tree instead of the stripped distribution.
    return ("import sys, os\n"
            f"sys.path[:] = [os.getcwd()] + [p for p in sys.path if os.path.normcase(os.path.abspath(p)) != os.path.normcase({str(root)!r})]\n"
            + code + "\nimport core, services, memory_core, memory_service, memory_sdk\n"
            "assert all(os.path.commonpath([os.getcwd(), m.__file__]) == os.getcwd() "
            "for m in (core, services, memory_core, memory_service, memory_sdk))\n")


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.test_data = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        self.test_data.mkdir(parents=True, exist_ok=True)

    def test_clean_standard_library_install_layout_has_no_channel_dependency(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root / 'runtime/test-data') as directory:
            package = pathlib.Path(directory)
            for name in ('core', 'services', 'memory_core', 'memory_service', 'memory_sdk'):
                shutil.copytree(root / name, package / name, ignore=shutil.ignore_patterns('__pycache__', 'model_router'))
            code = '''
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
from memory_sdk import MemoryClient
app = MemoryApplication('.', state_dir='./data', configuration=RegisteredConfiguration({'memory': {'enabled': True}}))
assert app.store is not None
assert app.account_file is None
assert app.store.embedder is None
app.close()
'''
            # -S deliberately excludes site packages, model SDKs and desktop components.
            result = run_utf8([sys.executable, '-S', '-c', isolated_code(root, code)], cwd=package,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_six_legacy_operations_without_desktop_or_models(self):
        with tempfile.TemporaryDirectory(dir=pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data') as root:
            scope = {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:9'}
            subject, source = 'b' * 64, 'c' * 64
            app = MemoryApplication(root, configuration=RegisteredConfiguration({
                'memory': {'enabled': True}, 'legacyScopes': [scope]}))
            try:
                self.assertIsInstance(app.store, MemoryStore)
                self.assertEqual(request(app, '/health', method='GET', token='bad')[0], 401)
                status, saved = request(app, '/v1/remember', {**scope, 'requestId': 'p2', 'expectedGeneration': 0,
                    'items': [{'subjectId': subject, 'subject': '合成项目', 'content': '合成项目使用本地检索',
                               'kind': 'fact', 'sourceIds': [source]}]})
                self.assertEqual(status, 200, saved)
                for path, args in [('/recall', {'query': '本地检索'}),
                    ('/v1/working-set', {'selectors': [{'subjectId': subject, 'kind': 'fact'}]}),
                    ('/evidence', {'memoryIds': saved['memoryIds']})]:
                    status, result = request(app, path, {**scope, 'subjectIds': [subject],
                                                         'expectedGeneration': saved['generation'], **args})
                    self.assertEqual(status, 200, result)
                status, forgotten = request(app, '/forget', {**scope, 'memoryId': saved['memoryIds'][0]})
                self.assertEqual(status, 200, forgotten)
                status, revoked = request(app, '/v1/revoke-source', {**scope, 'subjectId': subject,
                    'sourceId': source, 'expectedGeneration': forgotten['generation']})
                self.assertEqual(status, 200, revoked)
            finally:
                app.close()

    def test_v2_sdk_six_operations_with_optional_packages_removed(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=self.test_data) as directory:
            package = pathlib.Path(directory)
            for name in ('core', 'services', 'memory_core', 'memory_service', 'memory_sdk'):
                shutil.copytree(root / name, package / name, ignore=shutil.ignore_patterns('__pycache__', 'model_router'))
            code = '''
import sys
from urllib.parse import urlsplit
from memory_sdk import MemoryClient
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
scope = {'tenantId':'synthetic', 'workspaceId':'standalone', 'namespace':'notes'}
config = RegisteredConfiguration({'memory':{'enabled':True}, 'scopes':[{'scope':scope}],
 'credentials':[{'principalId':'host', 'token':'synthetic-token', 'grants':[{'scope':scope,
  'subjectIds':['project:demo'], 'capabilities':['memory:read','memory:write','memory:evidence',
   'memory:forget','memory:revoke-source']}]}]})
app = MemoryApplication('.', state_dir='./data', configuration=config)
def transport(method, url, headers, body):
    result = []
    parsed = urlsplit(url)
    app.v2_service().handle(method, parsed.path + ('?' + parsed.query if parsed.query else ''),
        headers, body, lambda status, response: result.extend((status, response)))
    return tuple(result)
client = MemoryClient('http://synthetic.invalid', lambda:'synthetic-token', transport=transport)
try:
    caps = client.capabilities(scope)
    assert all(f['enabled'] for f in caps['data']['features'].values())
    ref = {'subjectId':'project:demo','sourceId':'synthetic-source'}
    saved = client.remember({'scope':scope, 'idempotencyKey':'save', 'expectedGeneration':0,
        'items':[{'subjectId':'project:demo','kind':'decision','content':'Synthetic local retrieval', 'sourceRefs':[ref]}],
        'sourceRecords':[{**ref,'kind':'synthetic','content':'Synthetic local retrieval', 'observedAt':'2026-01-01T00:00:00Z'}]})
    context = {'scope':scope, 'subjectIds':['project:demo'], 'expectedGeneration':saved['memoryGeneration']}
    assert client.recall({**context, 'query':'Synthetic'})['data']['items']
    assert client.working_set({**context, 'needKey':'demo', 'selectors':[{'subjectId':'project:demo','kind':'decision'}]})['data']['items']
    assert client.evidence({**context, 'memoryIds':saved['data']['memoryIds']})['data']['items']
    forgotten = client.forget({'scope':scope,'expectedGeneration':saved['memoryGeneration'], 'idempotencyKey':'forget',
        'selector':{'memoryIds':saved['data']['memoryIds']}})
    assert forgotten['data']['forgottenCount'] == 1
    revoked = client.revoke({'scope':scope,'expectedGeneration':forgotten['memoryGeneration'],
        'idempotencyKey':'revoke','sourceRefs':[ref]})
    assert revoked['data']['safetyCommitted']
    assert not client.recall({'scope':scope,'query':'Synthetic'})['data']['items']
    assert not any(name in sys.modules for name in ('plugins.ast','services.model_router','adapters.wechat'))
finally:
    app.close()
'''
            result = run_utf8([sys.executable, '-S', '-c', isolated_code(root, code)], cwd=package,
                env={**os.environ, 'PYTHONPATH': str(package)}, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
