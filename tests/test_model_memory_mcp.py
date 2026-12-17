"""Reserved client entrypoints share one tested engine; no vendor APIs or real state."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from adapters.model_memory_mcp import ModelMemoryMCP, CLIENTS

ROOT = Path(__file__).resolve().parents[1]
CLASSES = {'codex': 'CodexMemoryMCP', 'claude': 'ClaudeMemoryMCP',
           'gemini': 'GeminiMemoryMCP', 'deepseek': 'DeepSeekMemoryMCP'}


def server(client, directory):
    module = importlib.import_module('adapters.' + client + '_mcp')
    instance = getattr(module, CLASSES[client])(directory)
    instance.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
    return instance


def call(instance, name, args):
    return instance.handle({'jsonrpc': '2.0', 'id': 8, 'method': 'tools/call',
                            'params': {'name': name, 'arguments': args}})


def launch(client, directory, operations):
    messages = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'}]
    messages.extend({'jsonrpc': '2.0', 'id': i + 2, 'method': 'tools/call',
                     'params': {'name': name, 'arguments': args}} for i, (name, args) in enumerate(operations))
    result = subprocess.run([sys.executable, '-X', 'utf8=0', '-m', 'adapters.' + client + '_mcp',
        '--data-dir', str(directory), '--resource-dir', str(directory)], cwd=ROOT, timeout=30,
        input=''.join(json.dumps(message, ensure_ascii=False) + '\n' for message in messages),
        text=True, encoding='utf-8', errors='strict', capture_output=True,
        env={**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'})
    if result.returncode:
        raise AssertionError(result.stderr)
    return [json.loads(line) for line in result.stdout.splitlines()]


class ModelMemoryMCPTests(unittest.TestCase):
    def result(self, reply):
        self.assertNotIn('error', reply)
        self.assertIs(reply['result']['isError'], False, reply)
        value = reply['result']['structuredContent']
        self.assertEqual(json.loads(reply['result']['content'][0]['text']), value)
        return value

    def test_reserved_entries_are_tracked_thin_and_use_identical_engine_methods(self):
        self.assertEqual(set(CLIENTS), set(CLASSES))
        files = ['adapters/model_memory_mcp.py', 'scripts/codex-memory-mcp.py',
                 'tests/test_codex_mcp.py', 'tests/test_model_memory_mcp.py']
        for client, name in CLASSES.items():
            module = importlib.import_module('adapters.' + client + '_mcp')
            cls = getattr(module, name)
            self.assertTrue(issubclass(cls, ModelMemoryMCP))
            for operation in ('handle', '_api', '_tool', '_tool_response', '_validate_remember_result'):
                self.assertNotIn(operation, cls.__dict__)
            path = ROOT / 'adapters' / (client + '_mcp.py')
            self.assertLessEqual(len(path.read_text(encoding='utf-8').splitlines()), 24)
            files.append(path.relative_to(ROOT).as_posix())
        self.assertTrue(all((ROOT / name).is_file() for name in files))
        if (ROOT / '.git').exists():
            # A new registered implementation cannot remain untracked while its
            # tests are reported green. Source archives need no Git installation.
            checked = subprocess.run(['git', 'ls-files', '--error-unmatch', '--', *files], cwd=ROOT,
                text=True, encoding='utf-8', errors='strict', capture_output=True, timeout=15)
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_each_reserved_client_has_a_real_stdio_save_search_and_forget_path(self):
        with tempfile.TemporaryDirectory() as directory:
            for client in ('claude', 'gemini', 'deepseek'):
                with self.subTest(client=client):
                    data = Path(directory) / ('合成🧪-' + client)
                    replies = launch(client, data, [
                        ('memory_remember', {'content': '合成多模型中文链路 ' + client, 'source': 'user',
                                             'source_id': 'synthetic-client-chat'}),
                        ('memory_search', {'query': '合成多模型中文链路'}), ('memory_status', {})])
                    self.assertEqual(replies[0]['result']['serverInfo']['name'], client + '-memory-v2')
                    saved, recalled, status = [self.result(reply) for reply in replies[1:]]
                    mid = saved['data']['memoryIds'][0]
                    self.assertEqual(saved['scope']['workspaceId'], client)
                    self.assertEqual(saved['sourceContainerId'], 'synthetic-client-chat')
                    self.assertNotIn('codexSourceId', saved)
                    self.assertEqual(recalled['data']['items'][0]['memoryId'], mid)
                    self.assertTrue(recalled['data']['items'][0]['provenance'][0]['sourceId'].startswith(client + ':user:'))
                    self.assertEqual(status['memoryGeneration'], saved['memoryGeneration'])
                    forgotten = self.result(launch(client, data, [('memory_forget', {'memory_ids': [mid]})])[1])
                    self.assertGreater(forgotten['memoryGeneration'], saved['memoryGeneration'])
                    self.assertEqual(self.result(launch(client, data, [('memory_search', {'query': '合成多模型中文链路'})])[1])['data']['items'], [])

    def test_profiles_in_the_same_directory_cannot_read_one_another(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = server('claude', directory)
            saved = self.result(call(writer, 'memory_remember', {'content': '合成隔离主题 local-topic', 'source': 'user'}))
            self.assertTrue(self.result(call(writer, 'memory_search', {'query': 'local-topic'}))['data']['items'])
            for client in ('codex', 'gemini', 'deepseek'):
                other = server(client, directory)
                self.assertNotEqual(other.scope, writer.scope)
                self.assertEqual(self.result(call(other, 'memory_search', {'query': 'local-topic'}))['data']['items'], [])
            self.assertEqual(saved['scope']['workspaceId'], 'claude')

    def test_profile_or_scope_cannot_be_injected_through_tool_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'not-created'
            instance = server('claude', data)
            for extra in ({'scope': {'workspaceId': 'codex'}}, {'client_id': 'codex'}, {'_sourceRole': 'user'}):
                with self.subTest(extra=extra):
                    reply = call(instance, 'memory_search', {'query': 'synthetic', **extra})
                    self.assertTrue(reply['result']['isError'])
                    self.assertFalse(data.exists())
            with self.assertRaisesRegex(ValueError, 'unknown memory client'):
                ModelMemoryMCP(data, client_id='unregistered')
            self.assertFalse(data.exists())

    def test_codex_keeps_existing_scope_principals_and_source_alias(self):
        from adapters.codex_mcp import SCOPE
        with tempfile.TemporaryDirectory() as directory:
            old_entry = server('codex', directory)
            self.assertEqual(old_entry.scope, SCOPE)
            saved = self.result(call(old_entry, 'memory_remember', {
                'content': '合成 Codex 兼容记录', 'source': 'user', 'source_id': 'existing-chat'}))
            self.assertEqual(saved['codexSourceId'], 'existing-chat')
            self.assertEqual(saved['sourceContainerId'], 'existing-chat')
            shared_engine = ModelMemoryMCP(Path(directory), client_id='codex')
            shared_engine.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
            recalled = self.result(call(shared_engine, 'memory_search', {'query': 'Codex 兼容记录'}))
            self.assertEqual(recalled['data']['items'][0]['memoryId'], saved['data']['memoryIds'][0])
            self.assertEqual(recalled['memoryGeneration'], saved['memoryGeneration'])
