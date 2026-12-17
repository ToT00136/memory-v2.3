"""Failed store construction must not retain SQLite handles on any platform."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore


class StoreResourceLifetimeTests(unittest.TestCase):
    def test_invalid_cognitive_settings_close_the_partially_constructed_store(self):
        module = importlib.import_module('core.memory.MemoryStore')
        connect = sqlite3.connect
        settings = (
            {'inertia': {'enabled': 'yes'}},
            {'gestalt': {'enabled': 'yes'}},
            {'inertia': {'enabled': True, 'maxMultiplier': -1}},
            {'gestalt': {'enabled': True, 'maxCompletions': 0}},
            {'inertia': {'enabled': True},
             'gestalt': {'enabled': True, 'maxCompletions': 0}},
        )
        with tempfile.TemporaryDirectory() as directory:
            for index, config in enumerate(settings):
                with self.subTest(config=config):
                    connections = []

                    def capture_connection(*args, **kwargs):
                        db = connect(*args, **kwargs)
                        connections.append(db)
                        return db

                    try:
                        path = Path(directory) / ('invalid-' + str(index) + '.sqlite3')
                        with patch.object(module.sqlite3, 'connect', side_effect=capture_connection):
                            with self.assertRaises(ValueError):
                                MemoryStore(path, **config)
                        self.assertEqual(len(connections), 1)
                        with self.assertRaisesRegex(sqlite3.ProgrammingError, 'closed'):
                            connections[0].execute('SELECT 1')
                        # Windows refuses this while the SQLite file is open.
                        path.unlink()
                    finally:
                        for db in connections:
                            db.close()


if __name__ == '__main__':
    unittest.main()
