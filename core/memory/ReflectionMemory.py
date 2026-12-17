"""Bounded, source-dependent reflection guidance. Never canonical facts or evidence.

The default generator reflects on evidence use without a model call. A host may
inject an optional backend under an explicit disclosure and budget contract.
Generated guidance is unverified candidate data; admission is an explicit action.
All dependencies are rechecked on admission and every subsequent consumption.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid

from core.memory.CognitiveSupport import canonical, digest, eligible, normalize_perspective
from core.memory.IdentityConstitution import guard

HEX = re.compile(r"^[a-f0-9]{64}$", re.I)
GENERATOR = "source-discipline-v1"
MODEL_GENERATOR = "model-reflection-v1"
MODEL_UNCERTAINTY = "model_inference_unverified"


def initialize_schema(db):
    from core.memory.ReflectionBackend import initialize_schema as initialize_backend_schema
    initialize_backend_schema(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS memory_reflections(
      id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
      subject_id TEXT NOT NULL, perspective TEXT NOT NULL,
      content TEXT NOT NULL, status TEXT NOT NULL,
      provenance TEXT NOT NULL, generation INTEGER NOT NULL,
      created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
      supersedes TEXT, reason TEXT);
    CREATE INDEX IF NOT EXISTS memory_reflections_scope
      ON memory_reflections(account,chat,perspective,subject_id,status);
    CREATE TABLE IF NOT EXISTS memory_reflection_refs(
      reflection_id TEXT NOT NULL REFERENCES memory_reflections(id) ON DELETE CASCADE,
      memory_id TEXT NOT NULL, PRIMARY KEY(reflection_id,memory_id));
    CREATE INDEX IF NOT EXISTS memory_reflection_dependency
      ON memory_reflection_refs(memory_id,reflection_id);
    """)


def invalidate(db, account, chat, memory_ids):
    """Compose with canonical correction/forget/revocation; never commit here."""
    ids = list(dict.fromkeys(memory_ids))
    if not ids:
        return False
    marks = ",".join("?" for _ in ids)
    db.execute("SAVEPOINT reflection_invalidate")
    try:
        db.execute("UPDATE memory_reflections SET status='revoked',content='',reason='dependency_changed' "
                   "WHERE account=? AND chat=? AND id IN "
                   "(SELECT reflection_id FROM memory_reflection_refs WHERE memory_id IN (" + marks + "))",
                   (account, chat, *ids))
        db.execute("RELEASE reflection_invalidate")
        return False
    except sqlite3.DatabaseError:
        db.execute("ROLLBACK TO reflection_invalidate")
        db.execute("RELEASE reflection_invalidate")
    # An unusable dependency index cannot leave copied guidance behind. Resolve
    # affected views while canonical donors still exist, preserving sibling views.
    db.execute("SAVEPOINT reflection_invalidate_fallback")
    try:
        from core.memory.CognitiveSupport import _fallback_perspective_scope
        where, args = _fallback_perspective_scope(db, 'memory_reflections', account, chat, ids)
        db.execute("UPDATE memory_reflections SET status='revoked',content='',reason='dependency_changed' "
                   "WHERE " + where, args)
        db.execute("RELEASE reflection_invalidate_fallback")
    except sqlite3.DatabaseError:
        db.execute("ROLLBACK TO reflection_invalidate_fallback")
        db.execute("RELEASE reflection_invalidate_fallback")
        raise
    return True


