"""Client state, tool lookup, input validation and implementation faults stay distinct."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters.model_memory_mcp import ModelMemoryMCP, CLIENTS


def call(bridge, name, arguments):
    return bridge.handle({'jsonrpc': '2.0', 'id': 'synthetic-id', 'method': 'tools/call',
                          'params': {'name': name, 'arguments': arguments}})


class MCPErrorCodeTests(unittest.TestCase):
    def check(self, response, code):
        self.assertEqual(response['id'], 'synthetic-id')
        self.assertTrue(response['result']['isError'])
        self.assertEqual(response['result']['structuredContent']['error']['code'], code)

    def test_remember_and_empty_status_before_handshake_report_initialize_required(self):
        with tempfile.TemporaryDirectory() as root:
            for client in CLIENTS:
                data = Path(root) / client
                bridge = ModelMemoryMCP(data, client_id=client)
                for name, args in [('memory_status', {}), ('memory_remember', {'content': '合成事实', 'source': 'user'})]:
                    with self.subTest(client=client, tool=name):
                        self.check(call(bridge, name, args), 'initialize_required')
                self.assertFalse(data.exists())

    def test_unknown_tool_and_invalid_arguments_have_different_codes(self):
        with tempfile.TemporaryDirectory() as root:
            for client in CLIENTS:
                bridge = ModelMemoryMCP(Path(root) / client, client_id=client)
                bridge.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
                with patch.object(bridge, '_api', side_effect=AssertionError('must not access store')):
                    self.check(call(bridge, 'missing_tool', {}), 'unknown_tool')
                    for name, args in [('memory_status', {'extra': 1}), ('memory_search', {}),
                                       ('memory_search', {'query': 'x' * 4001})]:
                        with self.subTest(client=client, tool=name):
                            self.check(call(bridge, name, args), 'invalid_tool_arguments')

    def test_empty_status_arguments_are_valid_after_initialize(self):
        with tempfile.TemporaryDirectory() as root:
            bridge = ModelMemoryMCP(Path(root), client_id='codex')
            bridge.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
            with patch.object(bridge, '_api', return_value={'memoryGeneration': 0, 'data': {'retrieval': 'lexical'}}):
                response = call(bridge, 'memory_status', {})
            self.assertFalse(response['result']['isError'])
            self.assertEqual(response['result']['structuredContent']['memoryGeneration'], 0)

    def test_backend_value_error_is_not_misreported_or_allowed_to_spoof_a_request_code(self):
        with tempfile.TemporaryDirectory() as root:
            bridge = ModelMemoryMCP(Path(root), client_id='codex')
            bridge.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
            with patch.object(bridge, '_api', side_effect=ValueError('INTERNAL_SENTINEL initialize_required')):
                response = call(bridge, 'memory_status', {})
            self.check(response, 'memory_internal_error')
            self.assertNotIn('INTERNAL_SENTINEL', str(response))
