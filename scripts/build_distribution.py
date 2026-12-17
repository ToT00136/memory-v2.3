"""Dependency-free PEP 517 backend and offline wheel/zipapp builder.

Only allowlisted source roots are walked. No state, model, runtime, account,
credential, host installation or test directory is ever packaged.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ROOTS = ('core', 'services', 'memory_core', 'memory_service', 'memory_sdk', 'adapters', 'plugins', 'sdk/js')
EXCLUDE = {'__pycache__', 'state', '.git', '.cache', 'node_modules'}


def metadata():
    raw = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
    project = raw.split('[project]', 1)[1].split('\n[', 1)[0]
    values = {}
    for name in ('name', 'version', 'description', 'requires-python'):
        match = re.search(r'^' + re.escape(name) + r'\s*=\s*"([^"\r\n]+)"', project, re.M)
        if not match:
            raise ValueError('missing build metadata: ' + name)
        values[name] = match[1]
    if not re.fullmatch(r'\d+\.\d+\.\d+', values['version']):
        raise ValueError('unsupported version format')
    return values


def sources():
    files = {}
    for directory in ROOTS:
        root = ROOT / directory
        for base, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDE and not (Path(base) / d).is_symlink()
                and not (hasattr(Path(base) / d, 'is_junction') and (Path(base) / d).is_junction()))
            for name in sorted(names):
                path = Path(base) / name
                ui_asset = path.is_relative_to(ROOT / 'services/model_router/ui') and path.suffix in ('.html', '.css', '.svg')
                if path.is_symlink() or (path.suffix not in ('.py', '.mjs', '.json', '.ts') and not ui_asset):
                    continue
                if path.suffix == '.json' and path.name not in ('v2.schema.json', 'memory-v2.schema.json', 'package.json'):
                    continue
                if not path.resolve().is_relative_to(ROOT):
                    raise ValueError('source path escaped distribution root')
                files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    return files


def dist_info():
    values = metadata()
    name = values['name'].replace('-', '_') + '-' + values['version']
    prefix = name + '.dist-info/'
    meta = ('Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nSummary: {description}\n'
            'Requires-Python: {requires-python}\n\n').format(**values)
    return name, {prefix + 'METADATA': meta.encode(),
        prefix + 'WHEEL': b'Wheel-Version: 1.0\nGenerator: memory-stdlib-backend\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
        prefix + 'entry_points.txt': b'[console_scripts]\nmemory-service = memory_service.__main__:main\nmemory-model-router = services.model_router.__main__:main\nmemory-migrate = memory_core.migration:main\nmemory-mcp = adapters.mcp:main\n'}


def get_requires_for_build_wheel(config_settings=None): return []
def get_requires_for_build_sdist(config_settings=None): return []


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    name, files = dist_info()
    for relative, data in files.items():
        target = Path(metadata_directory) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return name + '.dist-info'


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name, info = dist_info()
    files = {**sources(), **info}
    record = io.StringIO(newline='')
    writer = csv.writer(record, lineterminator='\n')
    for path, data in sorted(files.items()):
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
        writer.writerow([path, 'sha256=' + encoded, len(data)])
    record_name = name + '.dist-info/RECORD'
    writer.writerow([record_name, '', ''])
    files[record_name] = record.getvalue().encode()
    filename = name + '-py3-none-any.whl'
    _zip(Path(wheel_directory) / filename, files)
    return filename


def _zip(destination, files):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.tmp')
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                item = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_DEFLATED
                item.external_attr = 0o644 << 16
                archive.writestr(item, data)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def build_sdist(sdist_directory, config_settings=None):
    name, _ = dist_info()
    files = sources()
    for file in ('pyproject.toml', 'README.md', 'scripts/build_distribution.py'):
        files[file] = (ROOT / file).read_bytes()
    target = Path(sdist_directory) / (name + '.tar.gz')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    try:
        with tarfile.open(temporary, 'w:gz') as archive:
            for path, data in sorted(files.items()):
                item = tarfile.TarInfo(name + '/' + path)
                item.size, item.mode = len(data), 0o644
                archive.addfile(item, io.BytesIO(data))
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target.name


def build_zipapp(destination):
    files = sources()
    files['__main__.py'] = b'from memory_service.__main__ import main\nmain()\n'
    _zip(Path(destination), files)


def main(argv=None):
    import sys
    sys.path.insert(0, str(ROOT))
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/artifacts')
    parser.add_argument('--zipapp', action='store_true')
    args = parser.parse_args(argv)
    print(args.output / build_wheel(args.output))
    if args.zipapp:
        target = args.output / 'memory-service.pyz'
        build_zipapp(target)
        print(target)


if __name__ == '__main__':
    main()
