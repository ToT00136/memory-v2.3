"""Read immutable Git objects without checkout, filters, hooks or repository code."""
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

from memory_service.security import APIError
from .javascript import EXTENSIONS


def bounded_git(root, args, *, maximum, timeout=15, git_directory=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0',
               GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
    command = ['git', '-C', str(root)]
    if git_directory:
        command += ['--git-dir=' + str(git_directory)]
    proc = subprocess.Popen(command + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=env)
    chunks, output, stopped = queue.Queue(maxsize=4), bytearray(), threading.Event()
    def reader():
        try:
            while not stopped.is_set():
                data = proc.stdout.read(65536)
                while not stopped.is_set():
                    try:
                        chunks.put(data, timeout=.05)
                        break
                    except queue.Full:
                        continue
                if not data:
                    return
        except (OSError, ValueError):
            return
    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    end = time.monotonic() + timeout
    try:
        while True:
            try:
                chunk = chunks.get(timeout=max(.001, end - time.monotonic()))
            except queue.Empty:
                raise APIError(429, 'git_budget_exhausted') from None
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > maximum or time.monotonic() > end:
                raise APIError(413, 'request_too_large')
        if proc.wait(timeout=max(.001, end - time.monotonic())):
            raise APIError(422, 'git_revision_unavailable')
        return bytes(output)
    finally:
        stopped.set()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        thread.join(timeout=2)
        proc.stdout.close()


def capture_revision(registration, revision, ignores):
    if not isinstance(revision, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./~^{}@+-]{0,199}', revision):
        raise APIError(400, 'unsupported_revision')
    root = registration['root']
    directory = Path(registration.get('gitDirectory', root / '.git'))
    if not directory.exists():
        raise APIError(400, 'unsupported_revision')
    if not directory.is_dir() or not directory.resolve().is_relative_to(root):
        raise APIError(422, 'unsafe_repository_path')
    for parent in (directory, *directory.parents):
        if parent.is_symlink() or (hasattr(parent, 'is_junction') and parent.is_junction()):
            raise APIError(422, 'unsafe_repository_path')
        if parent == root:
            break
    # Alternates can redirect object reads outside the registered repository.
    if (directory / 'objects/info/alternates').exists():
        raise APIError(422, 'unsafe_repository_path')
    if (directory / 'commondir').exists():
        raise APIError(422, 'unsafe_repository_path')
    # Git's local config can include outside files. Inspect the bounded file
    # directly, before invoking Git, rather than asking git-config to expand it.
    for name in ('config', 'HEAD', 'packed-refs', 'objects', 'refs'):
        path = directory / name
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise APIError(422, 'unsafe_repository_path')
    config = directory / 'config'
    if config.exists():
        if config.stat().st_size > 65536:
            raise APIError(413, 'request_too_large')
        raw = config.read_text(encoding='utf-8')
        if re.search(r'(?im)^\s*\[\s*include|alternaterefscommand|partialclone|promisor', raw):
            raise APIError(422, 'unsafe_repository_path')
    entries = 0
    for subdirectory in ('objects', 'refs'):
        for base, directories, names in os.walk(directory / subdirectory, followlinks=False):
            for name in directories + names:
                path = Path(base) / name
                entries += 1
                if entries > 100000:
                    raise APIError(413, 'request_too_large')
                if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
                    raise APIError(422, 'unsafe_repository_path')
    limits = registration.get('limits', {})
    max_files = min(limits.get('maxFiles', 2000), 20000)
    max_file = min(limits.get('maxFileBytes', 1048576), 4194304)
    max_total = min(limits.get('maxTotalBytes', 16777216), 134217728)
    timeout = min(limits.get('maxIndexSeconds', 30), 120)
    started = time.monotonic()
    def run(args, maximum):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise APIError(429, 'git_budget_exhausted')
        return bounded_git(root, args, maximum=maximum, timeout=remaining, git_directory=directory)
    commit = run(['rev-parse', '--verify', '--end-of-options', revision + '^{commit}'], 128).strip().decode('ascii')
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', commit):
        raise APIError(422, 'git_revision_unavailable')
    manifest = run(['ls-tree', '-r', '-l', '-z', commit], min(16777216, max_files * 8192))
    from .ignore import GitIgnore, MAX_IGNORE_BYTES
    policy, records = GitIgnore(), []
    for record in manifest.split(b'\0'):
        if not record:
            continue
        header, encoded_path = record.split(b'\t', 1)
        mode, kind, oid, size = header.split()
        path = encoded_path.decode('utf-8')
        parts = path.split('/')
        if any(p in ignores or p.startswith('.env') for p in parts):
            continue
        if any(p in ('', '.', '..') for p in parts) or '\\' in path or ':' in path:
            raise APIError(422, 'unsafe_repository_path')
        records.append((path, mode, kind, oid, size))
    for path, mode, kind, oid, size in sorted(records, key=lambda row: row[0].count('/')):
        if path.rsplit('/', 1)[-1] != '.gitignore':
            continue
        parent = path.rpartition('/')[0]
        if parent and policy.ignored(parent, directory=True):
            continue
        if mode not in (b'100644', b'100755') or kind != b'blob':
            raise APIError(422, 'unsafe_repository_path')
        if int(size) > MAX_IGNORE_BYTES:
            raise APIError(413, 'gitignore_budget_exhausted')
        policy.add(parent, run(['cat-file', 'blob', oid.decode('ascii')], MAX_IGNORE_BYTES))
    files, total = [], 0
    for path, mode, kind, oid, size in records:
        if policy.ignored(path):
            continue
        if mode not in (b'100644', b'100755') or kind != b'blob':
            raise APIError(422, 'unsafe_repository_path')
        if not path.endswith(EXTENSIONS):
            continue
        size = int(size)
        total += size
        if size > max_file or total > max_total or len(files) >= max_files:
            raise APIError(413, 'request_too_large')
        blob = run(['cat-file', 'blob', oid.decode('ascii')], size)
        if len(blob) != size:
            raise APIError(409, 'repository_changed')
        files.append((path, blob))
    return files, commit
