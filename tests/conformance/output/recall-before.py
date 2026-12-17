"""Scoped, durable fact memory store. Standard-library only; embeddings are optional."""
from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from datetime import datetime, timezone
from core.memory.MemoryOrganization import initialize_schema, invalidate_derived
from core.memory.MemoryDedup import fact_key as _fact_key
from core.memory.MemoryDecay import relevance_decay
from core.memory.TextIndex import scoped_lexical_ranks
from core.memory.DenseRecall import rank_scoped_vectors
from core.memory.RankFusion import reciprocal_rank_fusion
from core.memory.VectorIndex import cosine_normalized
from core.memory.TemporalMemory import TemporalMemory
from core.memory.EpisodeMemory import EpisodeMemory
from core.memory.ConflictResolver import ConflictResolver
from core.memory.EmotionMemory import initialize_emotion_schema, validate_emotion_tag

SCOPE_RE = re.compile(r"^[0-9a-fA-F]{64}$")
CHAT_RE = re.compile(r"^wechat:(?:group|private):[0-9]+$")
KINDS = {"fact", "preference", "event", "relation", "commitment"}

def _norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _contains_sensitive(text):
    # Explicit high-confidence personal identifiers and credential assignments only.
    patterns = (
        r"(?<!\d)1[3-9]\d{9}(?!\d)",
        r"(?<!\d)\d{17}[0-9Xx](?!\d)",
        r"(?:密码|口令|验证码|私钥|访问令牌)\s*(?:是|为|[:：=])\s*[^\s,;，；]{3,}",
        r"(?i)\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|passwd|secret|private[_ -]?key)\s*[:=]\s*[^\s,;]{8,}",
    )
    return any(re.search(p, text) for p in patterns)