class ReflectionMemory:
    def __init__(self, store):
        self.store, self.db = store, store._db

    def _scope(self, body):
        a, c = self.store._scope(body)
        view = normalize_perspective(body.get("perspective", "self"))
        expected = body.get("expectedGeneration")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration required")
        return a, c, view, expected

    @staticmethod
    def _ids(values, name, maximum=8):
        if (not isinstance(values, list) or not 1 <= len(values) <= maximum or
                any(not isinstance(x, str) or not 1 <= len(x) <= 128 for x in values)):
            raise ValueError("invalid " + name)
        return list(dict.fromkeys(values))

    @staticmethod
    def _subjects(body):
        values = body.get("subjectIds")
        if (not isinstance(values, list) or not 1 <= len(values) <= 32 or
                any(not isinstance(x, str) or not HEX.fullmatch(x) for x in values)):
            raise ValueError("subjectIds required")
        return list(dict.fromkeys(x.lower() for x in values))

    def _dependency(self, a, c, view, subject, mid):
        memory = eligible(self.store, a, c, mid, view, subject)
        if memory is None:
            return None
        refs = self.db.execute(
            "SELECT s.source_id,sr.role,sr.observed_at FROM sources s JOIN source_records sr "
            "ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id "
            "AND sr.source_id=s.source_id WHERE s.account=? AND s.chat=? AND s.subject_id=? "
            "AND s.memory_id=? ORDER BY s.source_id", (a, c, subject, mid)).fetchall()
        return {"memoryId": mid, "basis": memory["basis"], "sourceIds": memory["sourceIds"],
                "sourceReferences": [{"sourceId": r[0], "role": r[1], "observedAt": r[2]} for r in refs]}

    def _valid(self, row):
        try:
            p = json.loads(row["provenance"])
            deps = p["dependencies"]
            if self._model_provenance(p) and not self._valid_model_provenance(p):
                return False
            if (not isinstance(deps, list) or not 1 <= len(deps) <= 8 or
                    p["basis"] != digest(deps) or p["perspective"] != row["perspective"]):
                return False
            return all(self._dependency(row["account"], row["chat"], row["perspective"],
                                       row["subject_id"], dep["memoryId"]) == dep for dep in deps)
        except (KeyError, TypeError, ValueError):
            return False

    @staticmethod
    def _model_provenance(provenance):
        return (provenance.get("generator") == MODEL_GENERATOR or
                provenance.get("origin") == "model_reflection" or
                "model" in provenance or "uncertainty" in provenance)

    @staticmethod
    def _valid_model_provenance(provenance):
        model = provenance.get("model")
        return (provenance.get("generator") == MODEL_GENERATOR and
                provenance.get("uncertainty") == MODEL_UNCERTAINTY and isinstance(model, dict) and
                all(isinstance(model.get(k), str) and model[k].strip() for k in ("vendor", "purpose")) and
                isinstance(model.get("configDigest"), str) and HEX.fullmatch(model["configDigest"]) is not None)

    @staticmethod
    def _view(row):
        provenance = json.loads(row["provenance"])
        result = {"id": row["id"], "subjectId": row["subject_id"], "perspective": row["perspective"],
                "kind": "reflection", "evidence": False, "status": row["status"],
                "content": row["content"], "provenance": provenance,
                "createdAt": row["created_at"], "updatedAt": row["updated_at"],
                "supersedes": row["supersedes"]}
        if ReflectionMemory._model_provenance(provenance):
            result["uncertainty"] = provenance.get("uncertainty")
        return result

    def _insert(self, a, c, view, subject, content, provenance, generation, supersedes=None):
        rid = "reflection:" + view + ":" + uuid.uuid4().hex
        now = self.store.now()
        self.db.execute("INSERT INTO memory_reflections VALUES(?,?,?,?,?,?,'candidate',?,?,?,?,?,NULL)",
                        (rid, a, c, subject, view, content, canonical(provenance), generation, now, now, supersedes))
        self.db.executemany("INSERT INTO memory_reflection_refs VALUES(?,?)",
                            [(rid, mid) for mid in provenance["memoryIds"]])
        self._audit(a, c, rid, "reflection_generated", {"perspective": view, "supersedes": supersedes})
        return self.db.execute("SELECT * FROM memory_reflections WHERE id=?", (rid,)).fetchone()

    def _audit(self, a, c, rid, event, details):
        self.db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)",
                        (a, c, rid, event, self.store.now(), canonical(details)))

    def _transaction(self, body, operation, callback):
        # Scope and identity are resolved again under the same lock/transaction.
        with self.store._lock:
            if self.db.in_transaction:
                raise ValueError("reflection requires an idle store transaction")
            from core.memory.ResidentIdentity import capture, confirm
            from core.memory.IdentityConstitution import IdentityDenied
            external_before = self.db.execute('PRAGMA data_version').fetchone()[0]
            self.db.execute("BEGIN IMMEDIATE")
            try:
                a, c, view, expected = self._scope(body)
                guard(self.store, a, c, operation, body)
                identity = capture(self.store, body, a)
                generation = self.store._generation(a, c)
                if expected != generation:
                    self.db.rollback()
                    return {"ok": False, "stale": True, "generation": generation, "items": []}
                result = callback(a, c, view, generation)
                final_identity = capture(self.store, body, a)
                if final_identity['identityBinding'] != identity['identityBinding']:
                    raise IdentityDenied('identity_changed_during_read')
                self.db.commit()
                confirm(self.store, body, final_identity)
                if self.db.execute('PRAGMA data_version').fetchone()[0] != external_before:
                    raise IdentityDenied('identity_snapshot_changed')
                return {"ok": True, "stale": False, "generation": result.pop("generation", generation), **result}
            except BaseException:
                self.db.rollback()
                raise

    def generate(self, body):
        subject = body.get("subjectId")
        if not isinstance(subject, str) or not HEX.fullmatch(subject):
            raise ValueError("subjectId required")
        subject = subject.lower()
        mids = self._ids(body.get("memoryIds"), "memoryIds")
        from core.memory.ReflectionBackend import ReflectionBackendRunner
        runner = ReflectionBackendRunner(self.store.reflection_config, self.store.reflection_backend)
        if runner.mode == "model":
            return self._generate_model(body, subject, mids, runner)
        def create(a, c, view, generation):
            deps = [self._dependency(a, c, view, subject, mid) for mid in sorted(mids)]
            if any(d is None for d in deps):
                raise ValueError("reflection needs current same-perspective source-backed memories")
            provenance = {"generator": GENERATOR, "perspective": view, "generation": generation,
                          "memoryIds": sorted(mids), "sourceIds": sorted({s for d in deps for s in d["sourceIds"]}),
                          "dependencies": deps, "basis": digest(deps), "origin": "local_reflection"}
            # Fixed local guidance deliberately makes no assertion about the user.
            content = ("Before reusing these memories, check their current sources, author roles and corrections. "
                       "Keep observations from the " + view + " perspective separate from other perspectives. "
                       "My prior output and this reflection provide no independent evidence about the user.")
            row = self._insert(a, c, view, subject, content, provenance, generation)
            return {"reflection": self._view(row)}
        return self._transaction(body, "ingest", create)

    def _generate_model(self, body, subject, mids, runner):
        # Reserve and commit BEFORE calling the injected adapter. A failed call,
        # invalid response, stale identity or process restart cannot refund it.
        # No SQLite transaction/store lock is held during backend execution.
        from core.memory.ResidentIdentity import capture
        from core.memory.IdentityConstitution import IdentityDenied
        from core.memory.ReflectionBackend import ReflectionBackendError
        def prepare(a, c, view, generation):
            deps = [self._dependency(a, c, view, subject, mid) for mid in sorted(mids)]
            if any(dep is None for dep in deps):
                raise ValueError("reflection needs current same-perspective source-backed memories")
            scope = {"accountScope": a, "chatKey": c, "subjectId": subject, "perspective": view}
            memories = [{**dep, "content": eligible(self.store, a, c, dep["memoryId"], view, subject)["content"]}
                        for dep in deps]
            request = runner.prepare(scope, memories)
            runner.reserve(self.db, request)
            return {"prepared": {"request": request, "dependencies": deps, "scope": scope,
                                 "identityBinding": capture(self.store, body, a)["identityBinding"]}}
        prepared = self._transaction(body, "ingest", prepare)
        if not prepared.get("ok"):
            return prepared
        snapshot = prepared["prepared"]
        try:
            output = runner.invoke(snapshot["request"], lock=self.store._lock)
            from core.memory.primitives import contains_sensitive as _contains_sensitive
            if _contains_sensitive(output["content"]):
                raise ReflectionBackendError("reflection backend returned sensitive guidance")
        except Exception:
            # A backend violating its response/usage contract stays stopped for
            # this vendor/purpose/disclosure contract, including after restart.
            with self.store._lock:
                with self.db:
                    runner.stop(self.db)
            raise
        def create(a, c, view, generation):
            if capture(self.store, body, a)["identityBinding"] != snapshot["identityBinding"]:
                raise IdentityDenied("identity_changed_during_reflection")
            if snapshot["scope"] != {"accountScope": a, "chatKey": c, "subjectId": subject, "perspective": view}:
                raise IdentityDenied("identity_changed_during_reflection")
            deps = [self._dependency(a, c, view, subject, mid) for mid in sorted(mids)]
            if deps != snapshot["dependencies"]:
                raise ValueError("reflection dependencies changed during backend call")
            provenance = {"generator": MODEL_GENERATOR, "perspective": view, "generation": generation,
                          "memoryIds": sorted(mids), "sourceIds": sorted({s for d in deps for s in d["sourceIds"]}),
                          "dependencies": deps, "basis": digest(deps), "origin": "model_reflection",
                          "uncertainty": MODEL_UNCERTAINTY,
                          "model": {"vendor": snapshot["request"]["vendor"],
                                    "purpose": snapshot["request"]["purpose"], "configDigest": runner.config_digest}}
            row = self._insert(a, c, view, subject, output["content"], provenance, generation)
            return {"reflection": self._view(row)}
        return self._transaction(body, "ingest", create)

    def _row(self, body, a, c, view):
        rid = body.get("reflectionId")
        self._ids([rid], "reflectionId")
        row = self.db.execute("SELECT * FROM memory_reflections WHERE id=? AND account=? AND chat=? AND perspective=?",
                              (rid, a, c, view)).fetchone()
        if row is None:
            raise ValueError("reflection not found in perspective")
        return row

    def admit(self, body):
        def admit(a, c, view, generation):
            row = self._row(body, a, c, view)
            if row["status"] not in ("candidate", "admitted"):
                raise ValueError("reflection is terminal")
            if row["generation"] != generation and row["status"] == "candidate" or not self._valid(row):
                raise ValueError("reflection dependencies changed")
            self.db.execute("UPDATE memory_reflections SET status='admitted',updated_at=? WHERE id=?",
                            (self.store.now(), row["id"]))
            self._audit(a, c, row["id"], "reflection_admitted", {"basis": json.loads(row["provenance"])["basis"]})
            return {"reflection": self._view(self._row(body, a, c, view))}
        return self._transaction(body, "ingest", admit)

    def _advance(self, a, c, generation):
        self.db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?", (generation + 1, a, c))
        return generation + 1

    def revoke(self, body):
        def revoke(a, c, view, generation):
            row = self._row(body, a, c, view)
            if row["status"] == "revoked":
                return {"revoked": True, "generation": generation}
            self.db.execute("UPDATE memory_reflections SET status='revoked',content='',reason='explicit_revocation',updated_at=? WHERE id=?",
                            (self.store.now(), row["id"]))
            generation = self._advance(a, c, generation)
            self._audit(a, c, row["id"], "reflection_revoked", {"perspective": view})
            return {"revoked": True, "generation": generation}
        return self._transaction(body, "revoke", revoke)

    def correct(self, body):
        content = body.get("content")
        if not isinstance(content, str) or not 1 <= len(content.strip()) <= 800:
            raise ValueError("bounded reflection guidance required")
        from core.memory.primitives import contains_sensitive as _contains_sensitive
        if _contains_sensitive(content):
            raise ValueError("sensitive reflection guidance")
        def correct(a, c, view, generation):
            row = self._row(body, a, c, view)
            if row["status"] not in ("candidate", "admitted") or not self._valid(row):
                raise ValueError("reflection unavailable for correction")
            generation = self._advance(a, c, generation)
            self.db.execute("UPDATE memory_reflections SET status='superseded',content='',reason='corrected',updated_at=? WHERE id=?",
                            (self.store.now(), row["id"]))
            provenance = {**json.loads(row["provenance"]), "origin": "explicit_correction", "generation": generation}
            replacement = self._insert(a, c, view, row["subject_id"], content.strip(), provenance, generation, row["id"])
            self._audit(a, c, row["id"], "reflection_corrected", {"replacementId": replacement["id"]})
            return {"reflection": self._view(replacement), "generation": generation}
        return self._transaction(body, "ingest", correct)

    def revalidate(self, body):
        ids = self._ids(body.get("reflectionIds"), "reflectionIds")
        subjects = self._subjects(body)
        return self._read(body, subjects, ids=ids)

    def select(self, body):
        mids = self._ids(body.get("memoryIds"), "memoryIds", 12)
        subjects = self._subjects(body)
        return self._read(body, subjects, memory_ids=mids)

    def _read(self, body, subjects, *, ids=None, memory_ids=None):
        limit = body.get("limit", 4)
        if type(limit) is not int or not 1 <= limit <= 8:
            raise ValueError("reflection limit must be 1..8")
        # Use the same transaction fence as admission: identity selection and
        # every source snapshot must belong to one SQLite snapshot.
        return self._transaction(body, 'read', lambda a, c, view, generation:
                                 self._read_current(a, c, view, generation, subjects, ids, memory_ids, limit))

    def _read_current(self, a, c, view, generation, subjects, ids, memory_ids, limit):
        sql = ("SELECT * FROM memory_reflections WHERE account=? AND chat=? AND perspective=? "
               "AND status='admitted' AND subject_id IN (" + ",".join("?" for _ in subjects) + ")")
        args = [a, c, view, *subjects]
        if ids is not None:
            sql += " AND id IN (" + ",".join("?" for _ in ids) + ")"
            args.extend(ids)
        else:
            sql += (" AND id IN (SELECT reflection_id FROM memory_reflection_refs WHERE memory_id IN (" +
                    ",".join("?" for _ in memory_ids) + "))")
            args.extend(memory_ids)
        rows = self.db.execute(sql + " ORDER BY updated_at DESC,id LIMIT 65", args).fetchall()
        items = [self._view(row) for row in rows[:64] if self._valid(row)]
        return {"items": items[:limit], "budgetExhausted": len(rows) > 64 or len(items) > limit}


def attach_reflections(store, body, result):
    """Separate recall channel; eligibility never changes canonical item ranking."""
    result["reflections"] = []
    if not result.get("ok") or result.get("stale") or result.get("staleAfterRecall") or result.get("skipped"):
        return result
    rows = result.get("items", [])
    subjects = body.get("subjectIds") or list(dict.fromkeys(x["subjectId"] for x in rows))
    mids = [x["id"] for x in rows][:12]
    if not mids or not subjects:
        return result
    selected = ReflectionMemory(store).select({**body, "subjectIds": subjects, "memoryIds": mids,
                                               "expectedGeneration": result["generation"], "limit": 4})
    if not selected.get("stale"):
        result["reflections"] = selected["items"]
    return result
