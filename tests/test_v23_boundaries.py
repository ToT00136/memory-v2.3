import pathlib
import tempfile
import unittest
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication, ApiError


class BoundariesTests(unittest.TestCase):
    def test_explicit_configuration_needs_no_channel_files(self):
        test_data = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        test_data.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=test_data) as root:
            cfg = RegisteredConfiguration({'memory': {'enabled': True}, 'legacyScopes': [
                {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:7'}]})
            app = MemoryApplication(root, configuration=cfg)
            try:
                self.assertIsNotNone(app.store)
                self.assertIsNone(app.account_file)
                self.assertTrue(app.policy('a' * 64, 'wechat:private:7')[1]['enabled'])
                with self.assertRaises(ApiError):
                    app.policy('a' * 64, 'wechat:private:8')
                self.assertFalse((pathlib.Path(root) / 'state/weflow').exists())
            finally:
                app.close()

    def test_invalid_configuration_fails_closed(self):
        with self.assertRaises(ValueError):
            RegisteredConfiguration({'memory': False})
