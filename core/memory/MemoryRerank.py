"""Bounded CPU cross-encoder reranking for memory recall.

Model source and license are recorded beside the pinned ONNX weights.
"""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import queue
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


class OnnxReranker:
    """Score (query, passage) pairs with a local ONNX cross-encoder."""

    def __init__(self, model_dir: str | pathlib.Path, vendor_dir: str | pathlib.Path,
                 max_length: int = 128, threads: int = 2):
        import sys
        from core.assets import asset_path
        vendor = str(asset_path(vendor_dir))
        if vendor not in sys.path:
            sys.path.insert(0, vendor)
        # Embedded Windows Python does not search its runtime folder for dependent DLLs.
        runtime_dir = pathlib.Path(sys.executable).resolve().parent
        if hasattr(__import__('os'), 'add_dll_directory'):
            self._dll_cookie = __import__('os').add_dll_directory(str(runtime_dir))
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        root = asset_path(model_dir)
        for name in ('config.json', 'tokenizer.json', 'tokenizer_config.json',
                     'special_tokens_map.json', 'onnx/model_int8.onnx'):
            if not (root / name).is_file():
                raise RuntimeError(f'reranker model file missing: {name}')
        cfg = json.loads((root / 'config.json').read_text(encoding='utf-8'))
        if cfg.get('model_type') != 'xlm-roberta' or cfg.get('architectures') != ['XLMRobertaForSequenceClassification']:
            raise RuntimeError('unsupported reranker model architecture')
        self.np = np
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(str(root / 'onnx/model_int8.onnx'), sess_options=options,
                                            providers=['CPUExecutionProvider'])
        self.tokenizer = Tokenizer.from_file(str(root / 'tokenizer.json'))
        self.max_length = max(8, int(max_length))
        self.tokenizer.enable_truncation(max_length=self.max_length)
        self.tokenizer.enable_padding(pad_id=1, pad_token='<pad>')
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.name = 'BAAI/bge-reranker-base@onnx-community/f131ae72114cb18333648a2ee6b0942849e8ab95:INT8'
        self._lock = threading.Lock()

    def score_pairs(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        pairs = [(str(query), str(doc)) for doc in documents]
        enc = self.tokenizer.encode_batch(pairs)
        ids = self.np.asarray([e.ids for e in enc], dtype=self.np.int64)
        mask = self.np.asarray([e.attention_mask for e in enc], dtype=self.np.int64)
        feeds = {'input_ids': ids, 'attention_mask': mask}
        with self._lock:
            logits = self.session.run(None, feeds)[0].reshape(-1).astype(self.np.float64)
        if logits.size != len(documents) or not self.np.isfinite(logits).all():
            raise RuntimeError('reranker returned a non-finite score or wrong score count')
        # Numerically stable sigmoid; sigmoid preserves cross-encoder ordering.
        values = []
        for x in logits:
            z = float(x)
            values.append(1.0 / (1.0 + math.exp(-z)) if z >= 0 else math.exp(z) / (1.0 + math.exp(z)))
        return values


@dataclass
class _Job:
    key: str
    query: str
    items: list[Any]
    docs: list[str]
    deadline: float
    event: threading.Event
    scores: list[float] | None = None


class BudgetedReranker:
    """Single worker, bounded pending work, timeout fallback and bounded LRU cache."""

    def __init__(self, model: OnnxReranker, max_cache: int = 256):
        self.model = model
        self.max_cache = max(1, int(max_cache))
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._queue: queue.Queue[_Job | None] = queue.Queue(maxsize=1)
        self._closed = threading.Event()
        self._worker = threading.Thread(target=self._run, name='memory-reranker', daemon=True)
        self._worker.start()

    @property
    def name(self) -> str:
        return self.model.name

    @staticmethod
    def _identity(item: Any, index: int) -> tuple[str, str]:
        if isinstance(item, dict):
            ident = str(item.get('id', item.get('memoryId', item.get('memory_id', index))))
            text = item.get('text', item.get('content', item.get('fact', item.get('memory', ''))))
            return ident, str(text)
        return str(index), str(item)

    def _key(self, query: str, items: list[Any], docs: list[str]) -> str:
        identities = [self._identity(item, i)[0] for i, item in enumerate(items)]
        raw = json.dumps([self.name, str(query), identities, docs], ensure_ascii=False, separators=(',', ':'))
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def _cached(self, key: str) -> list[float] | None:
        with self._cache_lock:
            value = self._cache.get(key)
            if value is not None:
                self._cache.move_to_end(key)
                return list(value)
        return None

    def _remember(self, key: str, scores: list[float]) -> None:
        if not all(math.isfinite(float(score)) and 0.0 <= float(score) <= 1.0 for score in scores):
            return
        with self._cache_lock:
            self._cache[key] = list(scores)
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_cache:
                self._cache.popitem(last=False)

    def rank(self, query: str, items: list[Any], budget_ms: float = 80) -> dict[str, Any]:
        started = time.perf_counter()
        original = list(items)
        if self._closed.is_set():
            return {'items': original, 'status': 'disabled', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}
        if not original:
            return {'items': [], 'status': 'empty', 'elapsedMs': 0.0, 'model': self.name}
        docs = [self._identity(item, i)[1] for i, item in enumerate(original)]
        key = self._key(query, original, docs)
        scores = self._cached(key)
        if scores is not None and self._valid_scores(scores, len(original)):
            ranked = self._scored_items(scores, original)
            return {'items': ranked, 'status': 'cache', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}
        budget = max(0.0, float(budget_ms)) / 1000.0
        job = _Job(key, str(query), original, docs, started + budget,
                   threading.Event())
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            return {'items': original, 'status': 'busy_fallback', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}
        if not job.event.wait(budget):
            return {'items': original, 'status': 'timeout_fallback', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}
        scores = job.scores
        if scores is None or not self._valid_scores(scores, len(original)):
            return {'items': original, 'status': 'error_fallback', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}
        self._remember(key, scores)
        ranked = self._scored_items(scores, original)
        return {'items': ranked, 'status': 'reranked', 'elapsedMs': (time.perf_counter()-started)*1000, 'model': self.name}

    @staticmethod
    def _valid_scores(scores: list[float], expected: int) -> bool:
        return (len(scores) == expected and
                all(math.isfinite(float(score)) and 0.0 <= float(score) <= 1.0 for score in scores))

    @staticmethod
    def _scored_items(scores: list[float], items: list[Any]) -> list[Any]:
        ordered = sorted(zip(scores, items), key=lambda pair: pair[0], reverse=True)
        result = []
        for score, item in ordered:
            if isinstance(item, dict):
                copy = dict(item)
                copy['rerankScore'] = float(score)
            else:
                copy = {'item': item, 'rerankScore': float(score)}
            result.append(copy)
        return result

    def _run(self) -> None:
        while not self._closed.is_set():
            try:
                job = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if job is None:
                self._queue.task_done()
                return
            try:
                if not self._closed.is_set() and time.perf_counter() <= job.deadline:
                    job.scores = self.model.score_pairs(job.query, job.docs)
            except Exception:
                job.scores = None
            finally:
                job.event.set()
                self._queue.task_done()

    def dispose(self, join_timeout: float = 0.25) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        # At most one queued item exists; drain it so no stale request executes.
        try:
            queued = self._queue.get_nowait()
            if queued is not None:
                queued.event.set()
            self._queue.task_done()
        except queue.Empty:
            pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=max(0.0, float(join_timeout)))
        with self._cache_lock:
            self._cache.clear()
