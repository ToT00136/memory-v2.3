"""Local OS-held locks for store initialization and single service ownership."""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import time
import warnings


class StoreFileLockError(RuntimeError):
    """An OS lock could not be acquired or released; callers must fail closed."""


class StoreLockHeldError(StoreFileLockError):
    """Another owner holds the requested exclusive OS lock."""


class StoreFileLock:
    def __init__(self, path, *, timeout=15, directory=False):
        self._fd = None
        self._mutex = None
        if path is None:
            return  # Independent in-memory databases need no filesystem lock.
        try:
            self._acquire(path, timeout, directory)
        except StoreFileLockError:
            raise
        except Exception as error:
            # No PID-file or unlocked fallback when the OS backend, open, or
            # locking operation fails (including unsupported filesystems).
            raise StoreFileLockError('exclusive memory store lock unavailable (' +
                                     type(error).__name__ + ')') from error

    def _acquire(self, path, timeout, directory):
        if directory and os.name == 'nt':
            self._acquire_mutex(path, timeout)
            return
        # Lock the directory for schema initialization. Closing another FD on
        # the DB inode itself would release SQLite's process-wide POSIX locks.
        fd = os.open(path, os.O_RDONLY if directory else os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == 'nt':
                import msvcrt
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b'\0')
                def acquire():
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                def acquire():
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            deadline = time.monotonic() + timeout
            while True:
                try:
                    acquire()
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if time.monotonic() >= deadline:
                        raise StoreLockHeldError('memory store is already in use by another process') from error
                    time.sleep(.02)
            self._fd = fd
        except BaseException:
            os.close(fd)
            raise

    def _acquire_mutex(self, path, timeout):
        # Windows cannot flock a directory. A local named mutex gives the same
        # process-death recovery without creating a schema-lock sidecar.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel.ReleaseMutex.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        key = os.path.normcase(str(Path(path).resolve())).encode('utf-8')
        name = 'Local\\ElaraMemoryInit-' + hashlib.sha256(key).hexdigest()
        handle = kernel.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        result = kernel.WaitForSingleObject(handle, int(timeout * 1000))
        if result in (0, 0x80):  # Acquired, including an abandoned prior owner.
            self._mutex = (kernel, handle)
            return
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        if result == 0x102:
            raise StoreLockHeldError('memory store is already in use by another process')
        raise ctypes.WinError(error)

    def close(self):
        try:
            self._release()
        except StoreFileLockError:
            raise
        except Exception as error:
            raise StoreFileLockError('exclusive memory store lock release failed (' +
                                     type(error).__name__ + ')') from error

    def _release(self):
        if self._mutex is not None:
            import ctypes
            kernel, handle = self._mutex
            self._mutex = None
            try:
                if not kernel.ReleaseMutex(handle):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                if not kernel.CloseHandle(handle):
                    raise ctypes.WinError(ctypes.get_last_error())
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        # Never unlink: a peer may already have opened the same lock inode.

    def __del__(self):
        # Failed HTTP fixtures and callers abandoning an idle application may
        # omit close(); don't retain its file descriptor after object collection.
        try:
            self.close()
        except Exception as error:
            warnings.warn('abandoned memory store lock failed to release (' + type(error).__name__ + ')',
                          RuntimeWarning, stacklevel=2)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