def _human_when(observed_ms, now_ms):
    """Chinese relative time using UTC calendar dates; exact timestamp remains in observedAt."""
    date=datetime.fromtimestamp(observed_ms/1000,timezone.utc).date()
    today=datetime.fromtimestamp(now_ms/1000,timezone.utc).date()
    days=max(0,(today-date).days)
    if days==0: return "今天"
    if days==1: return "昨天"
    if days<7: return f"{days}天前"
    if days<14: return "上周"
    if days<30: return f"{days//7}周前"
    months=max(1,(today.year-date.year)*12+today.month-date.month)
    if months<12: return f"{months}个月前"
    years=max(1,months//12)
    return f"{years}年前"


def _memory_type(kind, slot):
    """Logical profile/event/record view; raw evidence is an orthogonal record layer."""
    if kind in {"event", "commitment"}:
        return "event"
    if kind in {"preference", "relation"}:
        return "profile"
    stable_slots = {
        "study_language", "study-language", "learning_language", "learning-language",
        "reply_style", "reply-style", "communication_style", "communication-style",
        "diet", "diet_preference", "diet-preference", "occupation", "timezone",
        "language_preference", "language-preference", "preferred_name", "preferred-name",
        "hobby", "location",
    }
    return "profile" if isinstance(slot, str) and slot.strip().casefold() in stable_slots else "record"


def _scope_subjects(body, *, required=False, limit=32):
    subjects = body.get("subjectIds")
    if subjects is None and not required:
        return None
    if (not isinstance(subjects, list) or not subjects or len(subjects) > limit or
            any(not isinstance(s, str) or not SCOPE_RE.fullmatch(s) for s in subjects)):
        raise ValueError("subjectIds must be a bounded non-empty list of 64-hex IDs")
    return list(dict.fromkeys(s.lower() for s in subjects))


class MemoryStore:
    def __init__(self, db_path, embedder=None, half_life_days=14, now=None, semantic_threshold=0.55):
        self.db_path = str(db_path)
        self.embedder = embedder
        self.half_life_days = float(half_life_days)
        self.now = now or (lambda: int(time.time() * 1000))
        self.semantic_threshold = float(semantic_threshold)
        if self.half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        if not 0 <= self.semantic_threshold <= 1:
            raise ValueError("semantic_threshold must be in [0,1]")
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._vector_cache = {}
        self._db = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self):
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS scopes(account TEXT NOT NULL, chat TEXT NOT NULL,
          generation INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account,chat));
        CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
          subject_id TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,
          norm_content TEXT NOT NULL, slot TEXT, value_norm TEXT NOT NULL, importance REAL NOT NULL,
          confidence REAL NOT NULL, observed_at INTEGER NOT NULL, created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, supersedes TEXT,
          generation INTEGER NOT NULL, model TEXT, dimension INTEGER, vector TEXT, vector_blob BLOB);
        CREATE INDEX IF NOT EXISTS memories_scope ON memories(account,chat,active,subject_id);
        CREATE INDEX IF NOT EXISTS memories_slot ON memories(account,chat,subject_id,kind,slot,active);
        CREATE UNIQUE INDEX IF NOT EXISTS memories_active_fact ON memories(account,chat,subject_id,kind,norm_content) WHERE active=1;
        CREATE TABLE IF NOT EXISTS memory_supersessions(newer_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
          older_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, PRIMARY KEY(newer_id,older_id),
          CHECK(newer_id<>older_id));
        CREATE INDEX IF NOT EXISTS memory_supersessions_older ON memory_supersessions(older_id,newer_id);
        CREATE TABLE IF NOT EXISTS sources(account TEXT NOT NULL, chat TEXT NOT NULL, source_id TEXT NOT NULL,
          subject_id TEXT NOT NULL, kind TEXT NOT NULL, norm_content TEXT NOT NULL, memory_id TEXT NOT NULL,
          PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content),
          FOREIGN KEY(memory_id) REFERENCES memories(id));
        -- Exact, bounded user excerpts are kept once per source, not copied to facts.
        -- A V3 migration has source IDs but no source text; never fabricate/backfill evidence.
        CREATE TABLE IF NOT EXISTS source_records(account TEXT NOT NULL, chat TEXT NOT NULL,
          subject_id TEXT NOT NULL, source_id TEXT NOT NULL, text TEXT NOT NULL,
          observed_at INTEGER NOT NULL, created_at INTEGER NOT NULL, truncated INTEGER NOT NULL DEFAULT 0,
          source_length INTEGER, source_start INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(account,chat,subject_id,source_id));
        CREATE INDEX IF NOT EXISTS source_records_scope ON source_records(account,chat,subject_id,source_id);
        -- Protect rollback compatibility: older store versions delete source links
        -- without knowing about source_records. Treat any link deletion as revocation.
        CREATE TRIGGER IF NOT EXISTS revoke_source_record_after_source_delete
        AFTER DELETE ON sources
        BEGIN
          INSERT OR IGNORE INTO source_record_tombstones(account,chat,subject_id,source_id,revoked_at,generation)
            SELECT OLD.account,OLD.chat,OLD.subject_id,OLD.source_id,
                   CAST(strftime('%s','now') AS INTEGER)*1000,
                   COALESCE((SELECT generation FROM scopes WHERE account=OLD.account AND chat=OLD.chat),0)
            WHERE EXISTS (SELECT 1 FROM source_records sr WHERE sr.account=OLD.account AND sr.chat=OLD.chat
                          AND sr.subject_id=OLD.subject_id AND sr.source_id=OLD.source_id);
          DELETE FROM source_records WHERE account=OLD.account AND chat=OLD.chat
            AND subject_id=OLD.subject_id AND source_id=OLD.source_id;
        END;
        -- Retain only IDs after revocation, so replayed batches cannot resurrect forgotten excerpts.
        CREATE TABLE IF NOT EXISTS source_record_tombstones(account TEXT NOT NULL,chat TEXT NOT NULL,
          subject_id TEXT NOT NULL,source_id TEXT NOT NULL,revoked_at INTEGER NOT NULL,generation INTEGER NOT NULL,
          PRIMARY KEY(account,chat,subject_id,source_id));
        CREATE TABLE IF NOT EXISTS requests(account TEXT NOT NULL, chat TEXT NOT NULL, request_id TEXT NOT NULL,
          response TEXT NOT NULL, PRIMARY KEY(account,chat,request_id));
        CREATE TABLE IF NOT EXISTS tombstones(account TEXT NOT NULL, chat TEXT NOT NULL, subject_id TEXT,
          memory_id TEXT, forgotten_at INTEGER NOT NULL, generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
          memory_id TEXT, event TEXT NOT NULL, at INTEGER NOT NULL, details TEXT);
        """)
        initialize_emotion_schema(self._db)
        if "vector_blob" not in {r[1] for r in self._db.execute("PRAGMA table_info(memories)")}:
            self._db.execute("ALTER TABLE memories ADD COLUMN vector_blob BLOB")
        try:
            self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(content, tokenize='trigram')")
            self._has_fts = True
        except sqlite3.OperationalError:
            self._has_fts = False
        cols={r[1] for r in self._db.execute("PRAGMA table_info(source_records)")}
        if "source_length" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN source_length INTEGER")
        if "source_start" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN source_start INTEGER NOT NULL DEFAULT 0")
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS memory_time(memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,time_text TEXT NOT NULL,precision TEXT NOT NULL,event_start TEXT,event_end TEXT,event_status TEXT,observed_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS memory_claims(memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,predicate TEXT NOT NULL,value TEXT NOT NULL,time_context TEXT,claim_state TEXT NOT NULL DEFAULT 'current',conflict_ids TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS episodes(id TEXT PRIMARY KEY,account TEXT NOT NULL,chat TEXT NOT NULL,subject_id TEXT NOT NULL,topic_key TEXT NOT NULL,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS episode_facts(episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,position INTEGER NOT NULL,PRIMARY KEY(episode_id,memory_id));
        """)
        initialize_schema(self._db)
        if "claim_text" not in {r[1] for r in self._db.execute("PRAGMA table_info(memory_claims)")}:self._db.execute("ALTER TABLE memory_claims ADD COLUMN claim_text TEXT")
        # Preserve the historical single-edge column while migrating it into the
        # complete correction relation used for lineage/history/forget operations.
        self._db.execute("INSERT OR IGNORE INTO memory_supersessions(newer_id,older_id) SELECT id,supersedes FROM memories WHERE supersedes IS NOT NULL AND id<>supersedes")
        self._db.commit()

    def _scope(self, body):
        account, chat = body.get("accountScope"), body.get("chatKey")
        if not isinstance(account, str) or not SCOPE_RE.fullmatch(account):
            raise ValueError("accountScope must be 64 hexadecimal characters")
        if not isinstance(chat, str) or not CHAT_RE.fullmatch(chat):
            raise ValueError("chatKey must match wechat:group:<digits> or wechat:private:<digits>")
        return account.lower(), chat

    def _generation(self, account, chat):
        self._db.execute("INSERT OR IGNORE INTO scopes(account,chat) VALUES(?,?)", (account, chat))
        return self._db.execute("SELECT generation FROM scopes WHERE account=? AND chat=?", (account, chat)).fetchone()[0]

    def _assert_no_supersession_cycle(self, newer_id, older_id):
        """Reject an edge that would make the scoped correction graph cyclic."""
        if newer_id == older_id:
            raise ValueError("supersession cannot reference the same memory")
        cycle = self._db.execute(
            "WITH RECURSIVE reach(id) AS ("
            " SELECT older_id FROM memory_supersessions WHERE newer_id=?"
            " UNION SELECT ms.older_id FROM memory_supersessions ms JOIN reach r ON ms.newer_id=r.id"
            ") SELECT 1 FROM reach WHERE id=? LIMIT 1", (older_id,newer_id)).fetchone()
        if cycle:
            raise ValueError("supersession would create a correction cycle")

    def context_state(self, body):
        """Fast scope/generation fence for skipped retrieval; does not embed the query."""
        account, chat = self._scope(body)
        subjects = _scope_subjects(body)
        with self._lock:
            generation = self._generation(account, chat)
            self._db.commit()
        return {"ok": True, "generation": generation, "items": [], "subjectIds": subjects or []}

    def revalidate(self, body):
        """Cheap exact-ID validity fence after reranking; never invokes the embedder."""
        account, chat = self._scope(body)
        subjects = _scope_subjects(body)
        memory_ids = body.get("memoryIds", [])
        expected = body.get("expectedGeneration")
        include_archived = body.get("includeArchived", False)
        include_superseded = body.get("includeSuperseded", False)
        if not isinstance(memory_ids, list) or len(memory_ids) > 12 or any(not isinstance(x, str) or not 1 <= len(x) <= 128 for x in memory_ids):
            raise ValueError("memoryIds must contain at most 12 IDs")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(include_archived) is not bool or type(include_superseded) is not bool:
            raise ValueError("history flags must be booleans")
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            if not memory_ids:
                self._db.commit()
                return {"ok": True, "stale": False, "generation": generation, "items": []}
            sql = "SELECT m.id,m.account,m.chat,m.subject_id,m.subject,m.kind,m.content,m.slot,m.importance,m.confidence,m.observed_at,m.created_at,m.updated_at,m.active,m.supersedes FROM memories m WHERE m.account=? AND m.chat=? AND m.id IN (" + ",".join("?" for _ in memory_ids) + ")"
            args = [account, chat, *memory_ids]
            if subjects is not None:
                if not subjects:
                    self._db.commit()
                    return {"ok": True, "stale": False, "generation": generation, "items": []}
                sql += " AND m.subject_id IN (" + ",".join("?" for _ in subjects) + ")"
                args.extend(s.lower() for s in subjects)
            if not include_superseded:
                sql += " AND m.active=1"
            if not include_archived:
                sql += " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
            rows = self._db.execute(sql, args).fetchall()
            self._db.commit()
            by_id = {r["id"]: r for r in rows}
            items = []
            for mid in memory_ids:
                row = by_id.get(mid)
                if row is not None:
                    items.append(self._memory_metadata(row, account, chat))
        return {"ok": True, "stale": False, "generation": generation, "items": items}

    def working_set(self, body):
        """Fetch a bounded active same-subject slot set for write-time arbitration."""
        account, chat = self._scope(body)
        subjects = _scope_subjects(body, required=True, limit=32)
        selectors = body.get("selectors")
        expected, limit = body.get("expectedGeneration"), body.get("limit", 24)
        if not isinstance(selectors, list) or not 1 <= len(selectors) <= 12:
            raise ValueError("selectors must contain 1..12 entries")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(limit) is not int or not 1 <= limit <= 24:
            raise ValueError("limit must be 1..24")
        allowed, prepared = set(subjects), []
        for selector in selectors:
            if not isinstance(selector, dict):
                raise ValueError("selector must be an object")
            sid, kind, slot = selector.get("subjectId"), selector.get("kind"), selector.get("slot")
            if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid) or sid.lower() not in allowed:
                raise ValueError("selector subjectId must belong to subjectIds")
            if kind not in KINDS:
                raise ValueError("invalid selector kind")
            if slot is not None and (not isinstance(slot, str) or not slot.strip() or len(slot) > 120):
                raise ValueError("selector slot must be null or bounded non-empty text")
            prepared.append((sid.lower(), kind, slot.strip() if isinstance(slot, str) else None))
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            rows_by_id = {}
            for sid, preferred_kind, slot in prepared:
                sql = ("SELECT m.id,m.account,m.chat,m.subject_id,m.subject,m.kind,m.content,m.slot,m.importance,"
                       "m.confidence,m.observed_at,m.created_at,m.updated_at,m.active,m.supersedes "
                       "FROM memories m WHERE m.account=? AND m.chat=? AND m.subject_id=? AND m.active=1 "
                       "AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)")
                args = [account, chat, sid]
                if slot is not None:
                    sql += " AND m.slot=?"
                    args.append(slot)
                sql += " ORDER BY CASE WHEN m.kind=? THEN 0 ELSE 1 END,m.updated_at DESC,m.id LIMIT ?"
                args += [preferred_kind, limit]
                for row in self._db.execute(sql, args):
                    rows_by_id[row["id"]] = row
            self._db.commit()
            rows = sorted(rows_by_id.values(), key=lambda r:(r["updated_at"],r["id"]), reverse=True)[:limit]
            items = []
            for row in rows:
                info = self._memory_metadata(row, account, chat)
                items.append({**info,"score":0.0,"when":_human_when(row["observed_at"],self.now()),
                              "ageDays":max(0,self.now()-row["observed_at"])/86400000})
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    def evidence(self, body):
        """Return bounded exact source excerpts linked to selected facts in this scope."""
        account, chat = self._scope(body)
        subjects = _scope_subjects(body, required=True, limit=32)
        memory_ids = body.get("memoryIds")
        expected = body.get("expectedGeneration")
        include_superseded = body.get("includeSuperseded", False)
        include_archived = body.get("includeArchived", False)
        limit, max_chars = body.get("limit", 2), body.get("maxChars", 800)
        if not isinstance(memory_ids, list) or not 1 <= len(memory_ids) <= 12 or any(not isinstance(x,str) or not 1 <= len(x) <= 128 for x in memory_ids):
            raise ValueError("memoryIds must contain 1..12 IDs")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(include_superseded) is not bool or type(include_archived) is not bool:
            raise ValueError("history flags must be booleans")
        if type(limit) is not int or not 0 <= limit <= 8:
            raise ValueError("limit must be 0..8")
        if type(max_chars) is not int or not 0 <= max_chars <= 4000:
            raise ValueError("maxChars must be 0..4000")
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            if limit == 0 or max_chars == 0:
                self._db.commit()
                return {"ok": True, "stale": False, "generation": generation, "items": []}
            marks_subjects = ",".join("?" for _ in subjects)
            marks_ids = ",".join("?" for _ in memory_ids)
            status = ("(m.active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer ON newer.id=ms.newer_id WHERE ms.older_id=m.id AND newer.account=m.account AND newer.chat=m.chat AND newer.subject_id=m.subject_id))" if include_superseded else "m.active=1")
            archive = "" if include_archived else " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
            sql = ("SELECT sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start,GROUP_CONCAT(DISTINCT m.id) AS memory_ids "
                   "FROM source_records sr JOIN sources s ON s.account=sr.account AND s.chat=sr.chat "
                   "AND s.subject_id=sr.subject_id AND s.source_id=sr.source_id "
                   "JOIN memories m ON m.id=s.memory_id AND m.account=s.account AND m.chat=s.chat "
                   "WHERE sr.account=? AND sr.chat=? AND sr.subject_id IN (" + marks_subjects + ") "
                   "AND m.id IN (" + marks_ids + ") AND " + status + archive + " "
                   "GROUP BY sr.account,sr.chat,sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start "
                   "ORDER BY sr.observed_at DESC,sr.created_at ASC,sr.source_id LIMIT ?")
            rows = self._db.execute(sql, (account,chat,*subjects,*memory_ids,limit)).fetchall()
            self._db.commit()
        items, used = [], 0
        for row in rows:
            remaining = max_chars-used
            if remaining <= 0:
                break
            text = row["text"][:remaining]
            if not text:
                continue
            items.append({"sourceId":row["source_id"],"subjectId":row["subject_id"],"text":text,
                          "observedAt":row["observed_at"],
                          "truncated":bool(row["truncated"]) or len(text)<len(row["text"]),
                          "sourceLength":row["source_length"],"sourceStart":row["source_start"],
                          "memoryIds":sorted(set((row["memory_ids"] or "").split(",")))})
            used += len(text)
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    def emotion_history(self, body):
        """Return scoped emotion history only for explicitly selected memory IDs."""
        account,chat=self._scope(body)
        subjects=_scope_subjects(body,required=True,limit=32)
        memory_ids=body.get("memoryIds")
        expected=body.get("expectedGeneration")
        limit=body.get("limit",4)
        include_evidence=body.get("includeEvidence",False)
        if not isinstance(memory_ids,list) or not 1<=len(memory_ids)<=8 or any(not isinstance(x,str) or not 1<=len(x)<=128 for x in memory_ids):
            raise ValueError("memoryIds must contain 1..8 IDs")
        if type(expected) is not int or expected<0: raise ValueError("expectedGeneration is required")
        if type(limit) is not int or not 1<=limit<=8: raise ValueError("emotion history limit must be 1..8")
        if type(include_evidence) is not bool: raise ValueError("includeEvidence must be boolean")
        with self._lock:
            generation=self._generation(account,chat)
            if generation!=expected:
                self._db.commit()
                return {"ok":True,"stale":True,"generation":generation,"items":[]}
            sql=("SELECT m.id AS memory_id,m.subject_id,e.source_id,e.label,e.valence,e.arousal,e.dominance,"
                 "e.intensity,e.confidence,e.evidence_text,e.observed_at,e.is_current FROM memory_emotion_events e "
                 "JOIN memories m ON m.id=e.memory_id WHERE m.account=? AND m.chat=? AND m.subject_id IN ("+
                 ",".join("?" for _ in subjects)+") AND m.id IN ("+",".join("?" for _ in memory_ids)+") "
                 "ORDER BY m.id,e.observed_at DESC,e.source_id DESC")
            rows=self._db.execute(sql,(account,chat,*subjects,*memory_ids)).fetchall()
            self._db.commit()
        grouped={};counts={}
        for row in rows:
            mid=row["memory_id"]
            if counts.get(mid,0)>=limit: continue
            event={"label":row["label"],"valence":row["valence"],"arousal":row["arousal"],
                   "dominance":row["dominance"],"intensity":row["intensity"],
                   "confidence":row["confidence"],"observedAt":row["observed_at"],"current":bool(row["is_current"])}
            if include_evidence:
                event.update(sourceId=row["source_id"],evidenceText=row["evidence_text"])
            grouped.setdefault((mid,row["subject_id"]),[]).append(event)
            counts[mid]=counts.get(mid,0)+1
        items=[{"memoryId":mid,"subjectId":sid,"emotions":events}
               for (mid,sid),events in grouped.items()]
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    def _memory_metadata(self, row, account, chat):
        has_evidence = self._db.execute(
            "SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat "
            "AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id "
            "WHERE s.account=? AND s.chat=? AND s.subject_id=? AND s.memory_id=? LIMIT 1",
            (account,chat,row["subject_id"],row["id"])).fetchone() is not None
        primary = _memory_type(row["kind"],row["slot"])
        views = [primary] + (["record"] if has_evidence and primary!="record" else [])
        child = None
        if not bool(row["active"]):
            child = self._db.execute(
                "SELECT m.id FROM memories m LEFT JOIN memory_supersessions ms ON ms.newer_id=m.id "
                "WHERE m.account=? AND m.chat=? AND m.subject_id=? AND (ms.older_id=? OR m.supersedes=?) "
                "ORDER BY m.active DESC,m.updated_at DESC,m.id LIMIT 1",
                (account,chat,row["subject_id"],row["id"],row["id"])).fetchone()
        archived = self._db.execute("SELECT 1 FROM memory_archives WHERE memory_id=? LIMIT 1",(row["id"],)).fetchone() is not None
        claim=self._db.execute("SELECT claim_state,conflict_ids FROM memory_claims WHERE memory_id=?",(row["id"],)).fetchone()
        temporal=self._db.execute("SELECT time_text,precision,event_start,event_end,event_status,observed_at FROM memory_time WHERE memory_id=?",(row["id"],)).fetchone()
        extra={"claimState":claim["claim_state"],"conflictIds":json.loads(claim["conflict_ids"])} if claim and bool(row["active"]) else {"claimState":"current","conflictIds":[]}
        if temporal: extra["temporal"]={"text":temporal["time_text"],"precision":temporal["precision"],"eventStart":temporal["event_start"],"eventEnd":temporal["event_end"],"status":temporal["event_status"],"observedAt":temporal["observed_at"]}
        topic=self._db.execute("SELECT e.topic_key FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id WHERE ef.memory_id=? AND e.account=? AND e.chat=? AND e.subject_id=? ORDER BY e.updated_at DESC LIMIT 1",(row["id"],account,chat,row["subject_id"])).fetchone()
        if topic: extra["topicKey"]=topic[0]
        emotion=self._db.execute("SELECT label,valence,arousal,dominance,intensity,confidence,observed_at,is_current FROM memory_emotions WHERE memory_id=?",(row["id"],)).fetchone()
        if emotion:
            extra["emotion"]={"label":emotion["label"],"valence":emotion["valence"],"arousal":emotion["arousal"],"dominance":emotion["dominance"],"intensity":emotion["intensity"],"confidence":emotion["confidence"],"observedAt":emotion["observed_at"],"current":bool(emotion["is_current"])}
        return {"id":row["id"],"subjectId":row["subject_id"],"subject":row["subject"],
                "kind":row["kind"],"slot":row["slot"],"content":row["content"],
                "importance":row["importance"],"confidence":row["confidence"],
                "observedAt":row["observed_at"],"createdAt":row["created_at"],
                "updatedAt":row["updated_at"],"archived":archived,
                "status":"current" if bool(row["active"]) else "superseded",
                "supersededBy":child["id"] if child else None,"supersedes":row["supersedes"],
                "memoryType":primary,"memoryTypes":views,"hasEvidence":has_evidence,**extra}

    def _insert_memory_emotion(self, memory_id, emotion):
        """Keep immutable event tags plus a source-time-ordered latest snapshot."""
        if not emotion:
            return
        self._db.execute(
            "INSERT OR IGNORE INTO memory_emotion_events(memory_id,source_id,label,valence,arousal,dominance,intensity,confidence,evidence_text,observed_at,is_current) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (memory_id,emotion["source_id"],emotion["label"],emotion["valence"],emotion["arousal"],emotion["dominance"],emotion["intensity"],emotion["confidence"],emotion["evidence_text"],emotion["observed_at"],int(emotion.get("current",True))))
        inserted=self._db.execute("SELECT changes()").fetchone()[0] == 1
        if not inserted:
            return
        # Bound emotional event history independently of durable fact lifetime.
        self._db.execute(
            "DELETE FROM memory_emotion_events WHERE memory_id=? AND source_id NOT IN "
            "(SELECT source_id FROM memory_emotion_events WHERE memory_id=? ORDER BY observed_at DESC,source_id DESC LIMIT 16)",
            (memory_id,memory_id))
        self._db.execute(
            "INSERT INTO memory_emotions(memory_id,label,valence,arousal,dominance,intensity,confidence,evidence_text,source_id,observed_at,is_current) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(memory_id) DO UPDATE SET label=excluded.label,valence=excluded.valence,arousal=excluded.arousal,"
            "dominance=excluded.dominance,intensity=excluded.intensity,confidence=excluded.confidence,"
            "evidence_text=excluded.evidence_text,source_id=excluded.source_id,observed_at=excluded.observed_at,is_current=excluded.is_current "
            "WHERE excluded.observed_at>=memory_emotions.observed_at",
            (memory_id,emotion["label"],emotion["valence"],emotion["arousal"],emotion["dominance"],emotion["intensity"],emotion["confidence"],emotion["evidence_text"],emotion["source_id"],emotion["observed_at"],int(emotion.get("current",True))))

    def _encode(self, texts):
        if not self.embedder:
            return None, None, None
        vectors = self.embedder.encode(texts)
        if len(vectors) != len(texts):
            raise ValueError("embedder returned wrong vector count")
        dim = int(self.embedder.dimension)
        name = str(self.embedder.name)
        result = []
        for v in vectors:
            vals = [float(x) for x in v]
            if len(vals) != dim or not all(math.isfinite(x) for x in vals):
                raise ValueError("invalid embedding vector")
            norm = math.sqrt(sum(x*x for x in vals))
            result.append([x / norm for x in vals] if norm else vals)
        return name, dim, result

    @staticmethod
    def _cosine(a, b):
        return cosine_normalized(a, b)

    def _refresh_claim_states(self, account, chat, subject_id):
        rows=self._db.execute("SELECT m.id,m.subject_id,m.slot,m.content,c.predicate,c.value,c.time_context,c.claim_text FROM memories m JOIN memory_claims c ON c.memory_id=m.id WHERE m.account=? AND m.chat=? AND m.subject_id=? AND m.active=1",(account,chat,subject_id)).fetchall()
        peers={r["id"]:set() for r in rows}
        for i,a in enumerate(rows):
            for b in rows[i+1:]:
                if ConflictResolver.conflicting(dict(a),dict(b)):
                    peers[a["id"]].add(b["id"]); peers[b["id"]].add(a["id"])
        for mid,ids in peers.items():
            self._db.execute("UPDATE memory_claims SET claim_state=?,conflict_ids=? WHERE memory_id=?",("disputed" if ids else "current",_json(sorted(ids)),mid))

    def remember(self, body):
        account, chat = self._scope(body)
        request_id = body.get("requestId")
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise ValueError("requestId must contain 1..128 characters")
        items = body.get("items")
        if not isinstance(items, list) or len(items) > 12:
            raise ValueError("items must be a list of at most 12 items")
        raw_records = body.get("sourceRecords", [])
        if not isinstance(raw_records, list) or len(raw_records) > 20:
            raise ValueError("sourceRecords must be a list of at most 20 items")
        source_records, source_chars, skipped_sensitive = {}, 0, 0
        for record in raw_records:
            if not isinstance(record, dict):
                raise ValueError("sourceRecord must be an object")
            sid, source_id, text = record.get("subjectId"), record.get("sourceId"), record.get("text")
            observed, truncated = record.get("observedAt"), record.get("truncated", False)
            original_length=record.get("originalLength")
            source_start=record.get("sourceStart",0)
            anchor_date=record.get("anchorDate")
            if not isinstance(text,str) or not text.strip() or len(text)>1200:
                raise ValueError("sourceRecord text must contain 1..1200 characters")
            if anchor_date is not None:
                try: parsed_anchor=datetime.strptime(anchor_date,"%Y-%m-%d").date()
                except (TypeError,ValueError): raise ValueError("sourceRecord anchorDate must be YYYY-MM-DD")
                if parsed_anchor.isoformat()!=anchor_date: raise ValueError("sourceRecord anchorDate must be YYYY-MM-DD")
                obs_day=datetime.fromtimestamp(observed/1000,timezone.utc).date() if type(observed) is int and observed>0 else None
                if obs_day is not None and abs((parsed_anchor-obs_day).days)>1: raise ValueError("sourceRecord anchorDate must be within one UTC calendar day of observedAt")
            if type(source_start) is not int or source_start<0: raise ValueError("sourceStart must be a non-negative integer")
            if original_length is not None and (type(original_length) is not int or original_length<source_start+len(text)): raise ValueError("originalLength must bound sourceStart plus text length")
            if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid):
                raise ValueError("sourceRecord subjectId must be 64 hexadecimal characters")
            if not isinstance(source_id, str) or not SCOPE_RE.fullmatch(source_id):
                raise ValueError("sourceRecord sourceId must be 64 hexadecimal characters")
            if type(observed) is not int or observed <= 0 or observed > self.now() + 60_000:
                raise ValueError("sourceRecord observedAt must be a plausible observation time")
            if type(truncated) is not bool:
                raise ValueError("sourceRecord truncated must be boolean")
            # Preserve quote/newline text as data; discard NUL and forbidden controls.
            cleaned = "".join(ch for ch in text if ch >= " " or ch in "\t\r\n")
            if not cleaned:
                continue
            if _contains_sensitive(cleaned):
                skipped_sensitive += 1
                continue
            source_chars += len(cleaned)
            if source_chars > 8000:
                raise ValueError("sourceRecords exceed the 8000 character budget")
            # First occurrence in this request wins; persisted source text is immutable.
            source_records.setdefault((sid.lower(), source_id.lower()),
                                      {"subject_id":sid.lower(),"source_id":source_id.lower(),
                                       "text":cleaned,"observed_at":observed,"truncated":truncated,"source_length":original_length,"source_start":source_start,"anchor_date":anchor_date})
        expected = body.get("expectedGeneration")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration must be a non-negative integer")
        # Do the potentially expensive model inference before opening a SQLite transaction
        # or acquiring the shared connection lock; generation is checked again under BEGIN.
        texts=[]
        for it in items:
            if not isinstance(it,dict) or not isinstance(it.get("content"),str):
                raise ValueError("each item must contain text content")
            content=it["content"].strip()
            if not 4 <= len(content) <= 240: raise ValueError("content must contain 4..240 characters")
            if _contains_sensitive(content): raise ValueError("content contains a sensitive personal identifier or credential")
            texts.append(content)
        model, dimension, vectors = self._encode(texts) if texts else (None,None,[])
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                generation = self._generation(account, chat)
                old = self._db.execute("SELECT response FROM requests WHERE account=? AND chat=? AND request_id=?", (account, chat, request_id)).fetchone()
                if old:
                    previous=json.loads(old[0])
                    self._db.commit()
                    if previous.get("generation") != generation:
                        return {"ok":False,"stale":True,"generation":generation,"stored":0}
                    return previous
                if expected is not None and int(expected) != generation:
                    self._db.rollback()
                    return {"ok": False, "stale": True, "generation": generation, "stored": 0}
                if getattr(self,"write_journal",None):self.write_journal.validate_commit_in_transaction(body)
                revoked = {(r["subject_id"], r["source_id"]) for r in self._db.execute(
                    "SELECT subject_id,source_id FROM source_record_tombstones WHERE account=? AND chat=?",
                    (account,chat))}
                source_records = {key:value for key,value in source_records.items() if key not in revoked}
                revoked_item_count = 0
                prepared = []
                for it in items:
                    if not isinstance(it, dict): raise ValueError("each item must be an object")
                    sid, subject = it.get("subjectId"), it.get("subject")
                    if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid): raise ValueError("subjectId must be 64 hexadecimal characters")
                    if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 80: raise ValueError("subject must contain 1..80 characters")
                    kind, content = it.get("kind"), it.get("content")
                    if kind not in KINDS: raise ValueError("invalid memory kind")
                    if not isinstance(content, str) or not 4 <= len(content.strip()) <= 240: raise ValueError("content must contain 4..240 characters")
                    if _contains_sensitive(content): raise ValueError("content contains a sensitive personal identifier or credential")
                    importance, confidence = float(it.get("importance", .5)), float(it.get("confidence", .7))
                    if not 0 <= importance <= 1 or not 0 <= confidence <= 1: raise ValueError("importance/confidence must be in [0,1]")
                    sources = it.get("sourceIds", [])
                    if not isinstance(sources, list) or not 1 <= len(sources) <= 8 or any(not isinstance(x, str) or not 1 <= len(x) <= 256 for x in sources): raise ValueError("sourceIds must contain 1..8 non-empty strings")
                    if any((sid.lower(), source.lower()) in revoked for source in sources):
                        # Forget revocation follows the source ID across retries/new request IDs.
                        revoked_item_count += 1
                        continue
                    slot = it.get("slot")
                    if slot is not None and (not isinstance(slot, str) or not slot.strip()): raise ValueError("slot must be a non-empty string")
                    observed = int(it.get("observedAt", self.now()))
                    emotion = validate_emotion_tag(it,sid.lower(),sources,source_records)
                    norm = _fact_key(content)
                    value_norm = _norm(content.split(":", 1)[-1] if ":" in content else content)
                    if kind in ("event","commitment"):
                        time_quote=it.get("claimText") if isinstance(it.get("claimText"),str) else content
                        time_source=next((source_records[(sid.lower(),src.lower())] for src in sources if (sid.lower(),src.lower()) in source_records and time_quote.casefold() in source_records[(sid.lower(),src.lower())]["text"].casefold()),None)
                        period=TemporalMemory.parse(time_quote,time_source["observed_at"],body.get("timeZone"),time_source.get("anchor_date")) if time_source else None
                        if period and period.get("eventStart"):
                            identity="\x1fdate:"+period["eventStart"]+":"+period["eventEnd"];norm+=identity;value_norm+=identity
                    prepared.append((it,sid.lower(),subject.strip(),kind,content.strip(),norm,slot,value_norm,importance,confidence,sources,observed,emotion))
                stored = 0; ids = []; linked_sources = set()
                for idx, row in enumerate(prepared):
                    it,sid,subject,kind,content,norm,slot,value_norm,importance,confidence,sources,observed,emotion = row
                    # A source ID is globally idempotent within this account/chat, even across retries.
                    prior_src = next((self._db.execute("SELECT memory_id FROM sources WHERE account=? AND chat=? AND source_id=? AND subject_id=? AND kind=? AND norm_content=?", (account,chat,x,sid,kind,norm)).fetchone() for x in sources if self._db.execute("SELECT 1 FROM sources WHERE account=? AND chat=? AND source_id=? AND subject_id=? AND kind=? AND norm_content=?", (account,chat,x,sid,kind,norm)).fetchone()), None)
                    if prior_src:
                        self._insert_memory_emotion(prior_src[0],emotion)
                        ids.append(prior_src[0]); linked_sources.update((sid.lower(), source) for source in sources); continue
                    supersedes = it.get("supersedes")
                    if supersedes:
                        target = self._db.execute("SELECT * FROM memories WHERE id=? AND account=? AND chat=? AND subject_id=? AND active=1", (supersedes,account,chat,sid)).fetchone()
                        if not target: raise ValueError("supersedes must identify an active memory in the same scope and subject")
                    else: target = None
                    duplicate = self._db.execute("SELECT * FROM memories WHERE account=? AND chat=? AND subject_id=? AND kind=? AND norm_content=? AND active=1", (account,chat,sid,kind,norm)).fetchone()
                    if not duplicate and slot:
                        duplicate = self._db.execute("SELECT * FROM memories WHERE account=? AND chat=? AND subject_id=? AND kind=? AND slot=? AND value_norm=? AND active=1", (account,chat,sid,kind,slot,value_norm)).fetchone()
                    if duplicate and target and duplicate["id"] == target["id"]:
                        # Same-value explicit confirmation is still a new revision:
                        # deactivate the old row below and create a distinct child ID.
                        # It must not become a duplicate/self-edge on the old row.
                        duplicate = None
                    if duplicate and target:
                        self._assert_no_supersession_cycle(duplicate["id"],target["id"])
                        # A correction can point at an already-active canonical value
                        # (for example, the user later confirms one side of a conflict).
                        # Reuse that canonical row, but attach the supersession edge and
                        # deactivate the contradicted row atomically rather than leaving
                        # both claims active or creating a duplicate fact.
                        mid = duplicate["id"]
                        invalidate_derived(self._db,account,chat,[target["id"],mid])
                        self._db.execute("UPDATE memories SET active=0,updated_at=? WHERE id=?", (self.now(),target["id"]))
                        self._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,target["id"],"superseded",self.now(),_json({"by": mid})))
                        self._db.execute("UPDATE memories SET supersedes=?,importance=MAX(importance,?),confidence=MAX(confidence,?),observed_at=MAX(observed_at,?),updated_at=? WHERE id=?", (target["id"],importance,confidence,observed,self.now(),mid))
                        self._db.execute("INSERT OR IGNORE INTO memory_supersessions(newer_id,older_id) VALUES(?,?)",(mid,target["id"]))
                        self._db.execute("DELETE FROM memory_archives WHERE memory_id=?",(mid,))
                        self._db.execute("INSERT OR IGNORE INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"confirmed",self.now(),None))
                    elif duplicate and not target:
                        mid = duplicate["id"]
                        self._db.execute("DELETE FROM memory_archives WHERE memory_id=?",(mid,))
                        invalidate_derived(self._db,account,chat,[mid])
                        self._db.execute("UPDATE memories SET importance=MAX(importance,?), confidence=MAX(confidence,?), observed_at=MAX(observed_at,?), updated_at=? WHERE id=?", (importance,confidence,observed,self.now(),mid))
                        self._db.execute("INSERT OR IGNORE INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"confirmed",self.now(),None))
                    else:
                        if target:
                            invalidate_derived(self._db,account,chat,[target["id"]])
                            self._db.execute("UPDATE memories SET active=0,updated_at=? WHERE id=?", (self.now(),target["id"]))
                            self._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,target["id"],"superseded",self.now(),_json({"by": "pending"})))
                        mid = uuid.uuid4().hex
                        vec = vectors[idx] if vectors else None
                        vector_blob=struct.pack("<"+"f"*len(vec),*vec) if vec else None
                        self._db.execute("INSERT INTO memories(id,account,chat,subject_id,subject,kind,content,norm_content,slot,value_norm,importance,confidence,observed_at,created_at,updated_at,active,supersedes,generation,model,dimension,vector,vector_blob) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (mid,account,chat,sid,subject,kind,content,norm,slot,value_norm,importance,confidence,observed,self.now(),self.now(),1,supersedes,generation,model,dimension,None,vector_blob))
                        if target:
                            self._db.execute("INSERT INTO memory_supersessions(newer_id,older_id) VALUES(?,?)",(mid,target["id"]))
                        if self._has_fts:
                            self._db.execute("INSERT INTO memory_fts(rowid,content) VALUES((SELECT rowid FROM memories WHERE id=?),?)", (mid,content))
                        self._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"remembered",self.now(),_json({"sourceCount":len(sources)})))
                        stored += 1
                    for source in sources:
                        self._db.execute("INSERT OR IGNORE INTO sources(account,chat,source_id,subject_id,kind,norm_content,memory_id) VALUES(?,?,?,?,?,?,?)", (account,chat,source,sid,kind,norm,mid))
                    self._insert_memory_emotion(mid,emotion)
                    linked_sources.update((sid.lower(), source) for source in sources)
                    quoted=it.get("claimText") if isinstance(it.get("claimText"),str) and len(it["claimText"])<=240 else content
                    cited=next((source_records[(sid.lower(),source.lower())] for source in sources if (sid.lower(),source.lower()) in source_records and quoted.casefold() in source_records[(sid.lower(),source.lower())]["text"].casefold()),None)
                    parsed_time=TemporalMemory.parse(quoted,cited["observed_at"],body.get("timeZone"),cited.get("anchor_date")) if cited else None
                    if parsed_time and parsed_time["text"].casefold() not in cited["text"].casefold(): parsed_time=None
                    time_cue=bool(cited and quoted.casefold() in cited["text"].casefold())
                    negated=bool(re.search(r"(?:not\s+(?:yet\s+)?(?:completed|finished|submitted|returned|cancelled|canceled)|(?:尚未|还没|还没有|没有|未)(?:完成|提交|归还|取消)|不再取消)",quoted,re.I))
                    status = None if not time_cue or negated else "planned" if re.search(r"(?:\b(?:will|plan(?:s|ned)? to)\b|准备|计划|将要)",quoted,re.I) else "cancelled" if re.search(r"(?:\b(?:cancel(?:led)?|canceled)\b|取消|不再)",quoted,re.I) else "completed" if re.search(r"\b(?:completed|finished|submitted|returned)\b|已(?:经)?(?:完成|提交|归还)|(?:完成了|提交了|归还了)",quoted,re.I) else None
                    if parsed_time or status:
                        parsed_time=parsed_time or {"text":"","precision":"unknown","eventStart":None,"eventEnd":None}
                        self._db.execute("INSERT OR REPLACE INTO memory_time(memory_id,time_text,precision,event_start,event_end,event_status,observed_at) VALUES(?,?,?,?,?,?,?)",(mid,parsed_time["text"],parsed_time["precision"],parsed_time["eventStart"],parsed_time["eventEnd"],status,cited["observed_at"]))
                    signature=ConflictResolver.signature(quoted,slot) if cited else None
                    if signature:
                        prior_claim=self._db.execute("SELECT predicate,value,time_context,claim_text FROM memory_claims WHERE memory_id=?",(mid,)).fetchone()
                        # A duplicate canonical fact may arrive through a longer
                        # correction/acknowledgement sentence. Keep its existing
                        # source-supported claim signature; replacing it with wrapper
                        # wording can make an unchanged opposite fact appear resolved.
                        if prior_claim is None or duplicate is None:
                            self._db.execute("INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,time_context,claim_text) VALUES(?,?,?,?,?)",(mid,signature[0] or "text",signature[1],parsed_time["eventStart"] if parsed_time else None,quoted))
                        self._refresh_claim_states(account,chat,sid.lower())
                    # Episode association uses literal slot labels only; references are fact IDs.
                    topic=EpisodeMemory.topic(it,cited["text"] if cited else None)
                    if topic:
                        existing_ep=self._db.execute("SELECT id FROM episodes WHERE account=? AND chat=? AND subject_id=? AND topic_key=? ORDER BY updated_at DESC LIMIT 1",(account,chat,sid,topic)).fetchone()
                        eid=existing_ep[0] if existing_ep else uuid.uuid4().hex
                        if not existing_ep: self._db.execute("INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?)",(eid,account,chat,sid,topic,self.now(),self.now(),generation))
                        self._db.execute("INSERT OR IGNORE INTO episode_facts VALUES(?,?,?)",(eid,mid,self.now()))
                        self._db.execute("UPDATE episodes SET updated_at=?,generation=? WHERE id=?",(self.now(),generation,eid))
                    ids.append(mid)
                # Persist only excerpts whose source key now links to an accepted
                # fact. Place this after the loop to retain evidence for duplicate
                # facts and prior-source retries (both can `continue` above).
                evidence_stored = 0
                for (sid, source_id), record in source_records.items():
                    if (sid, source_id) not in linked_sources:
                        continue
                    linked = self._db.execute(
                        "SELECT 1 FROM sources WHERE account=? AND chat=? AND subject_id=? AND source_id=? LIMIT 1",
                        (account, chat, sid, source_id)).fetchone()
                    if not linked:
                        continue
                    cursor = self._db.execute(
                        "INSERT INTO source_records(account,chat,subject_id,source_id,text,observed_at,created_at,truncated,source_length,source_start) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(account,chat,subject_id,source_id) DO UPDATE SET truncated=MAX(source_records.truncated,excluded.truncated), source_length=COALESCE(source_records.source_length,excluded.source_length)",
                        (account, chat, sid, source_id, record["text"], record["observed_at"], self.now(), int(record["truncated"]), record["source_length"], record["source_start"]))
                    evidence_stored += max(0, cursor.rowcount)
                for sid0 in {row[1] for row in prepared}: self._refresh_claim_states(account,chat,sid0)
                response = {"ok": True, "stored": stored, "memoryIds": ids, "generation": generation,
                            "sourceRecordsStored": evidence_stored,
                            "sourceRecordsSkippedSensitive": skipped_sensitive,
                            "sourceRecordsSkippedRevoked": revoked_item_count}
                self._db.execute("INSERT INTO requests VALUES(?,?,?,?)", (account,chat,request_id,_json(response)))
                if getattr(self,"write_journal",None):self.write_journal.mark_stored_in_transaction(account,chat,request_id,generation)
                self._db.commit()
                self._vector_cache.clear()
                return response
            except Exception:
                self._db.rollback(); raise

    def recall(self, body):
        account, chat = self._scope(body)
        query = body.get("query")
        if not isinstance(query, str) or not query.strip(): raise ValueError("query is required")
        include_archived=body.get("includeArchived",False)
        if type(include_archived) is not bool: raise ValueError("includeArchived must be boolean")
        include_superseded=body.get("includeSuperseded",False)
        if type(include_superseded) is not bool: raise ValueError("includeSuperseded must be boolean")
        candidate_only=body.get("candidateOnly",False)
        if type(candidate_only) is not bool: raise ValueError("candidateOnly must be boolean")
        limit = int(body.get("limit", 8))
        if not 1 <= limit <= 12: raise ValueError("limit must be 1..12")
        subjects = _scope_subjects(body)
        types = body.get("types")
        allowed_types={"profile","event","record"}
        if types is not None and (not isinstance(types,list) or any(not isinstance(t,str) or t not in allowed_types for t in types)):
            raise ValueError("types must contain profile/event/record values")
        types=list(dict.fromkeys(types)) if types is not None else None
        with self._lock:
            generation = self._generation(account,chat)
            self._db.commit()
            inactive = ("(active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer ON newer.id=ms.newer_id WHERE ms.older_id=memories.id AND newer.account=memories.account AND newer.chat=memories.chat AND newer.subject_id=memories.subject_id))" if include_superseded else "active=1")
            clauses = "account=? AND chat=? AND " + inactive + " AND confidence>=0.2"
            args = [account,chat]
            period=body.get("timeRange")
            if period is not None:
                if not isinstance(period,dict) or set(period)!={"start","end"}:raise ValueError("invalid timeRange")
                try:
                    start=datetime.strptime(period["start"],"%Y-%m-%d").date();end=datetime.strptime(period["end"],"%Y-%m-%d").date()
                except (TypeError,ValueError):raise ValueError("invalid timeRange")
                if start>end:raise ValueError("invalid timeRange")
                clauses+=" AND EXISTS(SELECT 1 FROM memory_time tm WHERE tm.memory_id=memories.id AND tm.event_start<=? AND tm.event_end>=?)";args.extend([end.isoformat(),start.isoformat()])
            if not include_archived:
                clauses += " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id)"
            if subjects is not None:
                if not subjects: return {"ok":True,"items":[],"generation":generation,"degraded":not bool(self.embedder)}
                clauses += " AND subject_id IN (" + ",".join("?" for _ in subjects) + ")"; args += [s.lower() for s in subjects]
            rows = self._db.execute("SELECT rowid,id,account,chat,subject_id,subject,kind,content,slot,importance,confidence,observed_at,created_at,updated_at,active,supersedes,model,dimension,EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id) AS archived,EXISTS(SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id WHERE s.memory_id=memories.id AND s.account=memories.account AND s.chat=memories.chat AND s.subject_id=memories.subject_id) AS has_evidence FROM memories WHERE " + clauses, args).fetchall()
            if types is not None:
                rows=[r for r in rows if set([_memory_type(r["kind"],r["slot"])] + (["record"] if r["has_evidence"] else [])).intersection(types)]
            if not rows: return {"ok":True,"items":[],"generation":generation,"degraded":not bool(self.embedder)}
            qvec = None; vec_info = None
            if self.embedder:
                name,dim,vecs=self._encode([query]); qvec=vecs[0]; vec_info=(name,dim)
            # Scope/type planning happens before query encoding, so skipped or
            # irrelevant memory kinds do not consume vector inference time.
            lexical = scoped_lexical_ranks(self._db, query, account, chat, include_superseded,
                                           include_archived, subjects, rows, self._has_fts,period)
            lex_order = sorted((r for r in rows if r["rowid"] in lexical), key=lambda r: lexical[r["rowid"]])
            vec_order=[]; cosines={}
            if qvec is not None:
                vec_order,cosines=rank_scoped_vectors(self._db,self._vector_cache,self.embedder,qvec,vec_info,
                    account,chat,inactive,subjects,rows,candidate_only,limit,self.semantic_threshold)
            scores=reciprocal_rank_fusion((lex_order, vec_order))
            # Relevance gate: lexical hit or calibrated embedding threshold; recency alone never qualifies.
            candidates=[r for r in rows if r["id"] in scores]
            now=self.now(); out=[]
            for r in candidates:
                age=max(0,now-r["observed_at"])/86400000
                primary_type = _memory_type(r["kind"], r["slot"])
                # Stable profiles do not become false due only to age.
                decay=relevance_decay(age, self.half_life_days, primary_type == "profile" or r["kind"] == "commitment")
                relevance=scores[r["id"]] * (.5 + .5*r["confidence"])
                score=relevance * decay * (.5 + .5*r["importance"])
                when=_human_when(r["observed_at"],now)
                views=[primary_type]+(["record"] if r["has_evidence"] and primary_type!="record" else [])
                child=self._db.execute("SELECT m.id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id WHERE m.account=? AND m.chat=? AND m.subject_id=? AND ms.older_id=? ORDER BY m.active DESC,m.updated_at DESC,m.id LIMIT 1",(account,chat,r["subject_id"],r["id"])).fetchone() if not bool(r["active"]) else None
                out.append({"id":r["id"],"subjectId":r["subject_id"],"subject":r["subject"],"kind":r["kind"],"slot":r["slot"],"archived":bool(r["archived"]),"content":r["content"],"importance":r["importance"],"confidence":r["confidence"],"when":when,"observedAt":r["observed_at"],"createdAt":r["created_at"],"updatedAt":r["updated_at"],"ageDays":age,"score":score,"memoryType":primary_type,"memoryTypes":views,"hasEvidence":bool(r["has_evidence"]),"status":"current" if bool(r["active"]) else "superseded","supersededBy":child["id"] if child else None,"supersedes":r["supersedes"],"lexicalHit":r["rowid"] in lexical,"semanticScore":cosines.get(r["id"])})
            out.sort(key=lambda x:x["score"],reverse=True)
            return {"ok":True,"items":out[:limit],"generation":generation,"degraded":not bool(self.embedder)}

    def episodes(self, body):
        account,chat=self._scope(body); ids=body.get("memoryIds",[]); expected=body.get("expectedGeneration")
        subjects=_scope_subjects(body); limit=body.get("limit",3); facts_limit=body.get("factsPerEpisode",8)
        if not isinstance(ids,list) or not 1<=len(ids)<=24 or any(not isinstance(x,str) for x in ids): raise ValueError("memoryIds must contain 1..24 IDs")
        if type(expected) is not int or not 0<=limit<=3 or not 1<=facts_limit<=8: raise ValueError("invalid generation or episode bounds")
        with self._lock:
            gen=self._generation(account,chat)
            if gen!=expected: self._db.commit(); return {"ok":True,"stale":True,"generation":gen,"items":[]}
            q="SELECT DISTINCT e.* FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id JOIN memories m ON m.id=ef.memory_id WHERE e.account=? AND e.chat=? AND m.id IN ("+",".join("?" for _ in ids)+") AND m.active=1"
            args=[account,chat,*ids]
            if subjects is not None: q+=" AND e.subject_id IN ("+",".join("?" for _ in subjects)+")"; args.extend(subjects)
            eps=self._db.execute(q+" ORDER BY e.updated_at DESC LIMIT ?",(*args,limit)).fetchall(); out=[]
            for ep in eps:
                live="(m.active=1 OR EXISTS(SELECT 1 FROM memory_supersessions ms JOIN memories n ON n.id=ms.newer_id WHERE ms.older_id=m.id AND n.account=m.account AND n.chat=m.chat AND n.subject_id=m.subject_id))" if body.get("includeSuperseded") is True else "m.active=1"
                archive="" if body.get("includeArchived") is True else " AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
                facts=self._db.execute("SELECT ef.memory_id FROM episode_facts ef JOIN memories m ON m.id=ef.memory_id WHERE ef.episode_id=? AND m.account=? AND m.chat=? AND m.subject_id=? AND "+live+archive+" ORDER BY ef.position DESC LIMIT ?",(ep["id"],account,chat,ep["subject_id"],facts_limit)).fetchall()
                out.append({"id":ep["id"],"subjectId":ep["subject_id"],"topicKey":ep["topic_key"],"factIds":[x[0] for x in facts],"generation":ep["generation"]})
            self._db.commit(); return {"ok":True,"stale":False,"generation":gen,"items":out}

    def related_claims(self, body):
        account,chat=self._scope(body); ids=body.get("memoryIds",[]); expected=body.get("expectedGeneration"); subjects=_scope_subjects(body)
        if not isinstance(ids,list) or not 1<=len(ids)<=12 or type(expected) is not int: raise ValueError("memoryIds and expectedGeneration are required")
        with self._lock:
            gen=self._generation(account,chat)
            if gen!=expected: self._db.commit(); return {"ok":True,"stale":True,"generation":gen,"items":[]}
            q="SELECT DISTINCT p.* FROM memory_claims c JOIN memories m ON m.id=c.memory_id JOIN memories p ON p.account=m.account AND p.chat=m.chat AND p.subject_id=m.subject_id AND p.slot IS m.slot AND p.active=1 JOIN memory_claims pc ON pc.memory_id=p.id WHERE m.id IN ("+",".join("?" for _ in ids)+") AND p.id NOT IN ("+",".join("?" for _ in ids)+") AND m.account=? AND m.chat=? AND c.claim_state='disputed' AND EXISTS(SELECT 1 FROM json_each(c.conflict_ids) WHERE value=p.id)"
            args=[*ids,*ids,account,chat]
            if subjects is not None: q+=" AND p.subject_id IN ("+",".join("?" for _ in subjects)+")"; args.extend(subjects)
            rows=self._db.execute(q+" LIMIT 24",args).fetchall(); out=[self._memory_metadata(r,account,chat) for r in rows]
            self._db.commit(); return {"ok":True,"stale":False,"generation":gen,"items":out}

    def forget(self, body):
        account,chat=self._scope(body); mid=body.get("memoryId"); sid=body.get("subjectId")
        if bool(mid)==bool(sid): raise ValueError("provide exactly one of memoryId or subjectId")
        if mid is not None and not isinstance(mid,str): raise ValueError("memoryId must be a string")
        if sid is not None and (not isinstance(sid,str) or not SCOPE_RE.fullmatch(sid)): raise ValueError("subjectId must be 64 hexadecimal characters")
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE"); generation=self._generation(account,chat)+1
                self._db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?",(generation,account,chat))
                if mid:
                    seed=self._db.execute("SELECT id,subject_id FROM memories WHERE id=? AND account=? AND chat=?",(mid,account,chat)).fetchone()
                    chain=set([mid]) if seed else set()
                    # Forget the complete correction lineage so an older/newer version cannot
                    # remain as a retrievable fact after forgetting one version of that fact.
                    changed=True
                    while changed and chain:
                        changed=False
                        descendants=self._db.execute("SELECT DISTINCT m.id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id WHERE m.account=? AND m.chat=? AND m.subject_id=? AND ms.older_id IN ("+",".join("?" for _ in chain)+")",(account,chat,seed["subject_id"],*chain)).fetchall()
                        for x in descendants:
                            if x["id"] not in chain: chain.add(x["id"]); changed=True
                        ancestors=self._db.execute("SELECT DISTINCT ms.older_id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id WHERE m.account=? AND m.chat=? AND m.subject_id=? AND ms.newer_id IN ("+",".join("?" for _ in chain)+")",(account,chat,seed["subject_id"],*chain)).fetchall()
                        for x in ancestors:
                            if x["older_id"] not in chain: chain.add(x["older_id"]); changed=True
                    rows=self._db.execute("SELECT id,subject_id,rowid FROM memories WHERE account=? AND chat=? AND id IN ("+",".join("?" for _ in chain)+")",(account,chat,*chain)).fetchall() if chain else []
                else:
                    rows=self._db.execute("SELECT id,subject_id,rowid FROM memories WHERE account=? AND chat=? AND subject_id=?",(account,chat,sid.lower())).fetchall()
                ids=[r["id"] for r in rows]
                invalidate_derived(self._db,account,chat,ids)
                revoked_sources=set()
                if ids:
                    marks=",".join("?" for _ in ids)
                    linked=self._db.execute(
                        "SELECT DISTINCT subject_id,source_id FROM sources WHERE account=? AND chat=? AND memory_id IN ("+marks+")",
                        (account,chat,*ids)).fetchall()
                    revoked_sources={(r["subject_id"],r["source_id"].lower()) for r in linked
                                     if isinstance(r["source_id"],str) and SCOPE_RE.fullmatch(r["source_id"])}
                for r in rows:
                    self._db.execute("INSERT INTO tombstones(account,chat,subject_id,memory_id,forgotten_at,generation) VALUES(?,?,?,?,?,?)",(account,chat,r["subject_id"],r["id"],self.now(),generation))
                    self._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at) VALUES(?,?,?,?,?)",(account,chat,r["id"],"forgotten",self.now()))
                    if self._has_fts: self._db.execute("DELETE FROM memory_fts WHERE rowid=?", (r["rowid"],))
                    self._db.execute("DELETE FROM sources WHERE memory_id=?", (r["id"],))
                    self._db.execute("DELETE FROM memories WHERE id=?", (r["id"],))
                # Forget is stronger than shared-source retention. Erase an excerpt
                # associated with a forgotten fact even if a sibling fact shared it.
                revoked_at=self.now()
                for subject_id,source_id in revoked_sources:
                    self._db.execute("INSERT OR IGNORE INTO source_record_tombstones(account,chat,subject_id,source_id,revoked_at,generation) VALUES(?,?,?,?,?,?)",(account,chat,subject_id,source_id,revoked_at,generation))
                    self._db.execute("DELETE FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?",(account,chat,subject_id,source_id))
                for sid0 in {r["subject_id"] for r in rows}: self._refresh_claim_states(account,chat,sid0)
                self._db.execute("DELETE FROM episodes WHERE account=? AND chat=? AND NOT EXISTS (SELECT 1 FROM episode_facts ef WHERE ef.episode_id=episodes.id)",(account,chat))
                self._db.execute("DELETE FROM source_records WHERE account=? AND chat=? AND NOT EXISTS (SELECT 1 FROM sources s WHERE s.account=source_records.account AND s.chat=source_records.chat AND s.subject_id=source_records.subject_id AND s.source_id=source_records.source_id)",(account,chat))
                if self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_write_jobs'").fetchone():
                    self._db.execute("UPDATE memory_write_jobs SET status='cancelled',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL WHERE account=? AND chat=? AND generation<? AND status IN ('pending','processing','retry_wait')",(account,chat,generation))
                self._db.commit(); self._vector_cache.clear(); return {"ok":True,"forgotten":len(ids),"memoryIds":ids,"generation":generation}
            except Exception: self._db.rollback(); raise

    def stats(self, body=None):
        with self._lock:
            if body is None:
                return {"ok":True,"active":self._db.execute("SELECT count(*) FROM memories WHERE active=1").fetchone()[0],"total":self._db.execute("SELECT count(*) FROM memories").fetchone()[0],"scopes":self._db.execute("SELECT count(*) FROM scopes").fetchone()[0]}
            a,c=self._scope(body); g=self._generation(a,c); self._db.commit()
            return {"ok":True,"active":self._db.execute("SELECT count(*) FROM memories WHERE account=? AND chat=? AND active=1",(a,c)).fetchone()[0],"total":self._db.execute("SELECT count(*) FROM memories WHERE account=? AND chat=?",(a,c)).fetchone()[0],"generation":g}

    def health(self, body=None):
        with self._lock:
            integrity=self._db.execute("PRAGMA quick_check").fetchone()[0]
            result={"ok":integrity=="ok","sqlite":sqlite3.sqlite_version,"integrity":integrity,"ftsTrigram":self._has_fts,"embedding":bool(self.embedder),"degraded":not bool(self.embedder),"embedder":getattr(self.embedder,"name",None),"halfLifeDays":self.half_life_days,"schemaVersion":7,"sourceRecords":self._db.execute("SELECT count(*) FROM source_records").fetchone()[0]}
            if body is not None:
                account,chat=self._scope(body)
                result["generation"]=self._generation(account,chat)
                self._db.commit()
            return result

    def decay_all(self):
        """Return decay metadata; scores are computed dynamically from observedAt."""
        return {"ok":True,"halfLifeDays":self.half_life_days,"updated":0,"strategy":"dynamic-exp-half-life"}

    def close(self):
        with self._lock:
            self._db.close()

