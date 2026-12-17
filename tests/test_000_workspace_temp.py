"""Discovery bootstrap for synthetic, checkout-local temporary directories."""
from pathlib import Path
import tempfile
import unittest

from tests.workspace_temp import SCRATCH, install

install()


class WorkspaceTemporaryDirectoryTests(unittest.TestCase):
    def test_temporary_directory_is_local_writable_and_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            self.assertTrue(target.is_relative_to(SCRATCH))
            file = target / 'synthetic.txt'
            file.write_text('synthetic', encoding='utf-8')
            self.assertEqual(file.read_text(encoding='utf-8'), 'synthetic')
        self.assertFalse(target.exists())

