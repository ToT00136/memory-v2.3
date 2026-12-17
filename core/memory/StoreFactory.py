"""One local-only embedding policy and store constructor for legacy and v2.

No host discovery, model download, remote provider or credential lookup. Missing
assets explicitly degrade to lexical. Successful ONNX sessions are shared across
scope stores, not reloaded for each namespace.
"""
from functools import lru_cache
import json
import math
from pathlib import Path
import sys


def embedding_paths(resource_dir, memory):
    from core.assets import resource_root, asset_path
    root = resource_root(resource_dir)
    raw = memory.get('embedding')
    cfg = {} if raw is None else {'enabled': False} if raw is False else raw
    if not isinstance(cfg, dict):
        raise ValueError('embedding configuration must be an object')
    def location(value, default):
        path = Path(value) if value else default
        return (root / path).resolve() if not path.is_absolute() else asset_path(path)
    vendor = root / 'runtime' / ('vendor313' if sys.version_info[:2] == (3, 13) else 'vendor')
    if not vendor.is_dir():
        vendor = root / 'runtime/vendor'
    return cfg, location(cfg.get('modelDir'), root / 'models/bge-small-zh-v1.5'), location(cfg.get('vendorDir'), vendor)


def embedding_signature(resource_dir, memory):
    cfg, model, vendor = embedding_paths(resource_dir, memory)
    paths = [model / 'config.json', model / 'tokenizer.json', model / '1_Pooling/config.json',
             model / 'provenance/BAAI/1_Pooling/config.json']
    if model.is_dir():
        paths.extend(sorted((model / 'onnx').glob('*.onnx*')))
    return (json.dumps(cfg, sort_keys=True, allow_nan=False), str(model), str(vendor),
            memory.get('enabled', True), tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) if p.is_file()
                else (str(p), None, None) for p in paths))


@lru_cache(maxsize=2)
def _load_local(model_dir, vendor_dir, signature):
    from core.memory.DenseRecall import OnnxEmbedder
    return OnnxEmbedder(model_dir, vendor_dir, pooling=json.loads(signature[0]).get('pooling', 'cls'))


def create_embedder(resource_dir, memory):
    cfg, model, vendor = embedding_paths(resource_dir, memory)
    backend = cfg.get('backend', 'auto')
    if type(cfg.get('enabled', True)) is not bool or backend not in ('auto', 'onnx', 'lexical', 'none'):
        raise ValueError('invalid local embedding policy')
    if memory.get('enabled', True) is False or not cfg.get('enabled', True) or backend in ('lexical', 'none'):
        return None, {'backend': 'lexical', 'reason': 'explicitly_disabled', 'available': False}
    if not model.is_dir():
        return None, {'backend': 'lexical', 'reason': 'local_model_absent', 'available': False}
    try:
        obj = _load_local(str(model), str(vendor), embedding_signature(resource_dir, memory))
        return obj, {'backend': 'onnx-cpu', 'name': obj.name, 'dimension': obj.dimension,
                     'maxInputTokens': obj.max_length, 'available': True, 'network': False}
    except Exception as error:
        return None, {'backend': 'lexical', 'reason': 'local_initialization_failed',
                      'errorType': type(error).__name__, 'available': False}


def store_signature(resource_dir, memory):
    settings = {k: memory.get(k) for k in ('enabled', 'halfLifeDays', 'inertia', 'gestalt', 'reflection')}
    return json.dumps(settings, sort_keys=True, allow_nan=False), embedding_signature(resource_dir, memory)


class MemoryStoreFactory:
    def __init__(self, resource_dir, *, embedding_loader=None):
        self.resource_dir = Path(resource_dir).resolve()
        self.embedding_loader = embedding_loader or create_embedder

    def configure(self, store, memory, *, embedding=None):
        cfg = memory.get('embedding') or {}
        if not isinstance(cfg, dict):
            raise ValueError('embedding configuration must be an object')
        threshold = cfg.get('semanticThreshold', .55)
        half_life = memory.get('halfLifeDays', 14)
        instruction = cfg.get('queryInstruction', '')
        if not isinstance(instruction, str) or len(instruction) > 160:
            raise ValueError('queryInstruction must be a bounded string')
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or
                not math.isfinite(threshold) or not 0 <= threshold <= 1):
            raise ValueError('invalid semantic threshold')
        if not isinstance(half_life, (int, float)) or isinstance(half_life, bool) or not math.isfinite(half_life) or half_life <= 0:
            raise ValueError('invalid half-life')
        embedder, status = embedding if embedding is not None else self.embedding_loader(self.resource_dir, memory)
        if store is not None:
            if store.embedder is not embedder:
                store._vector_cache.clear()
            store.embedder, store.semantic_threshold, store.half_life_days = embedder, float(threshold), float(half_life)
            store.query_instruction = instruction
        return embedder, status

    def create(self, path, memory, *, embedding=None, contract=None, scope_resolver=None, **authority):
        # Import at the one construction point, retaining existing patch seams.
        from core.memory.MemoryStore import MemoryStore
        embedder, status = self.configure(None, memory, embedding=embedding)
        options = {} if contract is not None else {name: memory.get(name) for name in ('inertia', 'gestalt', 'reflection')}
        store = MemoryStore(str(path), embedder=embedder,
            half_life_days=float(memory.get('halfLifeDays', 14)),
            semantic_threshold=float((memory.get('embedding') or {}).get('semanticThreshold', .55)),
            **options, **authority, **({'contract': contract, 'scope_resolver': scope_resolver} if contract is not None else {}))
        store.query_instruction = (memory.get('embedding') or {}).get('queryInstruction', '')
        return store, status
