"""Export one sanitized committed tree as a NEW root, never rewrite old history.

This is a path-boundary check, not a content DLP or a claim about all Git history.
The old branch/remotes and any older bundles remain untouched. No push.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re

from core.utf8_io import configure_utf8_io, run_utf8

ROOT = Path(__file__).resolve().parents[1]
DENIED = re.compile(r'(^|/)(state|models|node_modules|__pycache__|test-data)(/|$)|'
    r'(^|/)(assets\.local|asset-relocation|memory-import(?:\.local)?)\.json$|'
    r'(^|/)runtime/|(^|/)offline-memory\.js$|(^|/)router\.local\.json$|\.(bundle|sqlite3?|db|jsonl|pem|key|p12|pfx)$|'
    r'(-wal|-shm|-journal)$|(^|/)\.env($|\.(?!example$))', re.I)


def export_clean_bundle(repository=ROOT, *, name='memory-v2.3', local_only=()):
    repository = Path(repository).resolve()
    if repository != ROOT and not repository.is_relative_to(ROOT):
        raise ValueError('export repository must be inside this checkout')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', name):
        raise ValueError('invalid export name')
    def git(*args, **kwargs):
        return run_utf8(['git', '-c', 'core.quotepath=false', '-c', 'commit.gpgsign=false', *args],
                        cwd=repository, capture_output=True, check=True, timeout=120, **kwargs).stdout.strip()
    if git('rev-parse', '--show-toplevel').replace('\\','/').casefold() != repository.as_posix().casefold():
        raise ValueError('export must use the repository root, not a parent repository')
    git('diff', '--quiet'); git('diff', '--cached', '--quiet')
    untracked = set(filter(None, git('ls-files', '--others', '--exclude-standard', '-z').split('\0')))
    if untracked - set(local_only):
        raise ValueError('untracked non-ignored source files must be committed or excluded explicitly')
    tree = git('rev-parse', 'HEAD^{tree}')
    raw = git('ls-tree', '-rz', '--full-tree', 'HEAD')
    for record in raw.split('\0'):
        if not record:
            continue
        metadata, path = record.split('\t', 1)
        mode, kind, _ = metadata.split(' ')
        if mode not in ('100644', '100755') or kind != 'blob' or DENIED.search(path):
            raise ValueError('unsafe export tree path: ' + path)
    ref = 'refs/heads/export/' + name
    existing = run_utf8(['git', 'show-ref', '--verify', '--quiet', ref], cwd=repository, timeout=15)
    if existing.returncode != 1:
        raise ValueError('export ref already exists or cannot be checked; choose a new name')
    output = repository / 'runtime/artifacts' / (name + '.bundle')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError('export destination already exists')
    # No -p argument: the root has the SAME sanitized tree and ZERO old parents.
    env = {**os.environ, 'GIT_AUTHOR_NAME': 'Codex', 'GIT_AUTHOR_EMAIL': 'codex@local.invalid',
           'GIT_COMMITTER_NAME': 'Codex', 'GIT_COMMITTER_EMAIL': 'codex@local.invalid'}
    commit = git('commit-tree', tree, '-m', 'export: v2.3 clean source tree without inherited history', env=env)
    git('update-ref', ref, commit, '0' * len(commit))  # CAS: never overwrite an existing ref.
    if git('rev-list', '--count', ref) != '1' or len(git('rev-list', '--parents', '-n', '1', ref).split()) != 1:
        raise ValueError('export is not an independent single root')
    # Bundle ONLY this ref, never --all (which would include private old history).
    git('bundle', 'create', str(output), ref)
    git('bundle', 'verify', str(output))
    heads = git('bundle', 'list-heads', str(output))
    if heads != commit + ' ' + ref:
        raise ValueError('unexpected bundle refs')
    with output.open('rb') as stream:
        header = stream.readline()
        if not header.startswith(b'# v'):
            raise ValueError('invalid bundle header')
        for line in stream:
            if line in (b'\n', b'\r\n'):
                break
            if line.startswith(b'-'):
                raise ValueError('bundle has history prerequisites')
    return {'bundle': str(output), 'root': commit, 'ref': ref, 'sourceTree': tree,
            'excludedUntrackedPaths': sorted(untracked & set(local_only))}


def main(argv=None):
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default='memory-v2.3')
    parser.add_argument('--local-only', action='append', default=[], help='exact untracked path to preserve but exclude from committed-tree export')
    args = parser.parse_args(argv)
    result = export_clean_bundle(name=args.name, local_only=args.local_only)
    for key, value in result.items():
        print(key + '=' + value)


if __name__ == '__main__':
    main()
