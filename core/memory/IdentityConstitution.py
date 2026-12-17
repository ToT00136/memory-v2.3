"""Host-bound identity policy. No OS binding, prompt rules, or implicit migration.

The provider is trusted *code injected by the host*, never a request credential.
Namespaces isolate legacy facts, journals, requests and derived indexes in the
existing tables. A namespace digest is routing, not proof of human ownership.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import secrets
import sqlite3

HEX = re.compile(r"^[a-f0-9]{64}$")
CHAT = re.compile(r"^wechat:(?:group|private):[0-9]+$")
STATES = {"active", "frozen", "retired", "deleted"}
TRANSITIONS = {"active": {"frozen", "retired"}, "frozen": {"active", "retired"},
               "retired": {"deleted"}, "deleted": set()}
CONSTITUTION = {
    "version": 1,
    "identity": "host-defined core; evidence-derived growth cannot grant authority",
    "growth": "automatic evidence-based revision; no per-item approval",
    "freeze": "stop new growth; preserve correction, deletion and revocation",
    "inheritance": "explicit revocable reference; retain origin and executor",
    "authentication": "host trust root required; transport tokens are not owners",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


POLICY_DIGEST = digest(CONSTITUTION)


class IdentityDenied(ValueError):
    pass


@dataclass(frozen=True)
class TrustedPrincipal:
    subject_id: str
    account: str
    chat: str
    logical_id: str
    capabilities: frozenset[str]
    human_verified: bool = False


# Reserved schema artifacts distinguish a new legacy store from an unavailable
# management policy. These are observations of the current DB, not a guarantee
# that a backup with *all* identity metadata removed can be recognized.
IDENTITY_COLUMNS = {
    "identity_schema": {"version", "policy_digest", "store_id"},
    "identity_instances": {"account", "chat", "logical_id", "namespace", "state", "owner_id", "revision", "persona_digest", "identity_digest", "created_at"},
    "identity_executors": {"namespace", "executor_id", "revoked"},
    "identity_grants": {"grant_id", "origin_namespace", "recipient_namespace", "subject_id", "claim_id", "claim_version", "revoked"},
    "identity_audit": {"id", "namespace", "action", "revision", "actor_id", "at"},
}


def installed(db):
    """False only for an artifact-free store; damaged management fails closed."""
    try:
        pattern="lower(name) GLOB 'identity_*' OR lower(tbl_name) GLOB 'identity_*'"
        # TEMP objects can shadow the canonical policy/namespace tables. They
        # cannot establish or replace the main database's management policy.
        if db.execute("SELECT 1 FROM sqlite_temp_master WHERE "+pattern+" LIMIT 1").fetchone():
            raise IdentityDenied("identity_policy_unavailable")
        artifacts=db.execute("SELECT name,type FROM sqlite_master WHERE "+pattern).fetchall()
        if not artifacts:return False
        objects={name.lower():kind for name,kind in artifacts}
        if any(objects.get(name)!="table" for name in IDENTITY_COLUMNS):
            raise IdentityDenied("identity_policy_unavailable")
        for name,required in IDENTITY_COLUMNS.items():
            columns={str(row[1]).lower() for row in db.execute('PRAGMA table_info("'+name+'")')}
            if not required.issubset(columns):raise IdentityDenied("identity_policy_unavailable")
        rows=db.execute("SELECT version,policy_digest FROM identity_schema").fetchall()
        if len(rows)!=1 or rows[0][0]!=1 or rows[0][1]!=POLICY_DIGEST:
            raise IdentityDenied("identity_policy_unavailable")
        return True
    except sqlite3.DatabaseError as error:
        raise IdentityDenied("identity_policy_unavailable") from error


def migrate(store, *, synthetic=False):
    from core.memory.GrowthMemory import synthetic_target
    synthetic_target(store, synthetic)
    with store._lock:
        if store._db.in_transaction:
            raise ValueError("identity migration requires an idle connection")
        if installed(store._db):
            return {"ok": True, "schemaVersion": 1, "synthetic": True}
        store._db.executescript("""
        CREATE TABLE identity_schema(version INTEGER PRIMARY KEY CHECK(version=1),
          policy_digest TEXT NOT NULL,store_id TEXT NOT NULL);
        CREATE TABLE identity_instances(account TEXT NOT NULL,chat TEXT NOT NULL,
          logical_id TEXT NOT NULL,namespace TEXT NOT NULL UNIQUE,state TEXT NOT NULL,owner_id TEXT NOT NULL,
          revision INTEGER NOT NULL,persona_digest TEXT NOT NULL,identity_digest TEXT NOT NULL,
          created_at INTEGER NOT NULL,PRIMARY KEY(account,chat,logical_id));
        CREATE TABLE identity_executors(namespace TEXT NOT NULL REFERENCES identity_instances(namespace),
          executor_id TEXT NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(namespace,executor_id));
        CREATE TABLE identity_grants(grant_id TEXT PRIMARY KEY,origin_namespace TEXT NOT NULL,
          recipient_namespace TEXT NOT NULL,subject_id TEXT NOT NULL,claim_id TEXT NOT NULL,
          claim_version INTEGER NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(origin_namespace) REFERENCES identity_instances(namespace),
          FOREIGN KEY(recipient_namespace) REFERENCES identity_instances(namespace));
        CREATE TABLE identity_audit(id INTEGER PRIMARY KEY,namespace TEXT NOT NULL,
          action TEXT NOT NULL,revision INTEGER NOT NULL,actor_id TEXT NOT NULL,at INTEGER NOT NULL);
        """)
        store._db.execute("INSERT INTO identity_schema VALUES(1,?,?)", (POLICY_DIGEST, secrets.token_hex(32)))
        store._db.commit()
    return {"ok": True, "schemaVersion": 1, "synthetic": True,
            "hostTrustRootConfigured": False, "legacyRowsMapped": False}


class IdentityConstitution:
    def __init__(self, store):
        self.store, self.db = store, store._db
        if not installed(self.db):
            raise IdentityDenied("identity_schema_missing")

    @staticmethod
    def scope(body):
        a, c = body.get("accountScope"), body.get("chatKey")
        if not isinstance(a, str) or not HEX.fullmatch(a) or not isinstance(c, str) or not CHAT.fullmatch(c):
            raise ValueError("invalid identity scope")
        return a, c

    def principal(self, account, chat, action, logical=None):
        provider = getattr(self.store, "trusted_identity", None)
        if provider is None or not callable(getattr(provider, "resolve", None)):
            raise IdentityDenied("host_trust_root_required")
        # No request body, bearer, directory digest or claimed owner is forwarded.
        p = provider.resolve(account=account, chat=chat, action=action)
        if (type(p) is not TrustedPrincipal or p.account != account or p.chat != chat or
                not isinstance(p.subject_id, str) or not HEX.fullmatch(p.subject_id) or
                not isinstance(p.logical_id, str) or not HEX.fullmatch(p.logical_id) or
                type(p.capabilities) is not frozenset or action not in p.capabilities or
                (logical is not None and p.logical_id != logical)):
            raise IdentityDenied("trusted_identity_denied")
        if action != "memory.use" and p.human_verified is not True:
            raise IdentityDenied("verified_human_owner_required")
        return p

    def instance(self, account, chat, logical):
        row = self.db.execute("SELECT * FROM identity_instances WHERE account=? AND chat=? AND logical_id=?",
                              (account, chat, logical)).fetchone()
        if not row:
            raise IdentityDenied("instance_not_provisioned")
        return row

    def by_namespace(self, namespace, chat):
        return self.db.execute("SELECT * FROM identity_instances WHERE namespace=? AND chat=?", (namespace, chat)).fetchone()

    @staticmethod
    def owns(row,actor):
        if row["owner_id"]!=actor.subject_id:raise IdentityDenied("identity_owner_mismatch")

    def _audit(self, row, action, actor):
        self.db.execute("INSERT INTO identity_audit(namespace,action,revision,actor_id,at) VALUES(?,?,?,?,?)",
                        (row["namespace"], action, row["revision"], actor.subject_id, self.store.now()))

    def _invalidate(self, namespace, chat):
        # Existing cache clients already fence on generation. Never cache a grant
        # as evidence or let queued pre-freeze writes reappear after thaw.
        self.db.execute("INSERT OR IGNORE INTO scopes(account,chat) VALUES(?,?)", (namespace, chat))
        self.db.execute("UPDATE scopes SET generation=generation+1 WHERE account=? AND chat=?", (namespace, chat))
        self.db.execute("DELETE FROM requests WHERE account=? AND chat=?", (namespace, chat))
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='perspective_requests'").fetchone():
            self.db.execute("DELETE FROM perspective_requests WHERE account=? AND chat=?", (namespace,chat))
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_write_jobs'").fetchone():
            self.db.execute("UPDATE memory_write_jobs SET status='cancelled',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL WHERE account=? AND chat=? AND status IN ('pending','processing','retry_wait')", (namespace, chat))
        getattr(self.store, "_vector_cache", {}).clear()

    def provision(self, body):
        a, c = self.scope(body)
        actor = self.principal(a, c, "identity.manage")
        logical = body.get("logicalId")
        core = body.get("core")
        if (not isinstance(logical, str) or not HEX.fullmatch(logical) or not isinstance(core, dict) or
                set(core) != {"personaDigest", "identityDigest"} or
                any(not isinstance(v, str) or not HEX.fullmatch(v) for v in core.values())):
            raise ValueError("explicit core digests required")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                if self.db.execute("SELECT 1 FROM identity_instances WHERE account=? AND chat=? AND logical_id=?", (a,c,logical)).fetchone():
                    raise ValueError("identity already provisioned")
                store_id = self.db.execute("SELECT store_id FROM identity_schema").fetchone()[0]
                namespace = digest(["identity-namespace-v1", store_id, a, c, logical])
                self.db.execute("INSERT INTO identity_instances VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (a,c,logical,namespace,"active",actor.subject_id,1,core["personaDigest"],core["identityDigest"],self.store.now()))
                row = self.instance(a,c,logical)
                self._invalidate(namespace,c)
                self._audit(row,"provision",actor)
                self.db.commit()
                return {"ok":True,"logicalId":logical,"namespace":namespace,"state":"active","identityRevision":1}
            except Exception:
                self.db.rollback()
                raise

    def revise_core(self, body):
        return self._change(body, core=True)

    def transition(self, body):
        return self._change(body, core=False)

    def _change(self, body, *, core):
        a,c = self.scope(body)
        actor = self.principal(a,c,"identity.manage")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.instance(a,c,body.get("logicalId"))
                self.owns(row,actor)
                if type(body.get("expectedIdentityRevision")) is not int or body["expectedIdentityRevision"] != row["revision"]:
                    raise IdentityDenied("stale_identity_revision")
                if core:
                    data = body.get("core")
                    if row["state"] not in {"active","frozen"} or not isinstance(data,dict) or set(data)!={"personaDigest","identityDigest"} or any(not isinstance(v,str) or not HEX.fullmatch(v) for v in data.values()):
                        raise ValueError("invalid core revision")
                    self.db.execute("UPDATE identity_instances SET persona_digest=?,identity_digest=?,revision=revision+1 WHERE namespace=?",(data["personaDigest"],data["identityDigest"],row["namespace"]))
                    action="core_revision"
                else:
                    target=body.get("state")
                    if target not in TRANSITIONS[row["state"]]:
                        raise ValueError("invalid lifecycle transition")
                    self.db.execute("UPDATE identity_instances SET state=?,revision=revision+1 WHERE namespace=?",(target,row["namespace"]))
                    action=target
                    if target in {"retired","deleted"}:
                        recipients=[r[0] for r in self.db.execute("SELECT DISTINCT recipient_namespace FROM identity_grants WHERE origin_namespace=? AND revoked=0",(row["namespace"],))]
                        self.db.execute("UPDATE identity_grants SET revoked=1 WHERE origin_namespace=? OR recipient_namespace=?",(row["namespace"],row["namespace"]))
                        for ns in recipients:self._invalidate(ns,c)
                row=self.instance(a,c,row["logical_id"])
                self._invalidate(row["namespace"],c)
                if not core and target=="deleted":purge_instance(self.store,row["namespace"],c)
                self._audit(row,action,actor)
                self.db.commit()
                return {"ok":True,"state":row["state"],"identityRevision":row["revision"]}
            except Exception:
                self.db.rollback()
                raise

    def register_executor(self, body):
        a,c=self.scope(body)
        actor=self.principal(a,c,"identity.manage")
        executor=body.get("executorId")
        if not isinstance(executor,str) or not HEX.fullmatch(executor):raise ValueError("invalid executor")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row=self.instance(a,c,body.get("logicalId"))
                self.owns(row,actor)
                if row["state"]!="active":raise IdentityDenied("instance_not_active")
                # Revocation is terminal; retries do not resurrect an executor.
                prior=self.db.execute("SELECT revoked FROM identity_executors WHERE namespace=? AND executor_id=?",(row["namespace"],executor)).fetchone()
                if prior and prior[0]:raise IdentityDenied("executor_revoked")
                self.db.execute("INSERT OR IGNORE INTO identity_executors VALUES(?,?,0)",(row["namespace"],executor))
                self._audit(row,"register_executor",actor)
                self.db.commit()
                return {"ok":True}
            except Exception:self.db.rollback();raise

    def revoke_executor(self, body):
        a,c=self.scope(body);actor=self.principal(a,c,"identity.manage");executor=body.get("executorId")
        if not isinstance(executor,str) or not HEX.fullmatch(executor):raise ValueError("invalid executor")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row=self.instance(a,c,body.get("logicalId"))
                self.owns(row,actor)
                self.db.execute("INSERT INTO identity_executors(namespace,executor_id,revoked) VALUES(?,?,1) ON CONFLICT(namespace,executor_id) DO UPDATE SET revoked=1",(row["namespace"],executor))
                from core.memory.GrowthMemory import has_schema,sync_in_transaction
                degraded=not has_schema(self.db)
                self.db.execute("SAVEPOINT executor_optional_cleanup")
                try:
                    if not degraded:
                        self.db.execute("UPDATE growth_events SET revoked=1 WHERE account=? AND chat=? AND event_kind='execution' AND json_extract(metadata,'$.executorId')=?",(row["namespace"],c,executor))
                        degraded=bool(sync_in_transaction(self.store,row["namespace"],c).get("degraded"))
                    self.db.execute("RELEASE executor_optional_cleanup")
                except (sqlite3.DatabaseError,ValueError,TypeError):
                    self.db.execute("ROLLBACK TO executor_optional_cleanup");self.db.execute("RELEASE executor_optional_cleanup");degraded=True
                self._invalidate(row["namespace"],c);self._audit(row,"revoke_executor",actor)
                self.db.commit();return {"ok":True,"derivedDegraded":degraded}
            except Exception:self.db.rollback();raise

    def bind(self, body):
        a,c=self.scope(body)
        row=self.by_namespace(a,c)
        if row:
            p=self.principal(row["account"],c,"memory.use",row["logical_id"])
        else:
            managed=self.db.execute("SELECT 1 FROM identity_instances WHERE account=? AND chat=?",(a,c)).fetchone()
            if not managed:return dict(body)
            p=self.principal(a,c,"memory.use")
            row=self.instance(a,c,p.logical_id)
        self.owns(row,p)
        supplied=body.get("logicalId")
        if supplied is not None and supplied!=row["logical_id"]:raise IdentityDenied("instance_identity_mismatch")
        return {**body,"accountScope":row["namespace"],"logicalId":row["logical_id"]}

    def grant(self, body):
        """Transfer only live derived claim references, never ownership or raw text."""
        a,c=self.scope(body)
        actor=self.principal(a,c,"identity.inherit")
        source=self.instance(a,c,body.get("fromLogicalId"));target=self.instance(a,c,body.get("logicalId"))
        ids=body.get("claimIds")
        if source["namespace"]==target["namespace"] or not isinstance(ids,list) or not 1<=len(ids)<=12 or any(not isinstance(x,str) or not HEX.fullmatch(x) for x in ids):raise ValueError("invalid inheritance")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                source=self.instance(a,c,source["logical_id"]);target=self.instance(a,c,target["logical_id"])
                self.owns(source,actor);self.owns(target,actor)
                if source["state"]!="active" or target["state"]!="active":raise IdentityDenied("inheritance_requires_active_instances")
                from core.memory.GrowthMemory import GrowthMemory
                growth=GrowthMemory(self.store)
                diagnostic=growth.refresh(source["namespace"],c)
                if diagnostic.get("budgetExhausted") or diagnostic.get("degraded"):raise IdentityDenied("source_growth_unavailable")
                grants=[]
                for uid in dict.fromkeys(ids):
                    r=self.db.execute("SELECT * FROM growth_versions WHERE claim_id=? AND account=? AND chat=? ORDER BY version DESC LIMIT 1",(uid,source["namespace"],c)).fetchone()
                    if not r or r["state"] not in {"adopted","context_supported"} or not growth._view(r):raise ValueError("live source claim required")
                    expected=body.get("_referenceVersions",{}).get(uid)
                    if expected is not None and expected!=r["version"]:raise IdentityDenied("stale_import_reference")
                    if r["logical_id"] not in {"",source["logical_id"]}:raise IdentityDenied("origin_identity_mismatch")
                    # A grant is version-pinned. Corrected sources need a new,
                    # explicit transfer; imported references cannot chain grants.
                    gid=digest([source["namespace"],target["namespace"],uid,r["version"]])
                    prior=self.db.execute("SELECT revoked FROM identity_grants WHERE grant_id=?",(gid,)).fetchone()
                    if prior and prior[0]:raise IdentityDenied("grant_revoked")
                    self.db.execute("INSERT OR IGNORE INTO identity_grants VALUES(?,?,?,?,?,?,0)",(gid,source["namespace"],target["namespace"],r["subject_id"],uid,r["version"]))
                    grants.append(gid)
                self._invalidate(target["namespace"],c);self._audit(target,"inherit",actor)
                self.db.commit();return {"ok":True,"grantIds":grants}
            except Exception:self.db.rollback();raise

    def revoke_grant(self, body):
        a,c=self.scope(body);actor=self.principal(a,c,"identity.inherit")
        ids=body.get("grantIds")
        if not isinstance(ids,list) or not 1<=len(ids)<=12 or any(not isinstance(x,str) or not HEX.fullmatch(x) for x in ids):raise ValueError("invalid grant revocation")
        with self.store._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for uid in ids:
                    row=self.db.execute("SELECT g.*,i.account,i.chat FROM identity_grants g JOIN identity_instances i ON i.namespace=g.recipient_namespace WHERE grant_id=?",(uid,)).fetchone()
                    if not row or row["account"]!=a or row["chat"]!=c:raise IdentityDenied("grant_scope_mismatch")
                    self.owns(self.by_namespace(row["recipient_namespace"],c),actor)
                    self.db.execute("UPDATE identity_grants SET revoked=1 WHERE grant_id=?",(uid,))
                    self._invalidate(row["recipient_namespace"],c)
                    target=self.by_namespace(row["recipient_namespace"],c);self._audit(target,"revoke_grant",actor)
                self.db.commit();return {"ok":True}
            except Exception:self.db.rollback();raise

    def export_references(self, body):
        a,c=self.scope(body);actor=self.principal(a,c,"identity.inherit")
        with self.store._lock:
            row=self.instance(a,c,body.get("logicalId"))
            self.owns(row,actor)
            if row["state"] not in {"active","frozen"}:raise IdentityDenied("instance_not_readable")
            items=[{"id":r[0],"version":r[1]} for r in self.db.execute("SELECT v.claim_id,v.version FROM growth_versions v WHERE v.account=? AND v.chat=? AND v.state IN ('context_supported','adopted') AND v.version=(SELECT MAX(x.version) FROM growth_versions x WHERE x.claim_id=v.claim_id) ORDER BY v.claim_id LIMIT 13",(row["namespace"],c))]
            if len(items)>12:raise ValueError("explicit bounded export required")
            return {"format":"identity-references-v1","policyDigest":POLICY_DIGEST,
                    "storeId":self.db.execute("SELECT store_id FROM identity_schema").fetchone()[0],
                    "accountScope":a,"chatKey":c,"fromLogicalId":row["logical_id"],"references":items}

    def import_references(self, body):
        a,c=self.scope(body);actor=self.principal(a,c,"identity.inherit")
        archive=body.get("archive")
        required={"format","policyDigest","storeId","accountScope","chatKey","fromLogicalId","references"}
        if not isinstance(archive,dict) or set(archive)!=required or archive["format"]!="identity-references-v1" or archive["policyDigest"]!=POLICY_DIGEST or archive["accountScope"]!=a or archive["chatKey"]!=c or archive["storeId"]!=self.db.execute("SELECT store_id FROM identity_schema").fetchone()[0]:raise ValueError("untrusted or foreign archive")
        refs=archive["references"]
        if not isinstance(refs,list) or not 1<=len(refs)<=12 or any(not isinstance(x,dict) or set(x)!={"id","version"} or not isinstance(x["id"],str) or not HEX.fullmatch(x["id"]) or type(x["version"]) is not int or x["version"]<1 for x in refs):raise ValueError("invalid references")
        # grant rechecks current references under its write transaction.
        return self.grant({**body,"fromLogicalId":archive["fromLogicalId"],"claimIds":[r["id"] for r in refs],"_referenceVersions":{r["id"]:r["version"] for r in refs}})


def bind_body(store, body):
    if not installed(store._db):return dict(body)
    return IdentityConstitution(store).bind(body)


def resolve_account(store, account, chat):
    return bind_body(store,{"accountScope":account,"chatKey":chat})["accountScope"]


def state_for(store, account, chat):
    if not installed(store._db):return None
    return IdentityConstitution(store).by_namespace(account,chat)


def may_learn(store, account, chat):
    row=state_for(store,account,chat)
    return row is None or row["state"]=="active"


def guard(store, account, chat, operation, body=None):
    """Caller holds the store lock; write callers invoke inside BEGIN IMMEDIATE."""
    row=state_for(store,account,chat)
    if row is None:return
    if operation in {"forget","revoke"}:return
    if row["state"] in {"retired","deleted"}:raise IdentityDenied("instance_not_readable")
    if operation=="execution":
        if row["state"]!="active":raise IdentityDenied("instance_frozen")
        executor=(body or {}).get("execution",{}).get("executorId")
        if not store._db.execute("SELECT 1 FROM identity_executors WHERE namespace=? AND executor_id=? AND revoked=0",(account,executor)).fetchone():raise IdentityDenied("executor_origin_mismatch")
    if row["state"]=="frozen" and operation in {"remember","ingest","maintenance","enqueue"}:
        if operation!="remember":raise IdentityDenied("instance_frozen")
        items=(body or {}).get("items",[])
        if not items:raise IdentityDenied("frozen_correction_required")
        for item in items:
            target=store._db.execute("SELECT subject_id FROM memories WHERE id=? AND account=? AND chat=? AND perspective=? AND active=1",(item.get("supersedes"),account,chat,store._perspective(body))).fetchone()
            if not target or item.get("subjectId","").lower()!=target[0]:raise IdentityDenied("frozen_correction_required")


def inherited_views(growth, account, chat, subjects, logical):
    if not installed(growth.db):return []
    target=state_for(growth.store,account,chat)
    if target is None or target["logical_id"]!=logical or target["state"] not in {"active","frozen"}:return []
    rows=growth.db.execute("SELECT g.*,i.chat AS origin_chat,i.state AS origin_state,i.logical_id AS origin_logical FROM identity_grants g JOIN identity_instances i ON i.namespace=g.origin_namespace WHERE recipient_namespace=? AND revoked=0 AND subject_id IN ("+",".join("?" for _ in subjects)+")",(account,*subjects)).fetchall()
    views=[]
    for grant in rows:
        if grant["origin_chat"]!=chat or grant["origin_state"] not in {"active","frozen"}:continue
        # Refresh only invalidates live dependencies while a source is frozen.
        diagnostic=growth.refresh(grant["origin_namespace"],chat,[grant["subject_id"]])
        if diagnostic.get("budgetExhausted") or diagnostic.get("degraded"):continue
        r=growth.db.execute("SELECT * FROM growth_versions WHERE claim_id=? AND account=? AND chat=? ORDER BY version DESC LIMIT 1",(grant["claim_id"],grant["origin_namespace"],chat)).fetchone()
        if not r or r["version"]!=grant["claim_version"] or r["state"] not in {"adopted","context_supported"}:continue
        view=growth._view(r)
        if view:
            views.append({**view,"id":grant["grant_id"],"logicalId":logical,"originClaimId":r["claim_id"],"originLogicalId":grant["origin_logical"],"inherited":True,"contextKey":r["context_key"],"content":"先前实例的经验参考，并非本实例亲历："+view["content"]})
    return views

def logical_for(store, account, chat):
    row=state_for(store,account,chat)
    return row["logical_id"] if row else hashlib.sha256((account+'\0assistant').encode()).hexdigest()

def physical_account(store, account, chat):
    row=state_for(store,account,chat)
    return row["account"] if row else account

def dependency_revision(store, account, chat):
    if not installed(store._db):return []
    return [tuple(r) for r in store._db.execute("SELECT g.grant_id,g.revoked,g.claim_version,i.state,i.revision,COALESCE(s.generation,0),(SELECT MAX(v.version) FROM growth_versions v WHERE v.claim_id=g.claim_id) FROM identity_grants g JOIN identity_instances i ON i.namespace=g.origin_namespace LEFT JOIN scopes s ON s.account=i.namespace AND s.chat=i.chat WHERE g.recipient_namespace=? AND i.chat=? ORDER BY g.grant_id",(account,chat))]

def read_guard(method):
    from functools import wraps
    @wraps(method)
    def call(store, body, *args, **kwargs):
        with store._lock:
            inherited_transaction = store._db.in_transaction
            proof_read=method.__name__=='recall' or method.__name__=='working_set' and body.get('coverageMode') is not None
            if proof_read:
                from core.memory.ResidentIdentity import capture,bind_result
                start=capture(store,body)
            a,c=store._scope(body);guard(store,a,c,"read",body)
            if proof_read and a!=start['namespace']:raise IdentityDenied('identity_changed_during_read')
            try:
                result=method(store,body,*args,**kwargs)
                if method.__name__=='recall':return bind_result(store,body,result,expected=start['identityBinding'])
                if proof_read and (result.get('coverage') or {}).get('identityBinding') not in {None,start['identityBinding']}:raise IdentityDenied('identity_changed_during_read')
                return result
            except Exception:
                if not inherited_transaction and store._db.in_transaction:
                    store._db.rollback()
                raise
    return call

def purge_instance(store, namespace, chat):
    db=store._db
    from core.memory.SourceRevocation import _invalidate, _table
    rows=db.execute("SELECT id,rowid FROM memories WHERE account=? AND chat=?",(namespace,chat)).fetchall()
    _invalidate(store,namespace,chat,[r[0] for r in rows])
    if getattr(store,"_has_fts",False):
        db.execute("SAVEPOINT identity_fts")
        try:
            for row in rows:db.execute("DELETE FROM memory_fts WHERE rowid=?",(row[1],))
            db.execute("RELEASE identity_fts")
        except sqlite3.DatabaseError:
            db.execute("ROLLBACK TO identity_fts");db.execute("RELEASE identity_fts");store._has_fts=False
    db.execute("DELETE FROM sources WHERE account=? AND chat=?",(namespace,chat))
    db.execute("DELETE FROM memories WHERE account=? AND chat=?",(namespace,chat))
    db.execute("DELETE FROM source_records WHERE account=? AND chat=?",(namespace,chat))
    db.execute("DELETE FROM episodes WHERE account=? AND chat=?",(namespace,chat))
    if _table(db,"growth_events"):db.execute("UPDATE growth_events SET revoked=1 WHERE account=? AND chat=?",(namespace,chat))
