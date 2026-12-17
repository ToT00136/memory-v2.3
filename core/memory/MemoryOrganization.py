"""Conservative, reversible maintenance for scoped fact memories.

This module is deliberately separate from the chat path. It only operates when
explicitly called, never edits role cards, and stores derived data without
copying full source text into review records.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
import time
import unicodedata
import uuid
from core.memory.VectorIndex import decode_vector, cosine_normalized
from core.memory.MemoryClustering import threshold_components

SCOPE_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def initialize_schema(db):
    """Create maintenance tables; caller owns connection transaction/locking."""
    db.executescript("""
    CREATE TABLE IF NOT EXISTS memory_archives(
      memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
      account TEXT NOT NULL, chat TEXT NOT NULL, subject_id TEXT NOT NULL,
      archived_at INTEGER NOT NULL, reason TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS memory_archives_scope ON memory_archives(account,chat,subject_id);
    CREATE TABLE IF NOT EXISTS memory_clusters(
      id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL, subject_id TEXT NOT NULL,
      created_at INTEGER NOT NULL, generation INTEGER NOT NULL,
      model TEXT, dimension INTEGER, synopsis TEXT NOT NULL, representative_ids TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS memory_clusters_scope ON memory_clusters(account,chat,subject_id);
    CREATE TABLE IF NOT EXISTS memory_cluster_members(
      cluster_id TEXT NOT NULL REFERENCES memory_clusters(id) ON DELETE CASCADE,
      memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, score REAL NOT NULL,
      PRIMARY KEY(cluster_id,memory_id));
    CREATE INDEX IF NOT EXISTS memory_cluster_members_memory ON memory_cluster_members(memory_id);
    CREATE TABLE IF NOT EXISTS memory_reviews(
      id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL, subject_id TEXT NOT NULL,
      memory_ids TEXT NOT NULL, proposal TEXT NOT NULL, created_at INTEGER NOT NULL,
      generation INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
    CREATE INDEX IF NOT EXISTS memory_reviews_scope ON memory_reviews(account,chat,subject_id,status);
    """)


def invalidate_derived(db, account, chat, memory_ids):
    """Erase derived records containing facts, inside the caller's transaction."""
    mids = sorted({str(x) for x in (memory_ids or []) if x})
    if not mids:
        return {"clusters": 0, "reviews": 0}
    # Do not run DDL/executescript here: sqlite3.executescript implicitly commits.
    # Store/maintenance initialization owns schema creation; this hook must be composable
    # inside forget/correction transactions and must never commit them.
    from core.memory.CognitiveSupport import invalidate as invalidate_cognitive
    db.execute('SAVEPOINT cognitive_invalidate')
    cognitive_degraded=False
    try:
        cognitive_degraded=invalidate_cognitive(db,account,chat,mids)
        db.execute('RELEASE cognitive_invalidate')
    except sqlite3.DatabaseError:
        db.execute('ROLLBACK TO cognitive_invalidate');db.execute('RELEASE cognitive_invalidate')
        # A family that cannot erase even its scoped fallback must veto the
        # outer transaction, rather than leave source-derived text behind.
        raise
    marks = ",".join("?" for _ in mids)
    clusters = db.execute(
        f"SELECT DISTINCT cm.cluster_id FROM memory_cluster_members cm JOIN memory_clusters c ON c.id=cm.cluster_id "
        f"WHERE c.account=? AND c.chat=? AND cm.memory_id IN ({marks})", (account, chat, *mids)).fetchall()
    cids = [r[0] for r in clusters]
    if cids:
        cm = ",".join("?" for _ in cids)
        db.execute(f"DELETE FROM memory_clusters WHERE id IN ({cm})", cids)
    # Reviews store IDs only; invalidate any proposal that referenced a target ID.
    reviews = db.execute("SELECT id,memory_ids FROM memory_reviews WHERE account=? AND chat=?", (account, chat)).fetchall()
    rids = [r[0] for r in reviews if set(json.loads(r[1])).intersection(mids)]
    if rids:
        db.execute("DELETE FROM memory_reviews WHERE id IN (" + ",".join("?" for _ in rids) + ")", rids)
    return {"clusters": len(cids), "reviews": len(rids), "degraded": cognitive_degraded}


def _norm(s):
    return " ".join(unicodedata.normalize("NFKC", str(s)).casefold().split())


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _vector(row):
    return decode_vector(row["vector_blob"], row["dimension"], row["vector"])


def _cos(a, b):
    return cosine_normalized(a, b)


class MemoryMaintenance:
    def __init__(self, store, settings=None):
        self.store = store
        self.settings = settings or {}
        with store._lock:
            initialize_schema(store._db)
            store._db.commit()

    def _organization(self):
        org = self.settings.get("organization", self.settings) if isinstance(self.settings, dict) else {}
        return org if isinstance(org, dict) else {}

    def _max_items(self, body):
        org = self._organization()
        configured = int(org.get("maxItems", 300))
        configured = max(1, min(configured, 500))
        requested = body.get("maxItems", configured)
        if type(requested) is not int or requested < 1:
            raise ValueError("maxItems must be a positive integer")
        return min(requested, configured, 500)

    def _interrupted(self):
        """Internal cooperative cancellation hook, supplied only by the local pipeline."""
        hook = self.settings.get("_interrupt") if isinstance(self.settings, dict) else None
        if not callable(hook):
            return False
        try:
            return bool(hook())
        except Exception:
            # A broken priority callback should defer derived maintenance, not risk a long
            # maintenance pass or cause a partial write.
            return True

    @staticmethod
    def _deferred(generation, phase, processed_count=0):
        return {"ok": False, "deferred": True, "generation": generation,
                "phase": phase, "processedCount": processed_count}

    def _scope_generation(self, body):
        if self.store._perspective(body)!="self":raise ValueError("maintenance supports only self perspective")
        account, chat = self.store._scope(body)
        expected = body.get("expectedGeneration")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration must be a non-negative integer")
        return account, chat, expected

    def _subjects(self, body):
        subjects = body.get("subjectIds")
        if subjects is not None and (not isinstance(subjects, list) or any(not isinstance(x, str) or not SCOPE_RE.fullmatch(x) for x in subjects)):
            raise ValueError("subjectIds must be a list of 64-hex strings")
        return None if subjects is None else sorted({x.lower() for x in subjects})

    def _gate(self, account, chat, expected):
        row = self.store._db.execute("SELECT generation FROM scopes WHERE account=? AND chat=?", (account, chat)).fetchone()
        if row is None:
            owns_tx = not self.store._db.in_transaction
            self.store._db.execute("INSERT OR IGNORE INTO scopes(account,chat) VALUES(?,?)", (account, chat))
            row = self.store._db.execute("SELECT generation FROM scopes WHERE account=? AND chat=?", (account, chat)).fetchone()
            if owns_tx:
                self.store._db.commit()
        generation = int(row[0])
        if generation != expected:
            return generation
        return None

    def _rows(self, account, chat, subjects=None, active_only=True, cap=500):
        sql = "SELECT * FROM memories WHERE account=? AND chat=? AND perspective='self'"
        args = [account, chat]
        if active_only:
            sql += " AND active=1 AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id)"
        if subjects is not None:
            if not subjects:
                return []
            sql += " AND subject_id IN (" + ",".join("?" for _ in subjects) + ")"
            args += subjects
        sql += " ORDER BY subject_id,observed_at DESC LIMIT ?"
        args.append(int(cap))
        return self.store._db.execute(sql, args).fetchall()

    def review(self, body):
        account, chat, expected = self._scope_generation(body)
        subjects = self._subjects(body)
        if subjects == []:
            return {"ok":True,"generation":expected,"count":0,"processedCount":0,"truncated":False,"proposals":[]}
        cap = self._max_items(body)
        if self._interrupted(): return self._deferred(expected, "review", 0)
        with self.store._lock:
            stale = self._gate(account, chat, expected)
            if stale is not None:
                return {"ok": False, "stale": True, "generation": stale, "proposals": []}
            rows = self._rows(account, chat, subjects, True, cap + 1)
            truncated = len(rows) > cap
            rows = rows[:cap]
            snapshot = [(dict(r), r["updated_at"]) for r in rows]
            source_map = {}
            if rows:
                mids=[r["id"] for r in rows]
                source_map={mid:[] for mid in mids}
                for x in self.store._db.execute("SELECT memory_id,source_id FROM sources WHERE account=? AND chat=? AND memory_id IN ("+",".join("?" for _ in mids)+") ORDER BY source_id",(account,chat,*mids)).fetchall():
                    if len(source_map[x["memory_id"]])<8: source_map[x["memory_id"]].append(x["source_id"])
        if self._interrupted(): return self._deferred(expected, "review", 0)
        # All analysis happens outside the DB lock. Similarity suggests review only;
        # never merges facts automatically and is constrained to the same subject.
        proposals = []
        by_subject = {}
        for row, updated in snapshot:
            by_subject.setdefault(row["subject_id"], []).append((row, updated))
        now = self.store.now()
        day90 = 90 * 86400000
        # Decode each persisted vector once. Optional numpy accelerates pairwise dot products.
        raw_vecs={row["id"]:_vector(row) for row,_ in snapshot}
        np=getattr(self.store.embedder,"np",None) if self.store.embedder else None
        if np is None and any(v is not None for v in raw_vecs.values()):
            try:
                import numpy as np
            except ImportError:
                np=None
        vecs={}
        pairs_seen=0
        for row, _ in snapshot:
            v=raw_vecs[row["id"]]
            if v is not None and row["model"]==getattr(self.store.embedder,"name",None) and row["dimension"]==getattr(self.store.embedder,"dimension",None):
                vecs[row["id"]]=np.asarray(v,dtype=np.float32) if np is not None else v
        for sid, group in by_subject.items():
            if self._interrupted(): return self._deferred(expected, "review", len(proposals))
            for i, (a, _) in enumerate(group):
                if self._interrupted(): return self._deferred(expected, "review", len(proposals))
                if (a["kind"] != "commitment" and float(a["importance"]) < .7 and
                        now - int(a["observed_at"]) >= day90):
                    proposals.append({"subjectId": sid, "memoryIds": [a["id"]], "reason": "possibly_outdated",
                                      "evidence": [{"id": a["id"], "kind": a["kind"], "content": a["content"],
                                                    "sourceIds": source_map.get(a["id"],[]), "updatedAt": a["updated_at"]}],
                                      "similarity": None, "negationDiffers": False,
                                      "numericOrEntityDiffers": False})
                for b, _ in group[i+1:]:
                    pairs_seen += 1
                    if a["kind"] != b["kind"]:
                        continue
                    same_slot = bool(a["slot"] and a["slot"] == b["slot"])
                    same_surface = _norm(a["content"]) == _norm(b["content"])
                    va, vb = vecs.get(a["id"]), vecs.get(b["id"])
                    sim = (float(va @ vb) if np is not None else _cos(va, vb)) if va is not None and vb is not None and a["model"] == b["model"] and a["dimension"] == b["dimension"] else None
                    # Flag conflict only where same slot has distinct values; negation,
                    # numeric/entity differences are evidence for human review, not merge.
                    different_value = a["value_norm"] != b["value_norm"]
                    neg_a = bool(re.search(r"(?:不|没|無|无|不是|从不|不再)", a["content"]))
                    neg_b = bool(re.search(r"(?:不|没|無|无|不是|从不|不再)", b["content"]))
                    reason = None
                    if same_slot and different_value:
                        reason = "same_slot_different_value"
                    elif same_surface:
                        reason = "possible_duplicate"
                    elif sim is not None and sim >= float(self.settings.get("reviewSimilarity", .90)):
                        reason = "high_similarity_review_only"
                    elif now - int(a["observed_at"]) >= day90 and float(a["importance"]) < .7 and a["kind"] != "commitment":
                        reason = "possibly_outdated"
                    elif now - int(b["observed_at"]) >= day90 and float(b["importance"]) < .7 and b["kind"] != "commitment":
                        reason = "possibly_outdated"
                    if reason:
                        proposals.append({"subjectId": sid, "memoryIds": [a["id"], b["id"]], "reason": reason,
                                          "evidence": [{"id": a["id"], "kind": a["kind"], "content": a["content"], "sourceIds": source_map.get(a["id"],[]), "updatedAt": a["updated_at"]},
                                                       {"id": b["id"], "kind": b["kind"], "content": b["content"], "sourceIds": source_map.get(b["id"],[]), "updatedAt": b["updated_at"]}],
                                          "similarity": sim, "negationDiffers": neg_a != neg_b,
                                          "numericOrEntityDiffers": bool(re.findall(r"\d+|[A-Z][\w-]*", a["content"], re.I) != re.findall(r"\d+|[A-Z][\w-]*", b["content"], re.I))})
                    # Bound cancellation latency when a single subject has a dense set of facts.
                    if (pairs_seen & 31) == 0 and self._interrupted():
                        return self._deferred(expected, "review", len(proposals))
                    if len(proposals) >= 100:
                        break
                if len(proposals) >= 100: break
        if self._interrupted(): return self._deferred(expected, "review", len(proposals))
        with self.store._lock:
            try:
                self.store._db.execute("BEGIN IMMEDIATE")
                from core.memory.IdentityConstitution import guard
                guard(self.store,account,chat,"maintenance",body)
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "review", len(proposals))
                stale = self._gate(account, chat, expected)
                if stale is not None:
                    self.store._db.rollback()
                    return {"ok": False, "stale": True, "generation": stale, "proposals": []}
                for row, updated in snapshot:
                    current = self.store._db.execute("SELECT updated_at FROM memories WHERE id=? AND account=? AND chat=?", (row["id"],account,chat)).fetchone()
                    if current is None or current[0] != updated:
                        self.store._db.rollback()
                        return {"ok": False, "stale": True, "generation": self.store._generation(account,chat), "proposals": []}
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "review", len(proposals))
                if subjects is None:
                    self.store._db.execute("DELETE FROM memory_reviews WHERE account=? AND chat=? AND status='pending'",(account,chat))
                elif subjects:
                    self.store._db.execute("DELETE FROM memory_reviews WHERE account=? AND chat=? AND status='pending' AND subject_id IN ("+",".join("?" for _ in subjects)+")",(account,chat,*subjects))
                ids=[]
                for p in proposals:
                    rid=uuid.uuid4().hex; ids.append(rid)
                    rowversions={e["id"]:e["updatedAt"] for e in p["evidence"]}
                    self.store._db.execute("INSERT INTO memory_reviews(id,account,chat,subject_id,memory_ids,proposal,created_at,generation,status) VALUES(?,?,?,?,?,?,?,?,?)",
                        (rid,account,chat,p["subjectId"],_json(p["memoryIds"]),_json(dict({k:v for k,v in p.items() if k not in ("evidence",)},rowVersions=rowversions)),now,expected,"pending"))
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "review", len(proposals))
                self.store._db.commit()
                return {"ok":True,"generation":expected,"count":len(proposals),"processedCount":len(snapshot),"truncated":truncated,"proposals":[dict(p,reviewId=rid) for p,rid in zip(proposals,ids)]}
            except Exception:
                self.store._db.rollback(); raise

    def _source_ids(self, account, chat, mid):
        with self.store._lock:
            return [r[0] for r in self.store._db.execute("SELECT source_id FROM sources WHERE account=? AND chat=? AND memory_id=? ORDER BY source_id LIMIT 8",(account,chat,mid)).fetchall()]

    def cluster(self, body):
        account, chat, expected = self._scope_generation(body)
        subjects=self._subjects(body)
        if subjects == []:
            return {"ok":True,"generation":expected,"degraded":False,"processedCount":0,"truncated":False,"clusters":[]}
        org=self._organization()
        threshold=float(body.get("threshold",org.get("clusterThreshold",.8)))
        if not 0 <= threshold <= 1: raise ValueError("threshold must be in [0,1]")
        cap=self._max_items(body)
        if self._interrupted(): return self._deferred(expected, "cluster", 0)
        with self.store._lock:
            stale=self._gate(account,chat,expected)
            if stale is not None: return {"ok":False,"stale":True,"generation":stale,"clusters":[]}
            rows=self._rows(account,chat,subjects,True,cap+1)
            truncated=len(rows)>cap
            rows=rows[:cap]
            snapshot=[dict(r) for r in rows]
        if self._interrupted(): return self._deferred(expected, "cluster", 0)
        # Reuse persisted vectors, batch-encode only absent vectors outside lock.
        vectors={}; vector_models={}; vector_dims={}; missing=[]
        for row in snapshot:
            v=_vector(row)
            if v is not None and (self.store.embedder is None or
                    (row["model"]==getattr(self.store.embedder,"name",None) and row["dimension"]==getattr(self.store.embedder,"dimension",None))):
                vectors[row["id"]]=v; vector_models[row["id"]]=row["model"]; vector_dims[row["id"]]=row["dimension"]
            else: missing.append(row)
        try:
            if missing and self.store.embedder:
                if self._interrupted(): return self._deferred(expected, "cluster", 0)
                model,dimension,encoded=self.store._encode([r["content"] for r in missing])
                for row,v in zip(missing,encoded):
                    vectors[row["id"]]=v; vector_models[row["id"]]=model; vector_dims[row["id"]]=dimension
        except Exception:
            return {"ok":True,"generation":expected,"degraded":True,"reason":"embedding_failed","processedCount":len(snapshot),"truncated":truncated,"clusters":[]}
        if not vectors:
            return {"ok":True,"generation":expected,"degraded":True,"reason":"embedding_unavailable","processedCount":len(snapshot),"truncated":truncated,"clusters":[]}
        degraded = not bool(self.store.embedder) or len(vectors) < len(snapshot)
        if self._interrupted(): return self._deferred(expected, "cluster", len(vectors))
        groups={}
        for r in snapshot: groups.setdefault(r["subject_id"],[]).append(r)
        built=[]; maxclusters=int(self.settings.get("maxClusters",80)); maxmembers=int(self.settings.get("maxClusterMembers",30))
        for sid, group in groups.items():
            if self._interrupted(): return self._deferred(expected, "cluster", len(built))
            # Deterministic connected components on semantic edges, with strict subject boundary.
            compatible=getattr(self.store.embedder,"np",None) if self.store.embedder else None
            if compatible is None and vectors:
                try:
                    import numpy as compatible
                except ImportError:
                    compatible=None
            np=compatible
            sim_matrix=None
            if compatible is not None and group:
                if self._interrupted(): return self._deferred(expected, "cluster", len(built))
                keys=[r["id"] for r in group]
                if all(k in vectors for k in keys) and len({(vector_models.get(k),vector_dims.get(k)) for k in keys})==1:
                    mat=np.asarray([vectors[k] for k in keys],dtype=np.float32)
                    norms=np.linalg.norm(mat,axis=1,keepdims=True)
                    mat=mat/np.maximum(norms,1e-12)
                    sim_matrix=mat @ mat.T
                if self._interrupted(): return self._deferred(expected, "cluster", len(built))
            def pair_similarity(i,j):
                vi=vectors.get(group[i]["id"]); vj=vectors.get(group[j]["id"])
                if vi is None or vj is None or vector_models.get(group[i]["id"])!=vector_models.get(group[j]["id"]) or vector_dims.get(group[i]["id"])!=vector_dims.get(group[j]["id"]): return None
                return float(sim_matrix[i,j]) if sim_matrix is not None else _cos(vi,vj)
            components=threshold_components(group,pair_similarity,threshold,self._interrupted)
            if components is None: return self._deferred(expected, "cluster", len(built))
            for component in components:
                if self._interrupted(): return self._deferred(expected, "cluster", len(built))
                component=[r for r in component if r["id"] in vectors]
                if len(component)<2: continue
                # Keep every qualifying member by partitioning large components; never silently
                # drop facts just because one theme grew beyond the per-cluster cap.
                component.sort(key=lambda r:(-float(r["importance"]),-int(r["observed_at"]),r["id"]))
                chunks=[component[i:i+maxmembers] for i in range(0,len(component),maxmembers)]
                for members in chunks:
                # Choose medoid-like representative by mean similarity; synopsis is the verbatim
                # representative fact, not an LLM-generated paraphrase.
                    ranked=[]
                    for r in members:
                        if self._interrupted(): return self._deferred(expected, "cluster", len(built))
                        sims=[_cos(vectors.get(r["id"]),vectors.get(o["id"])) for o in members if o["id"]!=r["id"]]
                        ranked.append((sum(sims)/max(1,len(sims)),r))
                    ranked.sort(key=lambda x:(x[0],float(x[1]["importance"]),int(x[1]["observed_at"])),reverse=True)
                    rep=ranked[0][1]
                    built.append({"id":uuid.uuid4().hex,"subject_id":sid,"members":members,"synopsis":rep["content"],"representative_ids":[rep["id"]],"model":vector_models.get(rep["id"]),"dimension":vector_dims.get(rep["id"])})
                    if len(built)>=maxclusters: break
                if len(built)>=maxclusters: break
            if len(built)>=maxclusters: break
        with self.store._lock:
            try:
                self.store._db.execute("BEGIN IMMEDIATE")
                from core.memory.IdentityConstitution import guard
                guard(self.store,account,chat,"maintenance",body)
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "cluster", len(built))
                stale=self._gate(account,chat,expected)
                if stale is not None:
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":stale,"clusters":[]}
                for r in snapshot:
                    cur=self.store._db.execute("SELECT updated_at FROM memories WHERE id=? AND account=? AND chat=?",(r["id"],account,chat)).fetchone()
                    if cur is None or cur[0]!=r["updated_at"]:
                        self.store._db.rollback(); return {"ok":False,"stale":True,"generation":self.store._generation(account,chat),"clusters":[]}
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "cluster", len(built))
                # Replace only the processed subjects. An empty subjectIds list is a no-op above.
                if subjects is None:
                    self.store._db.execute("DELETE FROM memory_clusters WHERE account=? AND chat=?",(account,chat))
                elif subjects:
                    self.store._db.execute("DELETE FROM memory_clusters WHERE account=? AND chat=? AND subject_id IN ("+",".join("?" for _ in subjects)+")",(account,chat,*subjects))
                created=[]
                for c in built:
                    if self._interrupted():
                        self.store._db.rollback()
                        return self._deferred(expected, "cluster", len(created))
                    self.store._db.execute("INSERT INTO memory_clusters VALUES(?,?,?,?,?,?,?,?,?,?)",(c["id"],account,chat,c["subject_id"],self.store.now(),expected,c["model"],c["dimension"],c["synopsis"],_json(c["representative_ids"])))
                    for ordinal,r in enumerate(c["members"]):
                        rep_id=c["representative_ids"][0]
                        score=_cos(vectors.get(r["id"]),vectors.get(rep_id)) if vectors.get(r["id"]) is not None and vectors.get(rep_id) is not None else 0.0
                        self.store._db.execute("INSERT INTO memory_cluster_members VALUES(?,?,?,?)",(c["id"],r["id"],ordinal,float(score)))
                    created.append({"id":c["id"],"subjectId":c["subject_id"],"memberIds":[r["id"] for r in c["members"]],"representativeIds":c["representative_ids"],"synopsis":c["synopsis"]})
                if self._interrupted():
                    self.store._db.rollback()
                    return self._deferred(expected, "cluster", len(created))
                self.store._db.commit()
                return {"ok":True,"generation":expected,"degraded":degraded,"reason":"stored_vectors_only" if degraded and not self.store.embedder else ("some_vectors_unavailable" if degraded else None),"processedCount":len(snapshot),"truncated":truncated,"clusters":created}
            except Exception:
                self.store._db.rollback(); raise

    def archive(self, body):
        return self._archive_restore(body, restore=False)

    def restore(self, body):
        return self._archive_restore(body, restore=True)

    def _archive_restore(self, body, restore):
        account,chat,expected=self._scope_generation(body)
        subjects=self._subjects(body); mids=body.get("memoryIds")
        if mids is not None and (not isinstance(mids,list) or any(not isinstance(x,str) for x in mids)):
            raise ValueError("memoryIds must be a list of strings")
        org=self._organization()
        now=self.store.now(); cutoff=int(body.get("olderThanMs",int(org.get("archiveAfterDays",90))*86400000))
        with self.store._lock:
            try:
                self.store._db.execute("BEGIN IMMEDIATE")
                from core.memory.IdentityConstitution import guard
                guard(self.store,account,chat,"maintenance",body)
                generation=self.store._generation(account,chat)
                if generation!=expected:
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":generation,"memoryIds":[]}
                if restore:
                    sql="SELECT a.memory_id,m.subject_id FROM memory_archives a JOIN memories m ON m.id=a.memory_id WHERE a.account=? AND a.chat=? AND m.perspective='self'"
                    args=[account,chat]
                    if mids is not None:
                        if not mids: self.store._db.rollback(); return {"ok":True,"generation":generation,"restored":0,"memoryIds":[]}
                        sql += " AND a.memory_id IN ("+",".join("?" for _ in mids)+")"; args+=mids
                    if subjects is not None:
                        if not subjects: self.store._db.rollback(); return {"ok":True,"generation":generation,"restored":0,"memoryIds":[]}
                        sql += " AND m.subject_id IN ("+",".join("?" for _ in subjects)+")"; args+=subjects
                    rows=self.store._db.execute(sql,args).fetchall(); out=[r[0] for r in rows]
                    for mid in out: self.store._db.execute("DELETE FROM memory_archives WHERE memory_id=?",(mid,))
                    invalidate_derived(self.store._db,account,chat,out)
                    action="restored"
                else:
                    # Default rule: old, low importance, non-commitment active facts only.
                    sql="SELECT m.id,m.subject_id,m.kind,m.importance,m.observed_at FROM memories m LEFT JOIN memory_archives a ON a.memory_id=m.id WHERE m.account=? AND m.chat=? AND m.perspective='self' AND m.active=1 AND a.memory_id IS NULL"
                    args=[account,chat]
                    if mids is not None:
                        if not mids: self.store._db.rollback(); return {"ok":True,"generation":generation,"archived":0,"memoryIds":[]}
                        sql += " AND m.id IN ("+",".join("?" for _ in mids)+")"; args+=mids
                    if subjects is not None:
                        if not subjects: self.store._db.rollback(); return {"ok":True,"generation":generation,"archived":0,"memoryIds":[]}
                        sql += " AND m.subject_id IN ("+",".join("?" for _ in subjects)+")"; args+=subjects
                    rows=self.store._db.execute(sql,args).fetchall(); out=[]
                    for r in rows:
                        if r["kind"]=="commitment" or float(r["importance"])>=float(org.get("archiveMaxImportance",.65)) or now-int(r["observed_at"])<cutoff: continue
                        mid=r["id"]; out.append(mid)
                        self.store._db.execute("INSERT INTO memory_archives VALUES(?,?,?,?,?,?)",(mid,account,chat,r["subject_id"],now,str(body.get("reason","aged_low_importance"))))
                    invalidate_derived(self.store._db,account,chat,out)
                    action="archived"
                if out:
                    generation+=1
                    self.store._db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?",(generation,account,chat))
                from core.memory.GrowthMemory import sync_in_transaction
                sync_in_transaction(self.store,account,chat,list({r['subject_id'] for r in rows}))
                self.store._db.commit()
                self.store._vector_cache.clear()
                return {"ok":True,"generation":generation,action:len(out),"memoryIds":out}
            except Exception:
                self.store._db.rollback(); raise

    def maintain(self, body):
        # Explicit orchestration: archive first so stale derived clusters are invalidated
        # before review/reclustering, without background work or service activation.
        current=dict(body)
        archived=None
        if body.get("archive",False):
            archived=self.archive(current)
            if not archived.get("ok") or archived.get("stale"):
                return {"ok":False,"stale":bool(archived.get("stale")),"generation":archived.get("generation"),"review":None,"clusters":[],"archive":archived}
            current["expectedGeneration"]=archived["generation"]
        reviewed=self.review(current)
        if not reviewed.get("ok") or reviewed.get("stale"):
            return {"ok":False,"stale":bool(reviewed.get("stale")),"deferred":bool(reviewed.get("deferred")),"generation":reviewed.get("generation"),"review":reviewed,"clusters":[],"archive":archived}
        clustered=self.cluster(dict(current, expectedGeneration=reviewed["generation"]))
        if not clustered.get("ok") or clustered.get("stale"):
            return {"ok":False,"stale":bool(clustered.get("stale")),"deferred":bool(clustered.get("deferred")),"generation":clustered.get("generation"),"review":reviewed,"clusters":clustered,"archive":archived}
        return {"ok":True,"generation":clustered["generation"],"review":reviewed,"clusters":clustered,"archive":archived}

    def apply_review(self, body):
        account,chat,expected=self._scope_generation(body)
        rid=body.get("reviewId"); action=body.get("action")
        if not isinstance(rid,str) or action not in {"keep_both","supersede","archive"}: raise ValueError("reviewId and action keep_both|supersede|archive are required")
        if body.get("confirmed") is not True: raise ValueError("confirmed=true is required for review application")
        target=body.get("targetMemoryId"); successor=body.get("successorMemoryId")
        now=self.store.now()
        with self.store._lock:
            try:
                self.store._db.execute("BEGIN IMMEDIATE")
                from core.memory.IdentityConstitution import guard
                guard(self.store,account,chat,"maintenance",body)
                generation=self.store._generation(account,chat)
                if generation!=expected:
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":generation}
                review=self.store._db.execute("SELECT * FROM memory_reviews WHERE id=? AND account=? AND chat=? AND status='pending'",(rid,account,chat)).fetchone()
                if not review or review["generation"]!=expected:
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":generation,"error":"review_missing_or_stale"}
                ids=json.loads(review["memory_ids"])
                proposal=json.loads(review["proposal"])
                rows=self.store._db.execute("SELECT * FROM memories WHERE account=? AND chat=? AND perspective='self' AND subject_id=? AND id IN ("+",".join("?" for _ in ids)+")",(account,chat,review["subject_id"],*ids)).fetchall()
                if len(rows)!=len(ids):
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":generation,"error":"fact_missing"}
                row_versions=proposal.get("rowVersions",{})
                if any(row_versions.get(r["id"]) != r["updated_at"] for r in rows):
                    self.store._db.rollback(); return {"ok":False,"stale":True,"generation":generation,"error":"facts_changed_since_review"}
                if action=="keep_both":
                    pass
                elif action=="archive":
                    if not target or target not in ids: raise ValueError("targetMemoryId must be a review member")
                    row=next(x for x in rows if x["id"]==target)
                    self.store._db.execute("INSERT OR REPLACE INTO memory_archives VALUES(?,?,?,?,?,?)",(target,account,chat,row["subject_id"],now,"review_archive"))
                    invalidate_derived(self.store._db,account,chat,[target])
                    self.store._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)",(account,chat,target,"maintenance_archived",now,_json({"reviewId":rid,"explicit":True})))
                else:
                    if proposal.get("reason") not in {"same_slot_different_value","possibly_outdated"}:
                        raise ValueError("this proposal is review-only; explicit keep_both or archive is required")
                    if not target or target not in ids or not successor or successor not in ids or target==successor: raise ValueError("supersede requires distinct targetMemoryId and successorMemoryId from this review")
                    src=next(x for x in rows if x["id"]==target)
                    dst=next(x for x in rows if x["id"]==successor)
                    # Supersede only deactivates the existing fact; never creates/rewrites one.
                    self.store._assert_no_supersession_cycle(successor,target)
                    self.store._db.execute("UPDATE memories SET active=0,updated_at=? WHERE id=? AND account=? AND chat=? AND subject_id=?",(now,target,account,chat,review["subject_id"]))
                    if dst["supersedes"] is None:
                        self.store._db.execute("UPDATE memories SET supersedes=?,updated_at=? WHERE id=? AND account=? AND chat=? AND subject_id=?",(target,now,successor,account,chat,review["subject_id"]))
                    self.store._db.execute("INSERT OR IGNORE INTO memory_supersessions(newer_id,older_id) VALUES(?,?)",(successor,target))
                    self.store._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)",(account,chat,target,"maintenance_superseded",now,_json({"by":successor,"explicit":True})))
                    self.store._refresh_claim_states(account,chat,review["subject_id"])
                    invalidate_derived(self.store._db,account,chat,[target,successor])
                if action=="keep_both":
                    self.store._db.execute("UPDATE memory_reviews SET status='applied' WHERE id=?",(rid,))
                generation+=1
                self.store._db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?",(generation,account,chat))
                from core.memory.GrowthMemory import sync_in_transaction
                sync_in_transaction(self.store,account,chat,[review['subject_id']])
                self.store._db.commit(); self.store._vector_cache.clear()
                return {"ok":True,"generation":generation,"action":action,"memoryIds":ids}
            except Exception:
                self.store._db.rollback(); raise
                 
             