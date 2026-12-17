"""Read-only Windows capture using pinned handles, never path-based file reads.

Children are opened relative to the parent handle with NtCreateFile. Reparse
points (including junctions) and volume changes are rejected. Enumeration and
reconciliation use those same handles, so renaming a root/ancestor cannot
redirect capture into another tree. This module is imported only on Windows.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack

from memory_service.security import APIError

_kernel = c.WinDLL('kernel32', use_last_error=True)
_nt = c.WinDLL('ntdll')


class _UnicodeString(c.Structure):
    _fields_ = [('Length', w.USHORT), ('MaximumLength', w.USHORT), ('Buffer', w.LPWSTR)]


class _ObjectAttributes(c.Structure):
    _fields_ = [('Length', w.ULONG), ('RootDirectory', w.HANDLE),
                ('ObjectName', c.POINTER(_UnicodeString)), ('Attributes', w.ULONG),
                ('SecurityDescriptor', w.LPVOID), ('SecurityQualityOfService', w.LPVOID)]


class _IOStatus(c.Structure):
    _fields_ = [('Status', c.c_void_p), ('Information', c.c_size_t)]


class _FileInfo(c.Structure):
    _fields_ = [('attributes', w.DWORD), ('creation', w.FILETIME), ('access', w.FILETIME),
                ('write', w.FILETIME), ('volume', w.DWORD), ('sizeHigh', w.DWORD),
                ('sizeLow', w.DWORD), ('links', w.DWORD), ('indexHigh', w.DWORD), ('indexLow', w.DWORD)]


class _BasicInfo(c.Structure):
    _fields_ = [('creation', c.c_longlong), ('access', c.c_longlong), ('write', c.c_longlong),
                ('change', c.c_longlong), ('attributes', w.DWORD)]


class _DirectoryInfo(c.Structure):
    _fields_ = [('next', w.DWORD), ('index', w.DWORD), ('creation', c.c_longlong),
                ('access', c.c_longlong), ('write', c.c_longlong), ('change', c.c_longlong),
                ('size', c.c_longlong), ('allocation', c.c_longlong), ('attributes', w.DWORD),
                ('nameBytes', w.DWORD), ('eaSize', w.DWORD), ('shortLength', c.c_byte),
                ('shortName', w.WCHAR * 12), ('fileId', c.c_longlong), ('name', w.WCHAR * 1)]


_kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
_kernel.CreateFileW.restype = w.HANDLE
_kernel.CloseHandle.argtypes = [w.HANDLE]
_kernel.CloseHandle.restype = w.BOOL
_kernel.GetFileInformationByHandle.argtypes = [w.HANDLE, c.POINTER(_FileInfo)]
_kernel.GetFileInformationByHandle.restype = w.BOOL
_kernel.GetFileInformationByHandleEx.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD]
_kernel.GetFileInformationByHandleEx.restype = w.BOOL
_kernel.ReadFile.argtypes = [w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID]
_kernel.ReadFile.restype = w.BOOL
_nt.NtCreateFile.argtypes = [c.POINTER(w.HANDLE), w.DWORD, c.POINTER(_ObjectAttributes),
    c.POINTER(_IOStatus), c.c_void_p, w.ULONG, w.ULONG, w.ULONG, w.ULONG, w.LPVOID, w.ULONG]
_nt.NtCreateFile.restype = w.LONG
_nt.RtlNtStatusToDosError.argtypes = [w.LONG]
_nt.RtlNtStatusToDosError.restype = w.ULONG

DIRECTORY, REPARSE = 0x10, 0x400
READ_ACCESS = 0x100081  # SYNCHRONIZE | FILE_READ_ATTRIBUTES | FILE_READ_DATA/LIST_DIRECTORY


def close(handle):
    if handle is not None:
        _kernel.CloseHandle(handle)


def info(handle):
    value, basic = _FileInfo(), _BasicInfo()
    if not _kernel.GetFileInformationByHandle(handle, c.byref(value)):
        raise c.WinError(c.get_last_error())
    if not _kernel.GetFileInformationByHandleEx(handle, 0, c.byref(basic), c.sizeof(basic)):
        raise c.WinError(c.get_last_error())
    if value.attributes & REPARSE:
        raise APIError(422, 'unsafe_repository_path')
    return (value.volume, value.indexHigh << 32 | value.indexLow,
            value.sizeHigh << 32 | value.sizeLow, basic.write, basic.change, value.attributes)


def child(parent, name, *, directory):
    if not name or name in ('.', '..') or any(x in name for x in ('/', '\\', ':', '\x00')):
        raise APIError(422, 'unsafe_repository_path')
    buffer = c.create_unicode_buffer(name)
    length = len(name.encode('utf-16-le'))
    string = _UnicodeString(length, length + 2, c.cast(buffer, w.LPWSTR))
    attributes = _ObjectAttributes(c.sizeof(_ObjectAttributes), parent, c.pointer(string),
                                   0x40 | 0x1000, None, None)  # CASE_INSENSITIVE | DONT_REPARSE
    result, status = w.HANDLE(), _IOStatus()
    code = _nt.NtCreateFile(c.byref(result), READ_ACCESS, c.byref(attributes), c.byref(status),
        None, 0, 7, 1, 0x200000 | 0x20 | (1 if directory else 0x40), None, 0)
    if code < 0:
        error = _nt.RtlNtStatusToDosError(code)
        if error in (4390, 4392, 4393, 1920, 1921, 681):
            raise APIError(422, 'unsafe_repository_path')
        raise c.WinError(error)
    try:
        value = info(result.value)
        if bool(value[5] & DIRECTORY) != directory:
            raise APIError(422, 'unsafe_repository_path')
    except BaseException:
        close(result.value)
        raise
    return result.value


def pin_root(path):
    # Pin the volume root, then walk each registered component by handle.
    handle = _kernel.CreateFileW(str(path.anchor), READ_ACCESS, 7, None, 3, 0x02200000, None)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        volume = info(handle)[0]
        for component in path.parts[1:]:
            next_handle = child(handle, component, directory=True)
            close(handle)
            handle = next_handle
            if info(handle)[0] != volume:
                raise APIError(422, 'unsafe_repository_path')
        return handle
    except BaseException:
        close(handle)
        raise


def names(handle):
    buffer = c.create_string_buffer(65536)
    restart = True
    while True:
        if not _kernel.GetFileInformationByHandleEx(handle, 11 if restart else 10, buffer, len(buffer)):
            error = c.get_last_error()
            if error == 18:  # ERROR_NO_MORE_FILES
                return
            raise c.WinError(error)
        restart = False
        offset = 0
        while True:
            entry = _DirectoryInfo.from_buffer(buffer, offset)
            start = offset + _DirectoryInfo.name.offset
            end = start + entry.nameBytes
            if end > len(buffer) or entry.nameBytes % 2 or start > end:
                raise APIError(409, 'snapshot_unstable')
            name = buffer.raw[start:end].decode('utf-16-le')
            if name not in ('.', '..'):
                yield name, entry.attributes
            if not entry.next:
                break
            if entry.next < _DirectoryInfo.name.offset or offset + entry.next >= len(buffer):
                raise APIError(409, 'snapshot_unstable')
            offset += entry.next


def read(handle, maximum):
    result = bytearray()
    while len(result) <= maximum:
        buffer = c.create_string_buffer(min(65536, maximum + 1 - len(result)))
        size = w.DWORD()
        if not _kernel.ReadFile(handle, buffer, len(buffer), c.byref(size), None):
            raise c.WinError(c.get_last_error())
        if not size.value:
            break
        result.extend(buffer.raw[:size.value])
    return bytes(result)


def capture(root, ignores, max_files, max_bytes, max_total):
    """Freeze an interval and recheck its files, directory entries and identities."""
    volume = info(root)[0]
    files, directories, total = [], [], 0
    from .ignore import GitIgnore, MAX_IGNORE_BYTES
    policy, policy_files = GitIgnore(), []
    with ExitStack() as handles:
        def scan(handle, prefix=''):
            nonlocal total
            if len(directories) >= 4000 or prefix.count('/') > 64:
                raise APIError(413, 'request_too_large')
            identity = info(handle)
            directories.append((handle, identity))
            entries = sorted(names(handle))
            for name, attributes in entries:
                if name != '.gitignore':
                    continue
                if attributes & (REPARSE | DIRECTORY):
                    raise APIError(422, 'unsafe_repository_path')
                current = child(handle, name, directory=False)
                try:
                    before = info(current)
                    if before[0] != volume:
                        raise APIError(422, 'unsafe_repository_path')
                    policy.add(prefix.rstrip('/'), read(current, MAX_IGNORE_BYTES))
                    if info(current) != before:
                        raise APIError(409, 'snapshot_unstable')
                    policy_files.append((prefix + name, b'', handle, name, before))
                finally:
                    close(current)
            for name, attributes in entries:
                if name in ignores or name.startswith('.env') or name.endswith(('.pem', '.key')):
                    continue
                directory = bool(attributes & DIRECTORY)
                if name == '.gitignore' or policy.ignored(prefix + name, directory=directory):
                    continue
                if attributes & REPARSE:
                    raise APIError(422, 'unsafe_repository_path')
                if not directory and not name.endswith(('.py', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx')):
                    continue
                current = child(handle, name, directory=directory)
                if directory:
                    handles.callback(close, current)
                    if info(current)[0] != volume:
                        raise APIError(422, 'unsafe_repository_path')
                    scan(current, prefix + name + '/')
                    continue
                try:
                    before = info(current)
                    if before[0] != volume:
                        raise APIError(422, 'unsafe_repository_path')
                    if len(files) >= max_files or before[2] > max_bytes:
                        raise APIError(413, 'request_too_large')
                    raw = read(current, max_bytes)
                    if info(current) != before:
                        raise APIError(409, 'snapshot_unstable')
                finally:
                    close(current)
                total += len(raw)
                if len(raw) > max_bytes or total > max_total:
                    raise APIError(413, 'request_too_large')
                files.append((prefix + name, raw, handle, name, before))
        scan(root)
        for _, _, parent, name, identity in files + policy_files:
            handle = child(parent, name, directory=False)
            try:
                if info(handle) != identity:
                    raise APIError(409, 'snapshot_unstable')
            finally:
                close(handle)
        if any(info(handle) != identity for handle, identity in directories):
            raise APIError(409, 'snapshot_unstable')
    return [(path, raw) for path, raw, *_ in files]
