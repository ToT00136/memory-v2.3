"""Bounded repository-local gitignore rules, supplied only by pinned/snapshot readers.

No Git config, global excludes, filesystem discovery or source reads happen here.
Directory pruning follows Git: a child cannot re-include an excluded parent.
"""
from fnmatch import fnmatchcase
from functools import lru_cache
import os

from memory_service.security import APIError

MAX_IGNORE_BYTES = 65536


def _trim(line):
    while line.endswith(' '):
        backslashes = len(line[:-1]) - len(line[:-1].rstrip('\\'))
        if backslashes % 2:
            break
        line = line[:-1]
    return line


def _unescape(pattern):
    result, i = '', 0
    while i < len(pattern):
        if pattern[i] == '\\' and i + 1 < len(pattern):
            i += 1
            result += {'*': '[*]', '?': '[?]', '[': '[[]'}.get(pattern[i], pattern[i])
        else:
            result += pattern[i]
        i += 1
    return result


def _glob(patterns, parts):
    @lru_cache(None)
    def match(i, j):
        if i == len(patterns):
            return j == len(parts)
        if patterns[i] == '**':
            return match(i + 1, j) or j < len(parts) and match(i, j + 1)
        return j < len(parts) and fnmatchcase(parts[j], patterns[i]) and match(i + 1, j + 1)
    return match(0, 0)


class GitIgnore:
    def __init__(self):
        self.rules = {}
        self.bytes = self.count = 0

    def add(self, base, raw):
        self.bytes += len(raw)
        if len(raw) > MAX_IGNORE_BYTES or self.bytes > 1048576:
            raise APIError(413, 'gitignore_budget_exhausted')
        try:
            lines = raw.decode('utf-8-sig').splitlines()
        except UnicodeError as error:
            raise APIError(422, 'invalid_gitignore') from error
        rules = []
        for line in lines:
            line = _trim(line)
            if not line or line.startswith('#'):
                continue
            negated = line.startswith('!')
            line = line[1:] if negated else line
            directory = line.endswith('/')
            line = line[:-1] if directory else line
            anchored = line.startswith('/')
            line = line[1:] if anchored else line
            if not line:
                continue
            self.count += 1
            if self.count > 10000 or len(line) > 4096 or line.count('/') > 64:
                raise APIError(413, 'gitignore_budget_exhausted')
            if any(mark in line for mark in ('[[:', '[[.', '[[=')):
                raise APIError(422, 'unsupported_gitignore_pattern')
            pattern = _unescape(line)
            if os.name == 'nt':
                pattern = pattern.casefold()
            rules.append((tuple(pattern.split('/')), not anchored and '/' not in line, directory, negated))
        self.rules[base.rstrip('/')] = rules

    def ignored(self, path, *, directory=False):
        parts = tuple(path.split('/'))
        for end in range(1, len(parts) + 1):
            is_directory = end < len(parts) or directory
            excluded = False
            for depth in range(end):
                base = '/'.join(parts[:depth])
                relative = parts[depth:end]
                if os.name == 'nt':
                    relative = tuple(p.casefold() for p in relative)
                for pattern, basename, dirs_only, negated in self.rules.get(base, ()):
                    if dirs_only and not is_directory:
                        continue
                    if (fnmatchcase(relative[-1], pattern[0]) if basename else _glob(pattern, relative)):
                        excluded = not negated
            if excluded:
                return True
        return False
