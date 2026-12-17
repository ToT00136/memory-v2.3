"""Explicit UTF-8 process boundaries, independent of Windows ACP/UTF-8 mode.

File callers still specify their encodings. This module never monkey-patches
open(), pathlib, locale, or global subprocess functions and does not set
PYTHONUTF8. Only text pipes/protocols use the helpers; native binary output stays
with its original decoder.
"""
import os
import subprocess
import sys


def configure_utf8_io():
    for name in ('stdin', 'stdout', 'stderr'):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure is not None:
            try:
                reconfigure(encoding='utf-8', errors='strict' if name == 'stdin' else 'backslashreplace')
            except (ValueError, OSError):
                pass  # Closed/redirected streams are not an OS file-encoding policy.


def utf8_environment(env=None):
    result = dict(os.environ if env is None else env)
    result['PYTHONIOENCODING'] = 'utf-8'
    return result


def _text_options(options):
    options = dict(options)
    options.setdefault('encoding', 'utf-8')
    options['env'] = utf8_environment(options.get('env'))
    return options


def run_utf8(*args, **kwargs):
    return subprocess.run(*args, **_text_options(kwargs))


def popen_utf8(*args, **kwargs):
    return subprocess.Popen(*args, **_text_options(kwargs))


def check_output_utf8(*args, **kwargs):
    return subprocess.check_output(*args, **_text_options(kwargs))
