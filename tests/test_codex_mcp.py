from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "codex-memory-mcp.py"


def launch(data_dir, messages, *, utf8_mode=None):
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}]
    lines.extend(messages)
    command = [sys.executable, *(["-X", "utf8=" + str(utf8_mode)] if utf8_mode is not None else [])]
    completed = subprocess.run([*command, str(SCRIPT), "--data-dir", str(data_dir),
        "--resource-dir", str(data_dir)], input="".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines),
        text=True, encoding="utf-8", errors="strict", capture_output=True, timeout=30, cwd=ROOT, env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
    if completed.returncode:
        raise AssertionError(f"server exited {completed.returncode}: {completed.stderr}")
    return [json.loads(line) for line in completed.stdout.splitlines()]


class CodexMemoryMCPTests(unittest.TestCase):
    def assert_tool_response(self, reply, request_id, *, is_error):
        self.assertEqual(reply['jsonrpc'], '2.0')
        self.assertEqual(reply['id'], request_id)
        self.assertNotIn('error', reply)
        result = reply['result']
        self.assertIs(result['isError'], is_error)
        self.assertIsInstance(result['structuredContent'], dict)
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        return result['structuredContent']

    def server(self, directory):
        from adapters.codex_mcp import CodexMemoryMCP
        server = CodexMemoryMCP(Path(directory))
        server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
        return server

    def remember(self, server, request_id='synthetic-call'):
        return server.handle({'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call',
            'params': {'name': 'memory_remember', 'arguments': {
                'content': '合成响应契约测试', 'source': 'user', 'source_id': 'synthetic-chat'}}})

    def test_utf8_pipe_returns_write_result_in_both_child_modes_and_cjk_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            for mode in (0, 1):
                with self.subTest(utf8_mode=mode):
                    data = Path(directory) / ('中文记忆🧪-' + str(mode))
                    reply = launch(data, [{'jsonrpc': '2.0', 'id': '写入🧪', 'method': 'tools/call',
                        'params': {'name': 'memory_remember', 'arguments': {
                            'content': '合成中文记忆🧪，采用 UTF-8 严格管道。', 'source': 'user'}}}],
                        utf8_mode=mode)[1]
                    saved = self.assert_tool_response(reply, '写入🧪', is_error=False)
                    self.assertTrue(saved['ok'])
                    self.assertEqual(saved['memoryGeneration'], 1)
                    self.assertEqual(saved['data']['committedGeneration'], 1)
                    self.assertEqual(len(saved['data']['memoryIds']), 1)
                    self.assertEqual(saved['codexSourceId'], 'unspecified')
                    reply = launch(data, [{'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                        'params': {'name': 'memory_search', 'arguments': {'query': '中文记忆'}}}],
                        utf8_mode=1-mode)[1]
                    recalled = self.assert_tool_response(reply, 9, is_error=False)
                    self.assertEqual(recalled['data']['items'][0]['memoryId'], saved['data']['memoryIds'][0])

    def test_execution_errors_stay_in_tool_result_without_echoing_exception_data(self):
        from memory_sdk import MemoryError
        cases = [(MemoryError(503, {'error': {'code': 'safety_fence_unavailable'}}), 'safety_fence_unavailable'),
                 (OSError('memory_store_busy'), 'memory_store_busy'),
                 (PermissionError('SYNTHETIC_PRIVATE_PATH'), 'memory_service_unavailable'),
                 (sqlite3.OperationalError('SYNTHETIC_PRIVATE_PATH'), 'memory_service_unavailable')]
        with tempfile.TemporaryDirectory() as directory:
            server = self.server(directory)
            for error, code in cases:
                with self.subTest(code=code, type=type(error).__name__), \
                     patch.object(server, '_api', side_effect=error):
                    reply = self.remember(server)
                    result = self.assert_tool_response(reply, 'synthetic-call', is_error=True)
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['error']['code'], code)
                    self.assertTrue(result['error']['retryable'])
                    self.assertNotIn('SYNTHETIC_PRIVATE_PATH', json.dumps(reply))

    def test_incomplete_write_envelopes_never_become_success_or_missing_result(self):
        malformed = [None, {}, {'ok': True, 'memoryGeneration': 1, 'data': {}},
                     {'ok': True, 'memoryGeneration': True, 'data': {'memoryIds': ['fake'], 'committedGeneration': 1}},
                     {'ok': True, 'memoryGeneration': 1, 'data': {'memoryIds': [], 'committedGeneration': 1}},
                     {'ok': True, 'memoryGeneration': 1, 'data': {'memoryIds': ['fake'], 'committedGeneration': 2}}]
        with tempfile.TemporaryDirectory() as directory:
            server = self.server(directory)
            for value in malformed:
                with self.subTest(value=value), patch.object(server, '_api', return_value=value):
                    result = self.assert_tool_response(self.remember(server), 'synthetic-call', is_error=True)
                    self.assertEqual(result['error']['code'], 'memory_response_invalid')
            self.assertFalse((Path(directory) / 'credentials.json').exists())

    def test_non_json_backend_values_return_a_tool_error(self):
        with tempfile.TemporaryDirectory() as directory:
            server = self.server(directory)
            for value in (None, {'bad': object()}, {'bad': float('nan')}):
                with self.subTest(type=type(value).__name__), patch.object(server, '_tool', return_value=value):
                    result = self.assert_tool_response(self.remember(server), 'synthetic-call', is_error=True)
                    self.assertEqual(result['error']['code'], 'memory_response_invalid')

    def test_invalid_utf8_is_protocol_error_then_next_valid_write_still_has_result(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'isolated-stdio'
            init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'}
            write = {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
                'name': 'memory_remember', 'arguments': {'content': '合成中文写入', 'source': 'user'}}}
            line = json.dumps(write, ensure_ascii=False) + '\n'
            completed = subprocess.run([sys.executable, '-X', 'utf8=0', str(SCRIPT),
                '--data-dir', str(data), '--resource-dir', str(data)],
                input=(json.dumps(init)+'\n').encode('utf-8') + line.encode('gbk') + line.encode('utf-8'),
                capture_output=True, cwd=ROOT, timeout=30,
                env={**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'})
            self.assertEqual(completed.returncode, 0, completed.stderr.decode('utf-8', errors='strict'))
            replies = [json.loads(line) for line in completed.stdout.decode('utf-8', errors='strict').splitlines()]
            self.assertEqual(len(replies), 3)
            self.assertEqual(replies[1]['error']['code'], -32700)
            self.assertNotIn('result', replies[1])
            saved = self.assert_tool_response(replies[2], 2, is_error=False)
            self.assertEqual(saved['memoryGeneration'], 1)  # Bad frame did not write.

    def test_separate_stdio_processes_share_core_store_and_utf8(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "codex-memory"
            saved = launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_remember", "arguments": {
                "content": "用户偏好使用中文，且每个 Codex 对话都可以检索此记忆。", "source": "user", "source_id": "synthetic-chat-7"}}}])[1]
            saved_data = self.assert_tool_response(saved, 2, is_error=False)
            self.assertEqual(saved_data["memoryGeneration"], 1)
            saved_again = launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_remember", "arguments": {
                "content": "用户偏好使用中文，且每个 Codex 对话都可以检索此记忆。", "source": "user", "source_id": "synthetic-chat-7"}}}])[1]
            self.assertGreater(self.assert_tool_response(saved_again, 2, is_error=False)["memoryGeneration"], 1)
            searched = launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "中文 Codex 对话"}}}])[1]
            item = searched["result"]["structuredContent"]["data"]["items"][0]
            self.assertIn("中文", item["content"])
            self.assertTrue(item["provenance"][0]["sourceId"].startswith("codex:user:"))
            self.assertIn("caller-reported-user", item["sourceAttribution"])
            self.assertEqual(item["perspective"], "self")
            item_ids = [row["memoryId"] for row in searched["result"]["structuredContent"]["data"]["items"]]
            forgotten = launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_forget", "arguments": {"memory_ids": item_ids, "reason": "synthetic test cleanup"}}}])[1]
            self.assertGreater(forgotten["result"]["structuredContent"]["memoryGeneration"], saved["result"]["structuredContent"]["memoryGeneration"])
            after = launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "中文 Codex 对话"}}}])[1]
            self.assertEqual(after["result"]["structuredContent"]["data"]["items"], [])

    def test_bad_arguments_are_rejected_without_writing_or_scope_override(self):
        from adapters.codex_mcp import CodexMemoryMCP
        with tempfile.TemporaryDirectory() as directory:
            server = CodexMemoryMCP(Path(directory))
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            for args in (
                {"content": "must reject", "source": "user", "scope": {"namespace": "elsewhere"}},
                {"content": "must reject", "source": "quoted_user", "source_id": "x"},
                {"content": "must reject", "source": "user", "extra": True},
                {"content": "must reject", "source": "assistant", "kind": "fact"},
                {"content": " ", "source": "user"},
            ):
                result = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "memory_remember", "arguments": args}})
                self.assertTrue(result["result"]["isError"])
            status = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "memory_status", "arguments": {}}})
            self.assertEqual(status["result"]["structuredContent"]["memoryGeneration"], 0)
            self.assertEqual(status["result"]["structuredContent"]["dataDirectory"], str(Path(directory).resolve()))

    def test_assistant_can_record_confirmed_event_but_not_user_fact(self):
        from adapters.codex_mcp import CodexMemoryMCP
        with tempfile.TemporaryDirectory() as directory:
            server = CodexMemoryMCP(Path(directory))
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            success = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "memory_remember", "arguments": {"content": "已验证 Codex MCP 接入并通过中文回归。", "source": "assistant", "source_id": "thread-123"}}})
            memory_id = success["result"]["structuredContent"]["data"]["memoryIds"][0]
            search = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "memory_search", "arguments": {"query": "中文回归 Codex MCP"}}})
            item = next(row for row in search["result"]["structuredContent"]["data"]["items"] if row["memoryId"] == memory_id)
            self.assertEqual(item["kind"], "event")
            self.assertIn("assistant-reported synthesis", item["sourceAttribution"])

    def test_stable_credentials_do_not_bump_generation_between_read_only_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "codex-memory"
            def status():
                return launch(data, [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "memory_status", "arguments": {}}}])[1]["result"]["structuredContent"]
            first = status()
            second = status()
            self.assertEqual(first["memoryGeneration"], second["memoryGeneration"])
            self.assertTrue((data / "credentials.json").is_file())

    def test_original_bridge_remains_read_only(self):
        from adapters.mcp import TOOLS as original_tools
        self.assertEqual({tool["name"] for tool in original_tools}, {"memory_search", "memory_capabilities"})
        self.assertNotIn("memory_remember", {tool["name"] for tool in original_tools})
        self.assertNotIn("memory_forget", {tool["name"] for tool in original_tools})

    def test_stdio_errors_and_notifications(self):
        from adapters.codex_mcp import CodexMemoryMCP
        with tempfile.TemporaryDirectory() as directory:
            server = CodexMemoryMCP(Path(directory))
            self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
            bad = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
            self.assertTrue(bad["result"]["isError"])
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            unknown = server.handle({"jsonrpc": "2.0", "id": 5, "method": "does_not_exist"})
            self.assertEqual(unknown["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
