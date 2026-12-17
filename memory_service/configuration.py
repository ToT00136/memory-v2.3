"""Explicit configuration injection; generic hosts never discover channel state."""
import copy
import json
import hashlib
import threading
from pathlib import Path
from typing import Protocol


def scope_memory_policy(configuration, registration):
    """A scope overrides only its explicit fields, including explicit false."""
    base = copy.deepcopy(configuration.get('memory', {}))
    override = registration.get('memory', {})
    if not isinstance(base, dict) or not isinstance(override, dict):
        raise ValueError('invalid memory configuration')
    for key, value in override.items():
        if key in ('gestalt', 'inertia', 'reflection', 'embedding') and isinstance(value, dict) and isinstance(base.get(key, {}), dict):
            base[key] = {**base.get(key, {}), **value}
        else:
            base[key] = copy.deepcopy(value)
    return base


class Configuration(Protocol):
    config_file: Path | None

    def read(self) -> dict: ...
    def policy(self, account_scope, chat_key, require_enabled=True) -> tuple: ...


class RegisteredConfiguration:
    """Compatibility ingress uses only administrator-registered account/chat pairs."""
    def __init__(self, value=None, *, config_file=None):
        self.config_file = Path(config_file) if config_file else None
        self.value = copy.deepcopy(value or {})
        self._cache_lock = threading.RLock()
        self._cache_signature = None
        self._cache_value = None
        self.read()  # Invalid JSON is a startup failure, never default permission.

    def read(self):
        if self.config_file:
            with self._cache_lock:
                before = self.config_file.stat()
                signature = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                if signature == self._cache_signature:
                    return copy.deepcopy(self._cache_value)
                value = json.loads(self.config_file.read_text(encoding='utf-8-sig'))
                after = self.config_file.stat()
                if signature != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError('configuration changed while reading')
                value = self._snapshot(value)
                self._cache_signature, self._cache_value = signature, value
                return copy.deepcopy(value)
        return self._snapshot(copy.deepcopy(self.value))

    @staticmethod
    def _snapshot(value):
        if not isinstance(value, dict) or not isinstance(value.get('memory', {}), dict):
            raise ValueError('invalid memory configuration')
        result = ConfigurationSnapshot(value)
        result.credentials_digest = hashlib.sha256(json.dumps(value.get('credentials', []), sort_keys=True,
            ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
        result.revision = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
            separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
        return result

    def policy(self, account_scope, chat_key, require_enabled=True):
        from services.MemoryService import ApiError
        cfg = self.read()
        memory = cfg.get('memory', {})
        if require_enabled and memory.get('enabled') is not True:
            raise ApiError(403, 'memory_disabled')
        if not any(row.get('accountScope') == account_scope and row.get('chatKey') == chat_key
                   for row in cfg.get('legacyScopes', [])):
            raise ApiError(403, 'scope_not_registered')
        return cfg, memory

    def recovery_chats(self, account_scope):
        from services.MemoryService import ApiError
        cfg = self.read()
        if (cfg.get('memory', {}).get('journal') or {}).get('enabled') is not True:
            raise ApiError(403, 'journal_disabled')
        return [r['chatKey'] for r in cfg.get('legacyScopes', [])
                if r.get('accountScope') == account_scope and self.policy(account_scope, r['chatKey'])]


class ConfigurationSnapshot(dict):
    """Copy-isolated parsed config with hashes computed once per file revision."""
