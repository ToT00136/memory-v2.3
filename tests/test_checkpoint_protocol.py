"""Test-only checkpoint protocol using synthetic actors and temporary SQLite.

The adapter boundary models trusted host input; Python objects and direct database
access are not a security boundary and do not authenticate a real host.
"""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from types import MappingProxyType


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def authorize(scope, host_scope, principal, owner, action, frozen=False, supplied=None):
    if scope != host_scope or owner is None or principal != owner:
        return False
    if action == "inherit":
        return False
    if action == "revise_core" and frozen:
        return False
    return action in {"settle", "correct", "delete", "forget", "revoke", "revise_core"}


class Host:
    """Synthetic, fixture-provisioned adapter, not a real authentication mechanism."""
    def __init__(self, scope, principal="owner", owner="owner", frozen=False):
        self.scope, self.principal, self.owner, self.frozen = scope, principal, owner, frozen


def covered(window, receipt, now):
    if now - window["last_input"] < 1800 or window["pending"] is not False or window["complete"] is not True:
        return False
    if not receipt:
        return False
    if any(not window[k] or receipt.get(k) != window[k] for k in ("scope", "window", "turn", "batch")):
        return False
    parts = receipt.get("parts")
    if not isinstance(parts, dict):
        return False
    if receipt.get("silent") is True:
        return not window["parts"] and not parts and receipt.get("disposition") == "explicit_silent"
    if not window["parts"] or set(parts) != set(window["parts"]):
        return False
    if len(window["parts"]) != len(set(window["parts"])):
        return False
    messages, deliveries = [], []
    for part in window["parts"]:
        row = parts[part]
        if not isinstance(row, dict) or row.get("status") != "confirmed":
            return False
        if not row.get("message") or not row.get("delivery"):
            return False
        messages.append(row["message"])
        deliveries.append(row["delivery"])
    return len(set(messages)) == len(messages) and len(set(deliveries)) == len(deliveries)


# Synthetic test policy only; no production retention value is implied.
TEST_POLICIES = MappingProxyType({"policy-1": 100})

TRIGGERS = {
    "witness_insert_epoch": """CREATE TRIGGER witness_insert_epoch AFTER INSERT ON witness
        BEGIN INSERT INTO epoch(scope,value,generation) VALUES(NEW.scope,1,0)
        ON CONFLICT(scope) DO UPDATE SET value=value+1; END""",
    "witness_update_epoch": """CREATE TRIGGER witness_update_epoch AFTER UPDATE ON witness
        BEGIN INSERT INTO epoch(scope,value,generation) VALUES(NEW.scope,1,0)
        ON CONFLICT(scope) DO UPDATE SET value=value+1; END""",
    "witness_delete_epoch": """CREATE TRIGGER witness_delete_epoch AFTER DELETE ON witness
        BEGIN INSERT INTO epoch(scope,value,generation) VALUES(OLD.scope,1,0)
        ON CONFLICT(scope) DO UPDATE SET value=value+1; END""",
    "witness_no_scope_move": """CREATE TRIGGER witness_no_scope_move BEFORE UPDATE OF scope ON witness
        WHEN OLD.scope <> NEW.scope BEGIN SELECT RAISE(ABORT,'scope_move_denied'); END""",
}


