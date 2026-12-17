"""Optional local CPU ONNX sentence embedder for BGE-small-zh-v1.5.

Dependencies are isolated in runtime/vendor. Missing/incomplete model support
raises a clear error; the API then advertises lexical retrieval explicitly.
"""
from __future__ import annotations

import json
import pathlib
import threading
from core.memory.RecallDiagnostics import record


def rank_scoped_vectors(db, cache, embedder, qvec, vec_info, account, chat,
                        inactive_clause, subjects, rows, candidate_only, limit,
                        semantic_threshold, *, perspective="self", where=None, where_args=()):
    """Use scoped persisted vectors/cache to rank only already-authorized rows."""
    cache_key=(account,chat,perspective,tuple(sorted(s.lower() for s in subjects)) if subjects is not None else None,inactive_clause,vec_info,where,tuple(where_args))
    np=getattr(embedder,"np",None)
    data_version=db.execute("PRAGMA data_version").fetchone()[0]
    cached=cache.get(cache_key)
    if not cached or cached[0] != data_version:
        vclauses="account=? AND chat=? AND " + inactive_clause + " AND (vector_blob IS NOT NULL OR vector IS NOT NULL)"
        vclauses += " AND model=? AND dimension=?"
        vargs=[account,chat,vec_info[0],vec_info[1]]
        if "perspective" in {r[1] for r in db.execute("PRAGMA table_info(memories)")}:
            vclauses += " AND perspective=?"
            vargs.append(perspective)
        elif perspective != "self":
            return [], {}
        if subjects is not None:
            vclauses += " AND subject_id IN (" + ",".join("?" for _ in subjects) + ")"
            vargs.extend([s.lower() for s in subjects])
        if where is not None:
            vclauses += ' AND (' + where + ')'
            vargs.extend(where_args)
        vr=db.execute("SELECT id,subject_id,model,dimension,vector,vector_blob FROM memories WHERE " + vclauses,vargs).fetchall()
        from core.memory.VectorIndex import decode_vector
        import math
        valid = []
        for row in vr:
            vector = decode_vector(row['vector_blob'], row['dimension'], row['vector'])
            if vector is not None and len(vector) == vec_info[1] and all(math.isfinite(x) for x in vector):
                valid.append((row, vector))
        ids=[x['id'] for x, _ in valid]; names=[x['model'] for x, _ in valid]; dims=[x['dimension'] for x, _ in valid]
        raw=[vector for _, vector in valid]
        matrix=np.asarray(raw,dtype=np.float32) if np is not None and raw else None
        cached=(data_version,ids,names,dims,raw,matrix)
        cache[cache_key]=cached
    row_by_id={r["id"]:r for r in rows} if rows is not None else {mid:{'id':mid} for mid in cached[1]}
    if cached[5] is not None:
        q=np.asarray(qvec,dtype=np.float32)
        similarities=cached[5] @ q
        vector_iter=((mid,name,dim,float(similarities[i])) for i,(mid,name,dim) in enumerate(zip(cached[1],cached[2],cached[3])))
    else:
        from core.memory.VectorIndex import cosine_normalized
        vector_iter=((mid,name,dim,cosine_normalized(qvec,vector)) for mid,name,dim,vector in zip(cached[1],cached[2],cached[3],cached[4]))
    cosines={}; order=[]
    for mid,model_name,dim,score in vector_iter:
        if mid in row_by_id and model_name == vec_info[0] and dim == vec_info[1]:
            cosines[mid]=score
            if candidate_only or score >= semantic_threshold: order.append(row_by_id[mid])
    order.sort(key=lambda row:cosines[row["id"]],reverse=True)
    before_limit=len(order)
    if candidate_only or rows is None: order=order[:limit]
    record('dense','completed',inputCount=len(row_by_id),outputCount=len(order),degraded=False,
           budgetExhausted=candidate_only and before_limit>limit)
    return order, cosines


class OnnxEmbedder:
    def __init__(self, model_dir: str | pathlib.Path, vendor_dir: str | pathlib.Path, *, pooling='cls'):
        import sys
        from core.assets import asset_path
        vendor = str(asset_path(vendor_dir))
        if vendor not in sys.path:
            sys.path.insert(0, vendor)
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        root = asset_path(model_dir)
        cfg = json.loads((root / 'config.json').read_text(encoding='utf-8'))
        pooling_file = root / 'provenance' / 'BAAI' / '1_Pooling' / 'config.json'
        if not pooling_file.is_file():
            pooling_file = root / '1_Pooling' / 'config.json'
        if not pooling_file.is_file():
            raise RuntimeError('official BGE pooling configuration is missing')
        pool_config = json.loads(pooling_file.read_text(encoding='utf-8'))
        if pool_config.get('pooling_mode_cls_token') is not True or pool_config.get('pooling_mode_mean_tokens') is not False:
            raise RuntimeError('unsupported BGE pooling configuration')
        if pooling not in ('cls', 'mean'):
            raise ValueError('pooling must be cls or explicit experimental mean')
        self.pooling = pooling
        tok_path = root / 'tokenizer.json'
        candidates = [root / 'onnx' / 'model_quantized.onnx', root / 'onnx' / 'model.onnx',
                      root / 'onnx' / 'model_q4.onnx', root / 'onnx' / 'model.onnx']
        onnx_path = next((p for p in candidates if p.is_file()), None)
        if not tok_path.is_file() or onnx_path is None:
            raise RuntimeError('ONNX model directory is incomplete')
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(str(onnx_path), sess_options=options,
                                            providers=['CPUExecutionProvider'])
        self.tokenizer = Tokenizer.from_file(str(tok_path))
        self.max_length = 128
        self.tokenizer.enable_padding(pad_id=0, pad_token='[PAD]', length=self.max_length)
        self.tokenizer.enable_truncation(max_length=self.max_length)
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.dimension = int(cfg.get('hidden_size') or 512)
        self.name = 'BAAI/bge-small-zh-v1.5@onnx-community:9507db33464b5da99a532ac26b2a251767cbc62b'
        if pooling != 'cls':
            self.name += ':experimental-pool=' + pooling
        self._lock = threading.Lock()
        # Warm CPU runtime at service startup.
        self.encode(['记忆检索预热'])

    def encode(self, texts):
        if not texts:
            return []
        enc = self.tokenizer.encode_batch([str(t) for t in texts])
        ids = self.np.asarray([e.ids for e in enc], dtype=self.np.int64)
        mask = self.np.asarray([e.attention_mask for e in enc], dtype=self.np.int64)
        feeds = {}
        for key in self.inputs:
            if key == 'input_ids': feeds[key] = ids
            elif key == 'attention_mask': feeds[key] = mask
            elif key == 'token_type_ids': feeds[key] = self.np.zeros_like(ids)
        with self._lock:
            out = self.session.run(None, feeds)[0]
        if out.ndim == 3:
            # Official BAAI sentence-transformers 1_Pooling/config.json specifies CLS pooling.
            if self.pooling == 'mean':
                weights = mask[:, :, None].astype(self.np.float32)
                vecs = (out * weights).sum(axis=1) / self.np.maximum(weights.sum(axis=1), 1)
            else:
                vecs = out[:, 0, :]
        else:
            vecs = out
        vecs = vecs.astype(self.np.float32)
        norms = self.np.linalg.norm(vecs, axis=1, keepdims=True)
        vecs = vecs / self.np.maximum(norms, 1e-12)
        self.dimension = int(vecs.shape[1])
        return vecs.tolist()

    def encode_queries(self, texts, *, instruction='为这个句子生成表示以用于检索相关文章：'):
        return self.encode([instruction + str(text) for text in texts])

