"""Keep synthetic test scratch in the checkout, including child processes.

Python 3.13's Windows mkdir(0700) creates a non-inheriting DACL. Under a
restricted Windows token that can exclude the creating process itself. Only
tempfile's private OS facade uses the normal inherited directory ACL here;
application os.mkdir, existing ACLs and paths outside the checkout are untouched.
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import subprocess
import atexit
import shutil
import uuid
import warnings

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / 'runtime' / 'test-data'
_RUN_ROOT = None


class _TemporaryOS:
    def __getattr__(self, name):
        return getattr(os, name)

    def mkdir(self, path, mode=0o777, *, dir_fd=None):
        if os.name == 'nt' and mode == 0o700 and dir_fd is None:
            resolved = Path(os.fsdecode(path)).resolve()
            if resolved.is_relative_to(ROOT) and resolved != ROOT:
                mode = 0o777  # Windows inherits the parent ACL for this mode.
        return os.mkdir(path, mode, dir_fd=dir_fd)


def install():
    global _RUN_ROOT
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    os.environ['PYTHONIOENCODING'] = 'utf-8'
    SCRATCH.mkdir(parents=True, exist_ok=True)
    if _RUN_ROOT is None:
        inherited = os.environ.get('MEMORY_TEST_RUN_ROOT')
        if inherited:
            candidate = Path(inherited).resolve()
            if not candidate.is_relative_to(SCRATCH.resolve()) or not candidate.name.startswith('unittest-'):
                raise ValueError('invalid synthetic test run root')
            _RUN_ROOT = candidate
        else:
            _RUN_ROOT = SCRATCH / ('unittest-' + str(os.getpid()) + '-' + uuid.uuid4().hex)
            _RUN_ROOT.mkdir()
            os.environ['MEMORY_TEST_RUN_ROOT'] = str(_RUN_ROOT)
            owned = _RUN_ROOT.resolve()
            def cleanup():
                # Only this newly created process-owned root, never pre-existing tmp*.
                if owned.is_relative_to(SCRATCH.resolve()) and owned.name.startswith('unittest-'):
                    try:
                        shutil.rmtree(owned)
                    except OSError as error:
                        warnings.warn('synthetic run cleanup failed: ' + type(error).__name__, ResourceWarning)
            atexit.register(cleanup)
    for variable in ('TMP', 'TEMP', 'TMPDIR'):
        os.environ[variable] = str(_RUN_ROOT)
    tempfile.tempdir = str(_RUN_ROOT)
    if os.name == 'nt':
        tempfile._os = _TemporaryOS()


def directory_link(link, target):
    """A synthetic junction exercises Windows reparse rejection without elevation."""
    link, target = Path(link).absolute(), Path(target).resolve()
    if not link.is_relative_to(SCRATCH) or not target.is_relative_to(SCRATCH):
        raise ValueError('test link must stay under test-data')
    if os.name == 'nt':
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, timeout=10)
        if result.returncode:
            raise OSError('synthetic junction creation failed: ' + result.stderr.decode(errors='replace'))
    else:
        link.symlink_to(target, target_is_directory=True)