class Protocol:
    """Single tested settlement entry; storage and host are synthetic."""
    def __init__(self, path, trusted_host):
        self.host = trusted_host
        self.db = sqlite3.connect(path, isolation_level=None, timeout=3)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS epoch(scope TEXT PRIMARY KEY, value INTEGER NOT NULL, generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS witness(scope TEXT, fact TEXT, version INTEGER, source TEXT,
          source_version INTEGER, active INTEGER, PRIMARY KEY(scope,fact,source));
        CREATE TABLE IF NOT EXISTS leases(k TEXT PRIMARY KEY, owner TEXT, until_time INTEGER, token INTEGER);
        CREATE TABLE IF NOT EXISTS manifests(k TEXT PRIMARY KEY, scope TEXT, body TEXT,
          epoch INTEGER, created INTEGER, rid TEXT, policy TEXT, expires_at INTEGER);
        CREATE TABLE IF NOT EXISTS reverse_refs(k TEXT, scope TEXT, fact TEXT, version INTEGER,
          source TEXT, source_version INTEGER, PRIMARY KEY(k,fact,source));
        CREATE TABLE IF NOT EXISTS receipts(rid TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS deliveries(rid TEXT, part TEXT, delivery TEXT UNIQUE,
          message TEXT UNIQUE, status TEXT, PRIMARY KEY(rid,part));
        """)
        # An explicit marker prevents a reopen from silently repairing missing
        # triggers, even when all witnesses have been removed.
        if not self.db.execute("SELECT 1 FROM metadata WHERE k='fences_initialized'").fetchone():
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for sql in TRIGGERS.values():
                    self.db.execute(sql)
                self.db.execute("INSERT INTO metadata VALUES('fences_initialized','1')")
                self.db.execute("INSERT INTO metadata VALUES('restore_state','normal')")
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
    def close(self):
        self.db.close()

    def check_fences(self):
        rows = dict(self.db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'").fetchall())
        if any(rows.get(name) != sql for name, sql in TRIGGERS.items()):
            raise ValueError("mutation_fence_missing")

    def restore_quarantined(self):
        row = self.db.execute("SELECT v FROM metadata WHERE k='restore_state'").fetchone()
        return row != ("normal",)

    def quarantine_restore(self, actor, scope):
        # The trusted fixture supplies an explicit restore signal. Nothing here
        # detects restored databases or old backups automatically.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, scope, "settle")
            self.check_fences()
            self.db.execute("INSERT INTO metadata VALUES('restore_state','quarantined') "
                            "ON CONFLICT(k) DO UPDATE SET v='quarantined'")
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
    def require(self, actor, scope, action):
        if actor is not self.host or not authorize(scope, actor.scope, actor.principal, actor.owner, action, actor.frozen):
            raise ValueError("unauthorized_or_unsupported")

    def mutate(self, actor, scope, fact, version, source, source_version, active, action="correct"):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, scope, action)
            self.check_fences()
            self.db.execute("""INSERT INTO witness VALUES(?,?,?,?,?,?)
                ON CONFLICT(scope,fact,source) DO UPDATE SET
                version=excluded.version,source_version=excluded.source_version,active=excluded.active""",
                (scope, fact, version, source, source_version, int(active)))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def current_epoch(self, scope):
        row = self.db.execute("SELECT value FROM epoch WHERE scope=?", (scope,)).fetchone()
        return row[0] if row else 0

    def claim(self, actor, scope, key, worker, now, until):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, scope, "settle")
            self.check_fences()
            old = self.db.execute("SELECT owner,until_time,token FROM leases WHERE k=?", (key,)).fetchone()
            if old and old[1] > now:
                self.db.execute("ROLLBACK")
                return False
            token = old[2] + 1 if old else 1
            self.db.execute("INSERT OR REPLACE INTO leases VALUES(?,?,?,?)", (key, worker, until, token))
            self.db.execute("COMMIT")
            return token
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    @staticmethod
    def key(scope, window, refs, policy):
        return digest([scope, window, sorted(refs), policy])

    @staticmethod
    def receipt_id(window):
        return digest([window["scope"], window["window"], window["turn"], window["batch"]])

    def import_receipt(self, actor, window, receipt, ack, fail_before_commit=False, crash_after_commit=False):
        """Simulate trusted host import, commit first, then external acknowledgment."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, window["scope"], "settle")
            self.check_fences()
            if any(not window[k] or receipt.get(k) != window[k] for k in ("scope", "window", "turn", "batch")):
                raise ValueError("receipt_binding_invalid")
            rid = self.receipt_id(window)
            body = json.dumps({"window": window, "silent": receipt.get("silent", False),
                               "disposition": receipt.get("disposition"), "parts": receipt.get("parts", {})}, sort_keys=True)
            old = self.db.execute("SELECT body FROM receipts WHERE rid=?", (rid,)).fetchone()
            if old and old[0] != body:
                raise ValueError("receipt_collision")
            if not old:
                self.db.execute("INSERT INTO receipts VALUES(?,?)", (rid, body))
            for part, data in receipt.get("parts", {}).items():
                if not all(data.get(k) for k in ("delivery", "message", "status")):
                    raise ValueError("receipt_part_invalid")
                existing = self.db.execute("SELECT delivery,message,status FROM deliveries WHERE rid=? AND part=?", (rid, part)).fetchone()
                values = (data["delivery"], data["message"], data["status"])
                if existing and existing != values:
                    raise ValueError("receipt_collision")
                if not existing:
                    self.db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?)", (rid, part, *values))
            if fail_before_commit:
                raise ValueError("injected_before_commit")
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        if crash_after_commit:
            raise RuntimeError("simulated_crash_after_import_commit")
        ack.append(rid)
        return rid

    def update_window(self, actor, window):
        """Synthetic host changes current pending/complete state for an existing ID."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, window["scope"], "settle")
            self.check_fences()
            rid = self.receipt_id(window)
            row = self.db.execute("SELECT body FROM receipts WHERE rid=?", (rid,)).fetchone()
            if not row:
                raise ValueError("window_unknown")
            body = json.loads(row[0])
            body["window"] = window
            self.db.execute("UPDATE receipts SET body=? WHERE rid=?", (json.dumps(body, sort_keys=True), rid))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
    def receipt(self, window):
        rid = self.receipt_id(window)
        row = self.db.execute("SELECT body FROM receipts WHERE rid=?", (rid,)).fetchone()
        if not row:
            return None
        raw = json.loads(row[0])
        parts = {part: {"delivery": delivery, "message": message, "status": status}
                 for part, delivery, message, status in self.db.execute(
                     "SELECT part,delivery,message,status FROM deliveries WHERE rid=?", (rid,))}
        if parts != raw["parts"]:
            return None
        return {**raw["window"], "admitted_window": raw["window"], "silent": raw["silent"], "disposition": raw["disposition"], "parts": parts}

    def validity_in_transaction(self, key, scope):
        if self.restore_quarantined():
            return False
        row = self.db.execute("SELECT scope,epoch FROM manifests WHERE k=?", (key,)).fetchone()
        if not row or row[0] != scope:
            return False
        refs = self.db.execute("SELECT fact,version,source,source_version FROM reverse_refs WHERE k=? AND scope=?", (key, scope)).fetchall()
        return bool(refs) and self.current_epoch(scope) == row[1] and all(
            self.db.execute("SELECT version,source_version,active FROM witness WHERE scope=? AND fact=? AND source=?",
                (scope, fact, source)).fetchone() == (version, source_version, 1)
            for fact, version, source, source_version in refs)

    def settle(self, actor, key, scope, window, refs, policy, expected_epoch, worker,
               now, lease_token=1, before_commit=None):
        refs = sorted(set(tuple(ref) for ref in refs))
        body = json.dumps(refs, separators=(",", ":"))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.require(actor, scope, "settle")
            self.check_fences()
            if self.restore_quarantined():
                raise ValueError("restore_quarantine")
            persisted = self.receipt(window)
            if (window["scope"] != scope or not persisted or
                    persisted["admitted_window"] != window or not covered(window, persisted, now)):
                raise ValueError("coverage_incomplete")
            existing = self.db.execute("SELECT scope,body,created,rid,policy,expires_at FROM manifests WHERE k=?", (key,)).fetchone()
            if existing:
                if now < existing[2] or now > existing[5]:
                    raise ValueError("replay_expired")
                if (existing[0] != scope or existing[1] != body or
                        existing[3] != self.receipt_id(window) or existing[4] != policy):
                    raise ValueError("key_collision")
                if key != self.key(scope, window["window"], refs, policy):
                    raise ValueError("incorrect_key")
                result = {"committed": True, "valid": self.validity_in_transaction(key, scope), "receipt": "existing"}
                self.db.execute("COMMIT")
                return result
            if key != self.key(scope, window["window"], refs, policy):
                raise ValueError("incorrect_key")
            if policy not in TEST_POLICIES:
                raise ValueError("unknown_policy")
            lease = self.db.execute("SELECT owner,until_time,token FROM leases WHERE k=?", (key,)).fetchone()
            if not lease or lease[0] != worker or lease[1] <= now or lease[2] != lease_token:
                raise ValueError("lease_expired")
            if self.current_epoch(scope) != expected_epoch or not refs:
                raise ValueError("stale_epoch_or_empty")
            for fact, version, source, source_version in refs:
                row = self.db.execute("SELECT version,source_version,active FROM witness WHERE scope=? AND fact=? AND source=?",
                                      (scope, fact, source)).fetchone()
                if row != (version, source_version, 1):
                    raise ValueError("invalid_witness")
            if before_commit:
                before_commit()
            self.db.execute("INSERT INTO manifests VALUES(?,?,?,?,?,?,?,?)", (key, scope, body, expected_epoch, now, self.receipt_id(window), policy, now + TEST_POLICIES[policy]))
            self.db.executemany("INSERT INTO reverse_refs VALUES(?,?,?,?,?,?)",
                                [(key, scope, fact, version, source, source_version) for fact, version, source, source_version in refs])
            self.db.execute("COMMIT")
            return {"committed": True, "valid": True, "receipt": "committed"}
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def state(self, actor, key, scope):
        self.db.execute("BEGIN")
        try:
            self.require(actor, scope, "settle")
            self.check_fences()
            row = self.db.execute("SELECT scope FROM manifests WHERE k=?", (key,)).fetchone()
            if not row or row[0] != scope:
                return {"committed": False, "valid": False}
            if self.restore_quarantined():
                return {"committed": True, "valid": False, "reason": "restore_quarantine"}
            return {"committed": True, "valid": self.validity_in_transaction(key, scope)}
        finally:
            self.db.execute("COMMIT")


class CheckpointProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "synthetic.sqlite")
        self.scope = json.dumps(["account-A", "chat-A", "member-A"])
        self.host = Host(self.scope)
        self.p = Protocol(self.path, self.host)
        self.refs = [("fact-1", 1, "witness-1", 1)]
        self.p.mutate(self.host, self.scope, *self.refs[0], True)
        self.epoch = self.p.current_epoch(self.scope)
        self.key = self.p.key(self.scope, ["input-1", "input-2"], self.refs, "policy-1")
        self.assertEqual(self.p.claim(self.host, self.scope, self.key, "worker-1", 10, 4000), 1)
        self.window = {"scope": self.scope, "window": ["input-1", "input-2"],
                       "turn": "turn-1", "batch": "batch-1", "parts": ["part-1"],
                       "last_input": 0, "pending": False, "complete": True}
        self.receipt = {**self.window, "parts": {"part-1": {"delivery": "delivery-1", "message": "message-1", "status": "confirmed"}}}
        self.acks = []
        self.p.import_receipt(self.host, self.window, self.receipt, self.acks)

    def tearDown(self):
        self.p.close()
        self.tmp.cleanup()

    def commit(self, **kwargs):
        args = {"actor": self.host, "key": self.key, "scope": self.scope, "window": self.window,
                "refs": self.refs, "policy": "policy-1", "expected_epoch": self.epoch,
                "worker": "worker-1", "now": 1800}
        args.update(kwargs)
        return self.p.settle(**args)

    def reopen(self):
        self.p.close()
        self.p = Protocol(self.path, self.host)

    def test_reference_only_persist_and_replay_after_restart(self):
        self.assertEqual(self.commit(), {"committed": True, "valid": True, "receipt": "committed"})
        self.assertEqual(json.loads(self.p.db.execute("SELECT body FROM manifests").fetchone()[0]),
                         [["fact-1", 1, "witness-1", 1]])
        self.reopen()
        self.assertEqual(self.commit(), {"committed": True, "valid": True, "receipt": "existing"})
        self.assertEqual(self.p.state(self.host, self.key, self.scope), {"committed": True, "valid": True})
        self.assertEqual(self.p.db.execute("SELECT count(*) FROM manifests").fetchone()[0], 1)

    def test_ack_only_after_commit_and_retry_of_crash_before_ack(self):
        window = dict(self.window, turn="turn-2")
        receipt = {**window, "parts": {"part-1": {"delivery":"delivery-2","message":"message-2","status":"confirmed"}}}
        ack = []
        with self.assertRaisesRegex(ValueError, "injected_before_commit"):
            self.p.import_receipt(self.host, window, receipt, ack, fail_before_commit=True)
        self.assertEqual(ack, [])
        self.assertIsNone(self.p.receipt(window))
        with self.assertRaisesRegex(RuntimeError, "simulated_crash"):
            self.p.import_receipt(self.host, window, receipt, ack, crash_after_commit=True)
        self.assertEqual(ack, [])
        self.reopen()
        self.assertIsNotNone(self.p.receipt(window))
        self.p.import_receipt(self.host, window, receipt, ack)
        self.assertEqual(len(ack), 1)
        self.assertEqual(self.p.db.execute("SELECT count(*) FROM receipts").fetchone()[0], 2)
        acknowledgments = []
        def import_once(crash_after_commit=False):
            result = self.commit()
            if crash_after_commit:
                raise RuntimeError("simulated crash after SQLite commit")
            acknowledgments.append(result)
        with self.assertRaisesRegex(RuntimeError, "simulated crash"):
            import_once(True)
        self.assertEqual(acknowledgments, [])
        self.reopen()
        import_once()
        self.assertEqual(acknowledgments, [{"committed": True, "valid": True, "receipt": "existing"}])

    def test_revoke_during_calculation_or_correct_before_commit(self):
        for kind in ("revoke", "correct", "conflict"):
            with self.subTest(kind=kind):
                before = self.p.current_epoch(self.scope)
                if kind == "revoke":
                    self.p.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
                elif kind == "correct":
                    self.p.mutate(self.host, self.scope, "fact-1", 2, "witness-1", 1, True)
                else:
                    self.p.mutate(self.host, self.scope, "conflict", 1, "witness-2", 1, True)
                self.assertGreater(self.p.current_epoch(self.scope), before)
                self.assertEqual(self.p.db.execute("SELECT generation FROM epoch WHERE scope=?", (self.scope,)).fetchone(), (0,))
                with self.assertRaisesRegex(ValueError, "stale_epoch"):
                    self.commit()
                self.assertFalse(self.p.state(self.host, self.key, self.scope)["committed"])

    def test_exact_witness_revoked_even_if_another_remains(self):
        self.p.mutate(self.host, self.scope, "fact-1", 1, "witness-2", 1, True)
        self.epoch = self.p.current_epoch(self.scope)
        self.assertTrue(self.commit()["valid"])
        self.p.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
        self.assertEqual(self.p.state(self.host, self.key, self.scope), {"committed": True, "valid": False})
        self.assertEqual(self.p.db.execute("SELECT active FROM witness WHERE source='witness-2'").fetchone(), (1,))
        self.reopen()
        self.assertFalse(self.p.state(self.host, self.key, self.scope)["valid"])

    def test_expired_worker_and_new_lease(self):
        self.assertEqual(self.p.claim(self.host, self.scope, self.key, "worker-2", 4000, 4010), 2)
        with self.assertRaisesRegex(ValueError, "lease_expired"):
            self.commit(now=4001)
        self.assertTrue(self.commit(now=4001, worker="worker-2", lease_token=2)["valid"])

    def test_same_worker_reclaim_fences_old_token(self):
        self.assertEqual(self.p.claim(self.host, self.scope, self.key, "worker-1", 4000, 5000), 2)
        with self.assertRaisesRegex(ValueError, "lease_expired"):
            self.commit(now=4001, lease_token=1)
        self.assertTrue(self.commit(now=4001, lease_token=2)["valid"])

    def test_source_version_changes_key_and_invalidates_old_witness(self):
        changed = [("fact-1", 1, "witness-1", 2)]
        self.assertNotEqual(self.key, self.p.key(self.scope, self.window["window"], changed, "policy-1"))
        self.p.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 2, True)
        with self.assertRaisesRegex(ValueError, "stale_epoch"):
            self.commit()

    def test_collision_and_retention_reject_without_overwriting(self):
        self.commit()
        with self.assertRaisesRegex(ValueError, "key_collision"):
            self.commit(refs=[("different", 1, "s", 1)], now=1801)
        with self.assertRaisesRegex(ValueError, "replay_expired"):
            self.commit(now=1901)
        self.assertEqual(self.p.db.execute("SELECT count(*) FROM manifests").fetchone()[0], 1)

    def test_keys_include_scope_window_versions_and_policy(self):
        for scope, window, refs, policy in [
            (json.dumps(["account-B","chat-A","member-A"]), self.window["window"], self.refs, "policy-1"),
            (json.dumps(["account-A","chat-B","member-A"]), self.window["window"], self.refs, "policy-1"),
            (json.dumps(["account-A","chat-A","member-B"]), self.window["window"], self.refs, "policy-1"),
            (self.scope, ["input-1", "input-3"], self.refs, "policy-1"),
            (self.scope, self.window["window"], [("fact-1",2,"witness-1",1)], "policy-1"),
            (self.scope, self.window["window"], [("fact-1",1,"witness-2",1)], "policy-1"),
            (self.scope, self.window["window"], self.refs, "policy-2")]:
            self.assertNotEqual(self.key, self.p.key(scope, window, refs, policy))

    def test_coverage_is_required_before_any_commit_or_import_ack(self):
        window = dict(self.window, turn="turn-unconfirmed")
        receipt = {**window, "parts": {"part-1":{"delivery":"d-unconfirmed","message":"m-unconfirmed","status":"accepted"}}}
        self.p.import_receipt(self.host, window, receipt, [])
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit(window=window)
        self.assertFalse(self.p.state(self.host, self.key, self.scope)["committed"])
        self.assertTrue(self.commit()["valid"])

    def test_writer_cannot_change_source_between_validation_and_commit(self):
        other = Protocol(self.path, self.host)
        other.db.execute("PRAGMA busy_timeout=0")
        def attempted_race():
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                other.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
        try:
            self.assertTrue(self.commit(before_commit=attempted_race)["valid"])
            other.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
            self.assertFalse(self.p.state(self.host, self.key, self.scope)["valid"])
        finally:
            other.close()

    def test_untrusted_restore_is_quarantined_not_claimed_detectable(self):
        self.commit()
        self.assertTrue(self.p.state(self.host, self.key, self.scope)["valid"])
        self.p.quarantine_restore(self.host, self.scope)
        self.assertEqual(self.p.state(self.host, self.key, self.scope)["reason"], "restore_quarantine")

    def test_expired_receipt_cannot_be_revived_by_caller_retention(self):
        self.commit()
        with self.assertRaisesRegex(ValueError, "replay_expired"):
            self.commit(now=1901)
        with self.assertRaises(TypeError):
            self.commit(now=1901, retention=100000)
        self.reopen()
        with self.assertRaisesRegex(ValueError, "replay_expired"):
            self.commit(now=1901)

    def test_explicit_restore_quarantine_blocks_direct_settle_after_restart(self):
        self.commit()
        self.p.quarantine_restore(self.host, self.scope)
        with self.assertRaisesRegex(ValueError, "restore_quarantine"):
            self.commit()
        self.assertEqual(self.p.state(self.host, self.key, self.scope),
                         {"committed": True, "valid": False, "reason": "restore_quarantine"})
        self.reopen()
        with self.assertRaisesRegex(ValueError, "restore_quarantine"):
            self.commit()
        self.assertFalse(self.p.validity_in_transaction(self.key, self.scope))
        self.assertEqual(self.p.state(self.host, self.key, self.scope)["reason"], "restore_quarantine")

    def test_restore_signal_is_authorized_and_shared_across_connections(self):
        self.commit()
        other = Protocol(self.path, self.host)
        try:
            with self.assertRaisesRegex(ValueError, "unauthorized"):
                self.p.quarantine_restore(Host(self.scope), self.scope)
            self.assertTrue(self.p.state(self.host, self.key, self.scope)["valid"])
            other.quarantine_restore(self.host, self.scope)
            with self.assertRaisesRegex(ValueError, "restore_quarantine"):
                self.commit()
            self.assertFalse(self.p.state(self.host, self.key, self.scope)["valid"])
        finally:
            other.close()
    def test_missing_restore_state_fails_closed(self):
        self.commit()
        self.p.db.execute("DELETE FROM metadata WHERE k='restore_state'")
        with self.assertRaisesRegex(ValueError, "restore_quarantine"):
            self.commit()
        self.assertFalse(self.p.state(self.host, self.key, self.scope)["valid"])
    def test_revoke_before_commit_in_another_connection_fails(self):
        other = Protocol(self.path, self.host)
        try:
            other.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
            with self.assertRaisesRegex(ValueError, "stale_epoch"):
                self.commit()
            self.assertFalse(self.p.state(self.host, self.key, self.scope)["committed"])
        finally:
            other.close()

    def test_existing_receipt_rejects_changed_policy_and_input_window(self):
        self.commit()
        with self.assertRaisesRegex(ValueError, "key_collision"):
            self.commit(policy="other-policy")
        other = dict(self.window, turn="different-turn")
        receipt = {**other, "parts": {"part-1": {
            "delivery":"different-delivery", "message":"different-message", "status":"confirmed"}}}
        self.p.import_receipt(self.host, other, receipt, [])
        with self.assertRaisesRegex(ValueError, "key_collision"):
            self.commit(window=other)
    def test_replay_after_revoke_is_historical_and_not_consumable(self):
        self.commit()
        self.p.mutate(self.host, self.scope, "fact-1", 1, "witness-1", 1, False, "revoke")
        replay = self.commit()
        self.assertEqual(replay, {"committed": True, "valid": False, "receipt": "existing"})
        self.assertFalse(replay["valid"])

    def test_trigger_captures_raw_updates_and_fails_closed_if_missing(self):
        before = self.p.current_epoch(self.scope)
        self.p.db.execute("UPDATE witness SET version=version+1 WHERE scope=?", (self.scope,))
        self.assertGreater(self.p.current_epoch(self.scope), before)
        with self.assertRaisesRegex(ValueError, "stale_epoch"):
            self.commit()
        self.p.db.execute("DROP TRIGGER witness_update_epoch")
        with self.assertRaisesRegex(ValueError, "mutation_fence_missing"):
            self.commit()
        self.reopen()
        with self.assertRaisesRegex(ValueError, "mutation_fence_missing"):
            self.commit()

    def test_untrusted_actor_cannot_import_mutate_or_commit(self):
        forged = Host(self.scope)
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.import_receipt(forged, self.window, self.receipt, [])
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.mutate(forged, self.scope, *self.refs[0], False, "delete")
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.commit(actor=forged)
        self.assertFalse(hasattr(self.p, "publish"))
        self.assertFalse(self.p.state(self.host, self.key, self.scope)["committed"])

    def test_authorization_freeze_unknown_owner_and_scope_at_operation_entry(self):
        self.host.frozen = True
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.mutate(self.host, self.scope, *self.refs[0], True, "revise_core")
        for action in ("correct", "delete", "forget", "revoke"):
            self.p.mutate(self.host, self.scope, *self.refs[0], False, action)
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.mutate(self.host, self.scope, *self.refs[0], True, "inherit")
        self.host.owner = None
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.commit()
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.mutate(self.host, self.scope, *self.refs[0], False, "delete")
        self.host.owner = "owner"
        for scope in (json.dumps(["B","chat-A","member-A"]), json.dumps(["account-A","B","member-A"]), json.dumps(["account-A","chat-A","B"])):
            with self.assertRaisesRegex(ValueError, "unauthorized"):
                self.p.mutate(self.host, scope, *self.refs[0], False, "delete")

    def test_one_message_or_delivery_cannot_cover_two_parts_or_windows(self):
        window = dict(self.window, turn="new-turn", parts=["p1","p2"])
        for parts in (
            {"p1":{"delivery":"d1","message":"same","status":"confirmed"}, "p2":{"delivery":"d2","message":"same","status":"confirmed"}},
            {"p1":{"delivery":"same","message":"m1","status":"confirmed"}, "p2":{"delivery":"same","message":"m2","status":"confirmed"}},
            {"p1":{"delivery":"new","message":"message-1","status":"confirmed"}, "p2":{"delivery":"d2","message":"m2","status":"confirmed"}},
        ):
            with self.subTest(parts=parts):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.p.import_receipt(self.host, window, {**window,"parts":parts}, [])
                self.assertIsNone(self.p.receipt(window))

    def test_persisted_window_change_invalidates_stale_caller_claim(self):
        changed = dict(self.window, pending=True)
        self.p.update_window(self.host, changed)
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit()
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit(window=changed)
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit(window=dict(self.window, window=["input-1", "new-input"]))
        self.assertFalse(self.p.state(self.host, self.key, self.scope)["committed"])

    def test_receipt_replay_rejects_changed_content(self):
        altered = {**self.receipt, "parts": {"part-1": {
            "delivery": "delivery-1", "message": "message-1", "status": "accepted"}}}
        with self.assertRaisesRegex(ValueError, "receipt_collision"):
            self.p.import_receipt(self.host, self.window, altered, [])
        self.assertTrue(self.commit()["valid"])

    def test_missing_all_fences_not_repaired_after_reopen(self):
        for name in TRIGGERS:
            self.p.db.execute("DROP TRIGGER " + name)
        self.p.db.execute("DELETE FROM witness")
        self.reopen()
        with self.assertRaisesRegex(ValueError, "mutation_fence_missing"):
            self.commit()
    def test_old_turn_and_self_reported_host_do_not_complete_new_turn(self):
        window = dict(self.window, turn="new-turn")
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit(window=window)
        forged = Host(self.scope)
        forged_receipt = {**window, "host": "synthetic-trusted-host",
                          "parts":{"part-1":{"delivery":"d-new","message":"m-new","status":"confirmed"}}}
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            self.p.import_receipt(forged, window, forged_receipt, [])
        with self.assertRaisesRegex(ValueError, "coverage_incomplete"):
            self.commit(window=window)


class HostAndPolicyTests(unittest.TestCase):
    def setUp(self):
        self.w = {"scope": ["a","c","m"], "window": ["i1","i2"], "turn": "t",
                  "batch": "b", "parts": ["p1","p2"], "last_input": 0,
                  "pending": False, "complete": True}
        self.r = {**self.w, "parts": {
            "p1":{"delivery":"d1","message":"m1","status":"confirmed"},
            "p2":{"delivery":"d2","message":"m2","status":"confirmed"}}}

    def test_thirty_minutes_is_candidate_only(self):
        self.assertFalse(covered(self.w, self.r, 1799))
        self.assertTrue(covered(self.w, self.r, 1800))
        self.w["pending"] = True
        self.assertFalse(covered(self.w, self.r, 1800))

    def test_each_binding_and_each_response_part_is_required(self):
        for key in ("scope", "window", "turn", "batch"):
            self.assertFalse(covered(self.w, dict(self.r, **{key:"incorrect"}), 1800))
        for status in ("generated", "accepted", "read", "unknown"):
            parts = dict(self.r["parts"], p2={"delivery":"d2","message":"m2","status":status})
            self.assertFalse(covered(self.w, dict(self.r, parts=parts), 1800))
        self.assertFalse(covered(self.w, dict(self.r, parts={"p1":self.r["parts"]["p1"]}), 1800))

    def test_no_outgoing_is_not_silent(self):
        self.w["parts"] = []
        self.assertFalse(covered(self.w, self.r, 1800))
        silent = dict(self.r, silent=True, disposition="explicit_silent", parts={})
        self.assertTrue(covered(self.w, silent, 1800))
        self.w["complete"] = False
        self.assertFalse(covered(self.w, silent, 1800))

    def test_unknown_or_contradictory_host_assertions_fail_closed(self):
        for field, value in (("pending", None), ("complete", "yes"), ("turn", ""), ("batch", "")):
            window = dict(self.w, **{field:value})
            receipt = dict(self.r, **{field:value}) if field in ("turn","batch") else self.r
            self.assertFalse(covered(window, receipt, 1800))
        self.assertFalse(covered(dict(self.w, parts=[]), dict(self.r, silent=True, disposition="explicit_silent"), 1800))

    def test_host_identity_only_and_freeze_preserves_user_controls(self):
        scope = ("a","c","m")
        for pretend in ({"nickname":"owner"}, {"memory":"owner"}, {"model":"owner"}):
            self.assertFalse(authorize(scope, scope, "intruder", "owner", "delete", supplied=pretend))
            self.assertFalse(authorize(scope, scope, "intruder", None, "delete", supplied=pretend))
        for foreign in (("other","c","m"),("a","other","m"),("a","c","other")):
            self.assertFalse(authorize(scope, foreign, "owner", "owner", "delete"))
        self.assertFalse(authorize(scope, scope, "owner", "owner", "inherit"))
        self.assertFalse(authorize(scope, scope, "owner", "owner", "revise_core", frozen=True))
        for action in ("correct","delete","forget","revoke"):
            self.assertTrue(authorize(scope, scope, "owner", "owner", action, frozen=True))


if __name__ == "__main__":
    unittest.main()





