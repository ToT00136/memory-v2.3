"""Mocked Windows schema-lock API contracts; no Windows host or OS handles."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory.StoreFileLock import StoreFileLock, StoreFileLockError, StoreLockHeldError


class WindowsSchemaMutexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    @contextmanager
    def backend(self, *, handle=123, wait=0, release=1, close=1):
        kernel = Mock()
        kernel.CreateMutexW.return_value = handle
        kernel.WaitForSingleObject.return_value = wait
        kernel.ReleaseMutex.return_value = release
        kernel.CloseHandle.return_value = close
        with patch.object(ctypes, 'WinDLL', return_value=kernel, create=True), \
                patch.object(ctypes, 'get_last_error', return_value=5, create=True), \
                patch.object(ctypes, 'WinError',
                             side_effect=lambda code: OSError(code, 'synthetic Windows failure'),
                             create=True):
            yield kernel

    def test_create_and_wait_failures_leave_no_owned_mutex(self):
        for handle, wait in ((0, 0), (123, 0xFFFFFFFF), (123, 13)):
            with self.subTest(handle=handle, wait=wait), self.backend(handle=handle, wait=wait) as kernel:
                lock = StoreFileLock(None)
                with self.assertRaises(OSError):
                    lock._acquire_mutex(self.directory, timeout=0)
                self.assertIsNone(lock._mutex)
                kernel.ReleaseMutex.assert_not_called()
                if handle:
                    kernel.CloseHandle.assert_called_once_with(handle)
                else:
                    kernel.WaitForSingleObject.assert_not_called()
                    kernel.CloseHandle.assert_not_called()

    def test_timeout_reports_another_owner_and_closes_unowned_handle(self):
        with self.backend(wait=0x102) as kernel:
            lock = StoreFileLock(None)
            with self.assertRaisesRegex(StoreLockHeldError, 'already in use'):
                lock._acquire_mutex(self.directory, timeout=0)
            self.assertIsNone(lock._mutex)
            kernel.ReleaseMutex.assert_not_called()
            kernel.CloseHandle.assert_called_once_with(123)

    def test_success_and_abandoned_owner_are_held_until_close(self):
        for wait in (0, 0x80):
            with self.subTest(wait=wait), self.backend(wait=wait) as kernel:
                lock = StoreFileLock(None)
                lock._acquire_mutex(self.directory, timeout=0)
                self.assertEqual(lock._mutex, (kernel, 123))
                kernel.WaitForSingleObject.assert_called_once_with(123, 0)
                kernel.ReleaseMutex.assert_not_called()
                kernel.CloseHandle.assert_not_called()
                # BOOL return values must remain visible to the error checks.
                self.assertIs(kernel.ReleaseMutex.restype, wintypes.BOOL)
                self.assertIs(kernel.CloseHandle.restype, wintypes.BOOL)
                lock.close()
                self.assertIsNone(lock._mutex)
                kernel.ReleaseMutex.assert_called_once_with(123)
                kernel.CloseHandle.assert_called_once_with(123)
                lock.close()
                kernel.CloseHandle.assert_called_once_with(123)

    def test_release_and_handle_close_errors_are_not_silenced(self):
        for release, close in ((0, 1), (1, 0)):
            with self.subTest(release=release, close=close), self.backend(release=release, close=close) as kernel:
                lock = StoreFileLock(None)
                lock._acquire_mutex(self.directory, timeout=0)
                with self.assertRaisesRegex(StoreFileLockError, 'lock release failed') as failure:
                    lock.close()
                self.assertIsInstance(failure.exception.__cause__, OSError)
                kernel.ReleaseMutex.assert_called_once_with(123)
                # Even an unsuccessful ReleaseMutex must try CloseHandle.
                kernel.CloseHandle.assert_called_once_with(123)


if __name__ == '__main__':
    unittest.main()
