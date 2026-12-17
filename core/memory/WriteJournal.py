"""Durable, bounded write-job journal for deferred memory extraction."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
import hashlib
import re
import secrets
import time
import uuid
from pathlib import Path

from core.memory.primitives import SCOPE_RE, contains_sensitive as _contains_sensitive
from core.memory.StorageScope import PARTITION as CHAT_RE
from core.memory.SourceTracing import normalize_source_id
from core.memory.StoreFileLock import StoreFileLock


class WriteJournal:
    STATUSES = {"pending", "processing", "retry_wait", "stored", "ignored", "cancelled", "failed", "expired"}
    TERMINAL = {"stored", "ignored", "cancelled", "failed", "expired"}
    SAFE_ERRORS = {"temporary", "model_unavailable", "invalid_result", "generation_changed", "storage_error"}

    def __init__(self, store, ttl_ms=24 * 60 * 60 * 1000):
        if type(ttl_ms) is not int or not 60_000 <= ttl_ms <= 7 * 24 * 60 * 60 * 1000:
            raise ValueError("ttl_ms must be between one minute and seven days")
        self.store, self.ttl_ms = store, ttl_ms
        with store._lock, StoreFileLock(None if store.db_path == ':memory:' else Path(store.db_path).resolve().parent, directory=True):
            store._db.executescript("""
            CREATE TABLE IF NOT EXISTS memory_write_jobs(
              job_id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
              request_id TEXT NOT NULL, generation INTEGER NOT NULL, payload TEXT,
              status TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
              available_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              worker_id TEXT, lease_token TEXT, lease_until INTEGER,
              error_code TEXT, UNIQUE(account,chat,request_id));
            CREATE INDEX IF NOT EXISTS memory_write_jobs_claim ON memory_write_jobs(account,chat,status,available_at,created_at);
            CREATE INDEX IF NOT EXISTS memory_write_jobs_capacity ON memory_write_jobs(account,chat,status);
            """)
            cols = {r[1] for r in store._db.execute("PRAGMA table_info(memory_write_jobs)")}
            if "payload_digest" not in cols:
                store._db.execute("ALTER TABLE memory_write_jobs ADD COLUMN payload_digest TEXT")
            store._db.commit()
        store.write_journal=self

    @contextmanager
    def recovery_budget(self, max_steps=100_000):
        """Cap aggregate SQLite VM work across one recovery pass.

        Already committed claims remain valid. Interrupted work is rolled back;
        callers return claims collected before exhaustion and retry later.
        The store lock prevents another thread from consuming this budget.
        """
        if type(max_steps) is not int or max_steps < 100:
            raise ValueError("max_steps must be an integer >= 100")
        budget = {"exhausted": False}
        remaining = max_steps // 100
        def progress():
            nonlocal remaining
            remaining -= 1
            if remaining <= 0:
                budget["exhausted"] = True
                return 1
            return 0
        with self.store._lock:
            self.store._db.set_progress_handler(progress, 100)
            try:
                yield budget
            except sqlite3.OperationalError as error:
                if not budget["exhausted"] or getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
                    raise
            finally:
                self.store._db.set_progress_handler(None, 0)
                if budget["exhausted"] and self.store._db.in_transaction:
                    self.store._db.rollback()

    def _scope(self, body):
        if self.store._perspective(body) != "self":raise ValueError("write journal supports only self perspective")
        a, c = body.get("accountScope"), body.get("chatKey")
        if not isinstance(a, str) or not SCOPE_RE.fullmatch(a): raise ValueError("invalid accountScope")
        if not isinstance(c, str) or not CHAT_RE.fullmatch(c): raise ValueError("invalid chatKey")
        return self.store._scope(body)

    def _generation(self, account, chat):
        return self.store._generation(account, chat)

    def _payload(self, body):
        # Persist only bounded user excerpts and extraction candidates, never model output or config.
        obs = body.get("observations", [])
        if not isinstance(obs, list) or len(obs) > 20: raise ValueError("observations must contain at most 20 items")
        subjects = body.get("subjectIds")
        if not isinstance(subjects, list) or len(subjects) > 32 or any(not isinstance(x, str) or not SCOPE_RE.fullmatch(x) for x in subjects):
            raise ValueError("invalid subjectIds")
        ids = body.get("sourceIds", [])
        if not isinstance(ids, list) or len(ids) > 20:
            raise ValueError("invalid sourceIds")
        ids = [normalize_source_id(source) for source in ids]
        text = body.get("text", "")
        if not isinstance(text, str): raise ValueError("text must be a string")
        text = text[:1000]
        records = []; found_subjects=set(); found_sources=set(); sensitive=False
        total = 0
        for o in obs:
            if not isinstance(o, dict): raise ValueError("observation must be an object")
            # Exact allowlist excludes model reply, prompts, credentials, and arbitrary metadata.
            item = {}
            for k, maximum in (("sourceText", 1200), ("text", 1000)):
                v = o.get(k)
                if v is not None:
                    if not isinstance(v, str): raise ValueError("observation text must be a string")
                    item[k] = v[:maximum]
                    if k == "sourceText": total += len(item[k])
            # Use the direct-write provenance contract on the verbatim excerpt.
            from core.memory.SourceTracing import validate_trace
            trace = validate_trace({**o, "text": item.get("sourceText", item.get("text"))})
            item["role"] = trace["role"]
            if trace["originalText"] is not None:
                item["originalText"] = trace["originalText"]
            source=o.get("sourceId"); sid=o.get("subjectId"); subj=o.get("subject"); at=o.get("at")
            source = normalize_source_id(source)
            if not isinstance(sid,str) or not SCOPE_RE.fullmatch(sid): raise ValueError("invalid subjectId")
            if not isinstance(subj,str) or not 1<=len(subj)<=80: raise ValueError("invalid subject")
            if type(at) is not int or at < 0: raise ValueError("invalid at")
            if not isinstance(o.get("text"),str) or not 1<=len(o["text"])<=1000: raise ValueError("invalid observation text")
            item.update(sourceId=source.lower(), subjectId=sid.lower(), subject=subj, at=at)
            found_subjects.add(sid.lower()); found_sources.add(source.lower())
            for k in ("originalLength", "sourceStart", "truncated", "timeUnknown"):
                if k in o:
                    v = o[k]
                    if k == "originalLength" and (type(v) is not int or v < 0): raise ValueError("invalid originalLength")
                    if k == "sourceStart" and (type(v) is not int or v < 0): raise ValueError("invalid sourceStart")
                    if k in ("truncated", "timeUnknown") and type(v) is not bool: raise ValueError("invalid truncated")
                    item[k] = v
            if item.get("originalLength",len(item.get("sourceText",item["text"]))) < len(item.get("sourceText",item["text"])): raise ValueError("inconsistent originalLength")
            if "sourceStart" in item and item["sourceStart"] + len(item.get("sourceText",item["text"])) > item.get("originalLength",0): raise ValueError("inconsistent sourceStart")
            if any(_contains_sensitive(item.get(k, "")) for k in ("sourceText", "text", "originalText")):
                sensitive=True
            anchor=o.get("anchorDate")
            if anchor is not None:
                if not isinstance(anchor,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",anchor):raise ValueError("invalid anchorDate")
                if not item.get("timeUnknown"):
                    item["anchorDate"]=anchor
            records.append(item)
        if total > 8000: raise ValueError("sourceText exceeds 8000 characters")
        if _contains_sensitive(text): sensitive=True
        if subjects and set(x.lower() for x in subjects) != found_subjects: raise ValueError("subjectIds do not match observations")
        if ids and set(ids) != found_sources: raise ValueError("sourceIds do not match observations")
        if len(found_subjects)>32: raise ValueError("too many subjects")
        return {"text": text, "observations": records, "subjectIds": sorted(found_subjects),
                "sourceIds": sorted(found_sources), "sensitive": sensitive}

    def _prune(self, now, account):
        # Bound terminal tombstones while preserving idempotency for a week.
        self.store._db.execute("DELETE FROM memory_write_jobs WHERE account=? AND status IN ('stored','ignored','cancelled','failed','expired') AND created_at<?", (account, now-7*24*60*60*1000))
        self.store._db.execute("DELETE FROM memory_write_jobs WHERE job_id IN (SELECT job_id FROM memory_write_jobs WHERE account=? AND status IN ('stored','ignored','cancelled','failed','expired') ORDER BY created_at DESC LIMIT -1 OFFSET 2048)", (account,))

    def _scrub_expired(self, now):
        self.store._db.execute("UPDATE memory_write_jobs SET status='expired',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL WHERE expires_at<=? AND status NOT IN ('stored','ignored','cancelled','failed','expired')", (now,))

    def enqueue(self, body):
        account, chat = self._scope(body)
        request = body.get("requestId"); generation = body.get("expectedGeneration")
        if not isinstance(request, str) or not 1 <= len(request) <= 128: raise ValueError("invalid requestId")
        if type(generation) is not int or generation < 0: raise ValueError("expectedGeneration is required")
        payload = self._payload(body); sensitive=payload.pop("sensitive"); encoded = json.dumps(payload if not sensitive else {"sensitive":True,"subjectIds":payload["subjectIds"],"sourceIds":payload["sourceIds"]}, ensure_ascii=False, separators=(",", ":")); digest=hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        now = self.store.now()
        with self.store._lock:
            self.store._db.execute("BEGIN IMMEDIATE")
            try:
                self._scrub_expired(now)
                self._prune(now, account)
                current = self._generation(account, chat)
                from core.memory.IdentityConstitution import guard
                guard(self.store,account,chat,"enqueue",body)
                if generation != current:
                    self.store._db.commit(); return {"ok": True, "status": "ignored", "stale": True}
                # Revocation follows the canonical source across new requests and
                # current generations; never retain its raw observation again.
                if any(__import__('core.memory.SourceRevocation',fromlist=['source_is_revoked']).source_is_revoked(self.store,account,chat,row['subjectId'],row['sourceId']) for row in payload['observations']):
                    self.store._db.commit(); return {"ok": True, "status": "cancelled", "sourceRevoked": True}
                old = self.store._db.execute("SELECT job_id,status,payload FROM memory_write_jobs WHERE account=? AND chat=? AND request_id=?", (account, chat, request)).fetchone()
                if old:
                    digest_row=self.store._db.execute("SELECT payload_digest FROM memory_write_jobs WHERE account=? AND chat=? AND request_id=?",(account,chat,request)).fetchone()[0]
                    if digest_row != digest: raise ValueError("requestId already used with different payload")
                    self.store._db.commit(); return {"ok": True, "jobId": old[0], "status": old[1], "duplicate": True}
                n = self.store._db.execute("SELECT COUNT(*) FROM memory_write_jobs WHERE account=? AND status IN ('pending','processing','retry_wait')", (account,)).fetchone()[0]
                m = self.store._db.execute("SELECT COUNT(*) FROM memory_write_jobs WHERE account=? AND chat=? AND status IN ('pending','processing','retry_wait')", (account, chat)).fetchone()[0]
                if n >= 512 or m >= 64:
                    self.store._db.commit(); return {"ok": True, "status": "ignored", "capacity": True}
                jid = uuid.uuid4().hex
                status = "ignored" if sensitive else "pending"
                self.store._db.execute("INSERT INTO memory_write_jobs(job_id,account,chat,request_id,generation,payload,payload_digest,status,created_at,expires_at,available_at) VALUES(?,?,?,?,?,?,?, ?,?,?,?)", (jid, account, chat, request, generation, None if sensitive else encoded, digest, status, now, now+self.ttl_ms, now))
                self.store._db.commit(); return {"ok": True, "jobId": jid, "status": status}
            except Exception:
                self.store._db.rollback(); raise

    def claim(self, body):
        account, chat = self._scope(body)
        worker = body.get("workerId"); limit = body.get("limit", 1); lease_ms = body.get("leaseMs", 60_000)
        gen = body.get("expectedGeneration")
        if not isinstance(worker, str) or not 1 <= len(worker) <= 128: raise ValueError("invalid workerId")
        if type(limit) is not int or not 1 <= limit <= 8: raise ValueError("limit must be 1..8")
        if type(lease_ms) is not int or not 30_000 <= lease_ms <= 180_000: raise ValueError("leaseMs must be 30000..180000")
        if gen is not None and (type(gen) is not int or gen < 0): raise ValueError("expectedGeneration must be a non-negative integer")
        now = self.store.now()
        with self.store._lock:
            self.store._db.execute("BEGIN IMMEDIATE")
            try:
                self._scrub_expired(now); current = self._generation(account, chat)
                if gen is not None and (type(gen) is not int or gen != current):
                    self.store._db.commit(); return {"ok": True, "generation": current, "items": []}
                self.store._db.execute("UPDATE memory_write_jobs SET status='retry_wait',worker_id=NULL,lease_token=NULL,lease_until=NULL,available_at=? WHERE account=? AND chat=? AND status='processing' AND lease_until<=? AND attempts<3", (now, account, chat, now))
                self.store._db.execute("UPDATE memory_write_jobs SET status='failed',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL,error_code='temporary' WHERE account=? AND chat=? AND status='processing' AND lease_until<=? AND attempts>=3", (account, chat, now))
                rows = self.store._db.execute("SELECT job_id,request_id,generation,payload,attempts FROM memory_write_jobs WHERE account=? AND chat=? AND generation=? AND status IN ('pending','retry_wait') AND available_at<=? AND expires_at>? AND attempts<3 ORDER BY created_at,rowid LIMIT ?", (account, chat, current, now, now, limit)).fetchall()
                out=[]
                for row in rows:
                    token=secrets.token_hex(32); attempts=row[4]+1
                    self.store._db.execute("UPDATE memory_write_jobs SET status='processing',attempts=?,worker_id=?,lease_token=?,lease_until=? WHERE job_id=?", (attempts,worker,token,now+lease_ms,row[0]))
                    out.append({"jobId":row[0],"requestId":row[1],"generation":row[2],"attempt":attempts,"leaseToken":token,"leaseUntil":now+lease_ms,"task":json.loads(row[3])})
                self.store._db.commit(); return {"ok":True,"generation":current,"items":out}
            except Exception: self.store._db.rollback(); raise

    def finish(self, body):
        account, chat = self._scope(body); jid=body.get("jobId"); token=body.get("leaseToken"); gen=body.get("expectedGeneration")
        status=body.get("status"); err=body.get("errorCode")
        if not isinstance(jid,str) or len(jid)>128 or not isinstance(token,str) or not 32<=len(token)<=128: raise ValueError("invalid lease identity")
        if type(gen) is not int or gen<0: raise ValueError("expectedGeneration is required")
        if status not in {"stored","ignored","retry_wait","failed"}: raise ValueError("invalid completion status")
        if err is not None and err not in self.SAFE_ERRORS: raise ValueError("invalid errorCode")
        now=self.store.now()
        with self.store._lock:
            self.store._db.execute("BEGIN IMMEDIATE")
            try:
                cur=self.store._db.execute("SELECT generation,attempts,lease_until FROM memory_write_jobs WHERE job_id=? AND account=? AND chat=? AND status='processing' AND lease_token=?",(jid,account,chat,token)).fetchone()
                current=self._generation(account,chat)
                if not cur or cur[0]!=gen or cur[0]!=current or cur[2] is None or cur[2]<=now:
                    self.store._db.commit(); return {"ok":True,"stale":True,"status":"ignored"}
                if status=="retry_wait" and cur[1]>=3: status="failed"
                if status=="stored":
                    request_id=self.store._db.execute("SELECT request_id FROM memory_write_jobs WHERE job_id=?",(jid,)).fetchone()[0]
                    if not self.store._db.execute("SELECT 1 FROM requests WHERE account=? AND chat=? AND request_id=?",(account,chat,request_id)).fetchone():
                        raise ValueError("stored status requires a committed remember request")
                payload = None if status in self.TERMINAL else self.store._db.execute("SELECT payload FROM memory_write_jobs WHERE job_id=?",(jid,)).fetchone()[0]
                delay=min(300_000, 5_000*(2**max(0,cur[1]-1))) if status=="retry_wait" else 0
                self.store._db.execute("UPDATE memory_write_jobs SET status=?,payload=?,available_at=?,worker_id=NULL,lease_token=NULL,lease_until=NULL,error_code=? WHERE job_id=?",(status,payload,now+delay,err,jid))
                self.store._db.commit(); return {"ok":True,"status":status}
            except Exception: self.store._db.rollback(); raise

    def status(self, body):
        account,chat=self._scope(body); request=body.get("requestId"); jid=body.get("jobId")
        with self.store._lock:
            self._scrub_expired(self.store.now())
            if request is not None:
                row=self.store._db.execute("SELECT job_id,status,generation,created_at,expires_at,error_code FROM memory_write_jobs WHERE account=? AND chat=? AND request_id=?",(account,chat,request)).fetchone()
            elif jid is not None:
                row=self.store._db.execute("SELECT job_id,status,generation,created_at,expires_at,error_code FROM memory_write_jobs WHERE account=? AND chat=? AND job_id=?",(account,chat,jid)).fetchone()
            else: raise ValueError("requestId or jobId is required")
            self.store._db.commit()
        if not row: return {"ok":True,"found":False}
        return {"ok":True,"found":True,"jobId":row[0],"status":row[1],"generation":row[2],"createdAt":row[3],"expiresAt":row[4],"errorCode":row[5]}

    def pending_chats(self, account, allowed_chats, limit=64):
        """Return ready chat scopes restricted in SQL to the caller's allowed list."""
        if not isinstance(account,str) or not SCOPE_RE.fullmatch(account): raise ValueError("invalid accountScope")
        if not isinstance(allowed_chats,list) or len(allowed_chats)>16384 or any(not isinstance(c,str) or not CHAT_RE.fullmatch(c) for c in allowed_chats): raise ValueError("invalid allowed_chats")
        if type(limit) is not int or not 1<=limit<=64: raise ValueError("limit must be 1..64")
        if not allowed_chats:return []
        now=self.store.now()
        with self.store._lock:
            self._scrub_expired(now)
            sql="SELECT j.chat FROM memory_write_jobs j JOIN scopes s ON s.account=j.account AND s.chat=j.chat WHERE j.account=? AND j.chat IN (SELECT value FROM json_each(?)) AND j.generation=s.generation AND j.expires_at>? AND ((j.status IN ('pending','retry_wait') AND j.available_at<=?) OR (j.status='processing' AND j.lease_until<=?)) GROUP BY j.chat ORDER BY MIN(j.created_at) LIMIT ?"
            pairs=[self._scope({"accountScope":account,"chatKey":chat}) for chat in allowed_chats]
            sql=sql.replace("j.account=? AND j.chat IN (SELECT value FROM json_each(?))","EXISTS (SELECT 1 FROM json_each(?) pair WHERE json_extract(pair.value,'$[0]')=j.account AND json_extract(pair.value,'$[1]')=j.chat)")
            rows=self.store._db.execute(sql,[json.dumps(pairs),now,now,now,limit]).fetchall()
            self.store._db.commit()
        return [r[0] for r in rows]

    def cancel_scope(self, account, chat, new_generation):
        """Cancel queued/in-flight jobs; caller may invoke inside forget transaction."""
        self.store._db.execute("UPDATE memory_write_jobs SET status='cancelled',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL,error_code=NULL WHERE account=? AND chat=? AND generation<? AND status IN ('pending','processing','retry_wait')",(account.lower(),chat,new_generation))

    def mark_stored_in_transaction(self, account, chat, request_id, generation):
        self.store._db.execute("UPDATE memory_write_jobs SET status='stored',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL,error_code=NULL WHERE account=? AND chat=? AND request_id=? AND generation=? AND status IN ('processing','pending','retry_wait')",(account.lower(),chat,request_id,generation))

    def validate_commit_in_transaction(self, body):
        """Fence a fact write inside MemoryStore's transaction using the current lease and sources."""
        jid,token=body.get("writeJobId"),body.get("writeLeaseToken")
        if jid is None and token is None:
            account,chat=self._scope(body)
            if self.store._db.execute("SELECT 1 FROM memory_write_jobs WHERE account=? AND chat=? AND request_id=? AND status IN ('pending','processing','retry_wait')",(account,chat,body.get("requestId"))).fetchone():raise ValueError("write lease required")
            return
        if not isinstance(jid,str) or not isinstance(token,str):raise ValueError("invalid write lease")
        account,chat=self._scope(body); gen=body.get("expectedGeneration")
        row=self.store._db.execute("SELECT request_id,generation,payload,status,lease_token,lease_until FROM memory_write_jobs WHERE job_id=? AND account=? AND chat=?",(jid,account,chat)).fetchone()
        if not row or row[0]!=body.get("requestId") or row[1]!=gen or row[3]!="processing" or row[4]!=token or row[5] is None or row[5]<=self.store.now():raise ValueError("stale write lease")
        if self._generation(account,chat)!=gen:raise ValueError("stale write generation")
        payload=json.loads(row[2] or "{}")
        available={(o.get("subjectId"),o.get("sourceId")) for o in payload.get("observations",[])}
        items=body.get("items",[])
        if not isinstance(items,list):raise ValueError("invalid items")
        for item in items:
            if not isinstance(item,dict) or not isinstance(item.get("subjectId"),str) or not isinstance(item.get("sourceIds"),list) or not item["sourceIds"]:
                raise ValueError("write facts must cite journal observations")
            if any((item["subjectId"].lower(),normalize_source_id(sid)) not in available for sid in item["sourceIds"]):
                raise ValueError("write fact source is not in leased observations")

    def renew(self, body):
        account,chat=self._scope(body); jid=body.get("jobId"); token=body.get("leaseToken"); gen=body.get("expectedGeneration"); lease_ms=body.get("leaseMs",60_000)
        if not isinstance(jid,str) or not isinstance(token,str) or not 32<=len(token)<=128:raise ValueError("invalid lease identity")
        if type(gen) is not int or gen<0:raise ValueError("expectedGeneration is required")
        if type(lease_ms) is not int or not 30_000<=lease_ms<=180_000:raise ValueError("leaseMs must be 30000..180000")
        now=self.store.now()
        with self.store._lock:
            self.store._db.execute("BEGIN IMMEDIATE")
            try:
                cur=self.store._db.execute("UPDATE memory_write_jobs SET lease_until=? WHERE job_id=? AND account=? AND chat=? AND generation=? AND status='processing' AND lease_token=? AND lease_until>?",(now+lease_ms,jid,account,chat,gen,token,now))
                self.store._db.commit()
                return {"ok":True,"renewed":cur.rowcount==1,"leaseUntil":now+lease_ms if cur.rowcount==1 else None}
            except Exception:self.store._db.rollback();raise
