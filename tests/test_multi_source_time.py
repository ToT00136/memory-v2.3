"""Offline temporal regressions through the validator, store and read APIs."""

from core.utf8_io import run_utf8
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import itertools
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.memory.MemoryStore import MemoryStore
from services.MemoryService import validate_source_records


ACCOUNT, SUBJECT = "a" * 64, "b" * 64


def millis(day):
    return int(datetime.fromisoformat(day + "T12:00:00+00:00").timestamp() * 1000)


NOW = millis("2026-11-03")
CLAIM = "I completed the synthetic report yesterday"


class _TimeFixture(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", now=lambda: NOW)
        self.scope = dict(accountScope=ACCOUNT, chatKey="wechat:private:73001")

    def tearDown(self):
        self.store.close()

    @staticmethod
    def source(number, day="2026-10-27", *, unknown=False, text=CLAIM):
        return dict(subjectId=SUBJECT, sourceId=f"{number:064x}", text=text,
                    originalText=text, role="user", observedAt=millis(day),
                    timeUnknown=unknown, anchorDate=day)

    def put(self, records, request="write", *, claim=CLAIM, content=None, kind="event",
            time_zone="UTC", send_records=True):
        records = list(records)
        item = dict(subjectId=SUBJECT, subject="Synthetic user", kind=kind,
                    content=content or claim, claimText=claim,
                    sourceIds=[record["sourceId"] for record in records])
        body = dict(self.scope, requestId=request, expectedGeneration=0, items=[item],
                    sourceRecords=validate_source_records(records) if send_records else [])
        if time_zone is not None:
            body["timeZone"] = time_zone
        result = self.store.remember(body)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["memoryIds"]), 1, result)
        return result["memoryIds"][0]

    def view(self, mid):
        return self.store.revalidate(dict(self.scope, subjectIds=[SUBJECT],
            memoryIds=[mid], expectedGeneration=0))["items"][0]

    def assert_period(self, mid, precision, start=None, end=None):
        temporal = self.view(mid)["temporal"]
        self.assertEqual(temporal["precision"], precision, temporal)
        self.assertEqual(temporal["eventStart"], start, temporal)
        self.assertEqual(temporal["eventEnd"], end if end is not None else start, temporal)


class MultiSourceTimeTests(_TimeFixture):
    def test_unknown_and_known_sources_resolve_independently_of_source_order(self):
        records = [self.source(1, "2026-10-29", unknown=True), self.source(2)]
        for index, order in enumerate(itertools.permutations(records)):
            with self.subTest(order=[r["sourceId"] for r in order]):
                self.scope["chatKey"] = f"wechat:private:{73010 + index}"
                mid = self.put(order)
                self.assert_period(mid, "day", "2026-10-26")
                refs = {r["sourceId"]: r for r in self.view(mid)["sourceReferences"]}
                self.assertEqual(set(refs), {r["sourceId"] for r in records})
                self.assertTrue(refs[records[0]["sourceId"]]["timeUnknown"])
                evidence = self.store.evidence(dict(self.scope, subjectIds=[SUBJECT],
                    memoryIds=[mid], expectedGeneration=0, includeOriginal=True))["items"]
                self.assertEqual({r["sourceId"] for r in evidence}, set(refs))
                self.assertTrue(all(r["originalText"] == CLAIM for r in evidence))

    def test_conflicting_known_dates_remain_conflict_in_both_orders(self):
        records = [self.source(3), self.source(4, "2026-10-28")]
        for index, order in enumerate(itertools.permutations(records)):
            with self.subTest(order=[r["sourceId"] for r in order]):
                self.scope["chatKey"] = f"wechat:private:{73020 + index}"
                mid = self.put(order)
                self.assert_period(mid, "conflict")
                # Neither competing source date becomes an exact-date recall hit.
                for day in ("2026-10-26", "2026-10-27"):
                    result = self.store.recall(dict(self.scope, query="synthetic report",
                        subjectIds=[SUBJECT], timeRange=dict(start=day, end=day)))
                    self.assertEqual(result["items"], [])
                self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)

    def test_all_unknown_times_stay_unresolved_even_with_incoming_anchors(self):
        records = [self.source(5, unknown=True), self.source(6, "2026-10-30", unknown=True)]
        mid = self.put(records)
        self.assert_period(mid, "unknown")
        self.assertEqual(self.view(mid)["temporal"]["text"], "yesterday")

    def test_absolute_date_and_approximation_do_not_depend_on_observation_time(self):
        for index, (claim, precision, date) in enumerate((
                ("I completed the synthetic report on 2026-10-20", "day", "2026-10-20"),
                ("I completed the synthetic report about 2026-10-20", "approx_day", None))):
            with self.subTest(precision=precision):
                self.scope["chatKey"] = f"wechat:private:{73030 + index}"
                records = [self.source(7, unknown=True, text=claim),
                           self.source(8, "2026-10-29", text=claim)]
                mid = self.put(records, claim=claim)
                self.assert_period(mid, precision, date)

    def test_event_identity_and_temporal_metadata_use_the_same_source_set(self):
        records = [self.source(9, "2026-10-29", unknown=True), self.source(10)]
        first = self.put(records, request="unknown-first")
        second = self.put(list(reversed(records)), request="known-first")
        self.assertEqual(first, second)
        self.assertEqual(self.store.stats(self.scope)["total"], 1)
        self.assert_period(first, "day", "2026-10-26")

    def test_unrelated_cited_source_cannot_supply_an_event_anchor(self):
        records = [self.source(11, unknown=True),
                   self.source(12, "2026-10-29", text="I completed another synthetic task yesterday")]
        mid = self.put(records)
        self.assert_period(mid, "unknown")

    def test_persisted_unknown_provenance_wins_over_retry_time(self):
        original = self.source(13, unknown=True)
        self.put([original], request="seed", kind="fact", content="Synthetic provenance seed")
        mid = self.put([{**original, "timeUnknown": False}], request="changed-time")
        self.assert_period(mid, "unknown")
        self.assertTrue(self.view(mid)["sourceReferences"][0]["timeUnknown"])

    def test_later_unknown_confirmation_cannot_erase_a_known_fact_date(self):
        known = self.source(14)
        mid = self.put([known], request="known", kind="fact")
        confirmed = self.put([self.source(15, "2026-10-30", unknown=True)],
                             request="unknown-confirmation", kind="fact")
        self.assertEqual(confirmed, mid)
        self.assert_period(mid, "day", "2026-10-26")
        self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)

    def test_later_partial_confirmation_cannot_erase_existing_date_conflict(self):
        records = [self.source(16), self.source(17, "2026-10-28")]
        mid = self.put(records, request="conflict", kind="fact")
        self.assert_period(mid, "conflict")
        confirmed = self.put([self.source(18)], request="one-side", kind="fact")
        self.assertEqual(confirmed, mid)
        self.assert_period(mid, "conflict")
        self.assertEqual(len(self.view(mid)["sourceReferences"]), 3)

    def test_new_known_source_resolves_an_existing_unknown_fact(self):
        mid = self.put([self.source(19, unknown=True)], request="unknown", kind="fact")
        self.assert_period(mid, "unknown")
        confirmed = self.put([self.source(20)], request="known", kind="fact")
        self.assertEqual(confirmed, mid)
        self.assert_period(mid, "day", "2026-10-26")
        self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)

    def test_overlapping_source_enrichment_keeps_the_same_event_identity(self):
        unknown = self.source(21, unknown=True)
        mid = self.put([unknown], request="unknown-event")
        confirmed = self.put([unknown, self.source(22)], request="known-event")
        self.assertEqual(confirmed, mid)
        self.assertEqual(self.store.stats(self.scope)["total"], 1)
        self.assert_period(mid, "day", "2026-10-26")

    def test_persisted_local_anchor_is_reused_without_the_original_timezone(self):
        for index, zone in enumerate((None, "Asia/Tokyo")):
            with self.subTest(timeZone=zone):
                self.scope["chatKey"] = f"wechat:private:{73040 + index}"
                record = self.source(23)
                record.update(observedAt=int(datetime.fromisoformat("2026-10-27T00:30:00+00:00").timestamp() * 1000),
                              anchorDate="2026-10-26")
                self.put([record], request="seed", kind="fact", content="Synthetic provenance seed",
                         time_zone="America/Los_Angeles")
                mid = self.put([record], request="reuse", time_zone=zone, send_records=False)
                self.assert_period(mid, "day", "2026-10-25")

    def test_timezone_derived_local_anchor_is_persisted_for_later_reuse(self):
        for index, zone in enumerate((None, "Asia/Tokyo")):
            with self.subTest(timeZone=zone):
                self.scope["chatKey"] = f"wechat:private:{73050 + index}"
                record = self.source(24)
                record.pop("anchorDate")
                record["observedAt"] = int(datetime.fromisoformat("2026-10-27T00:30:00+00:00").timestamp() * 1000)
                self.put([record], request="seed", kind="fact", content="Synthetic provenance seed",
                         # This tests persisted calendar reuse, not IANA data installation.
                         # Los Angeles has this offset at the synthetic observation time.
                         time_zone="-07:00")
                mid = self.put([record], request="reuse", time_zone=zone, send_records=False)
                self.assert_period(mid, "day", "2026-10-25")

    def test_repeated_source_with_new_fact_evidence_keeps_both_conflicting_dates(self):
        first = self.source(25)
        mid = self.put([first], request="seed", kind="fact")
        confirmed = self.put([first, self.source(26, "2026-10-28")], request="both", kind="fact")
        self.assertEqual(confirmed, mid)
        self.assert_period(mid, "conflict")
        self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)

    def test_same_batch_overlapping_event_confirmations_use_one_identity(self):
        unknown, known = self.source(27, unknown=True), self.source(28)
        item = dict(subjectId=SUBJECT, subject="Synthetic user", kind="event", content=CLAIM,
                    claimText=CLAIM, sourceIds=[unknown["sourceId"]])
        result = self.store.remember(dict(self.scope, requestId="same-batch", expectedGeneration=0,
            timeZone="UTC", sourceRecords=validate_source_records([unknown, known]),
            items=[item, {**item, "sourceIds": [unknown["sourceId"], known["sourceId"]]}]))
        self.assertEqual(len(set(result["memoryIds"])), 1)
        self.assertEqual(self.store.stats(self.scope)["total"], 1)
        self.assert_period(result["memoryIds"][0], "day", "2026-10-26")

    def test_oversized_claim_uses_the_same_bounded_text_for_identity_and_time(self):
        oversized = CLAIM + " " + "synthetic context " * 16 + " on 2026-10-20"
        record = self.source(47, text=oversized)
        mid = self.put([record], request="bounded-claim", claim=oversized, content=CLAIM)
        self.assert_period(mid, "day", "2026-10-26")
        norm = self.store._db.execute("SELECT norm_content FROM memories WHERE id=?", (mid,)).fetchone()[0]
        self.assertTrue(norm.endswith("\x1fdate:2026-10-26:2026-10-26"), norm)

    def test_accumulated_conflict_updates_derived_claim_time_context(self):
        claim = "我昨天在上海学习"
        first = self.source(45, text=claim)
        mid = self.put([first], request="claim-seed", claim=claim, kind="fact")
        before = self.store._db.execute("SELECT time_context,claim_text FROM memory_claims WHERE memory_id=?", (mid,)).fetchone()
        self.assertEqual(before["time_context"], "2026-10-26")
        self.put([self.source(46, "2026-10-28", text=claim)], request="claim-conflict", claim=claim, kind="fact")
        self.assert_period(mid, "conflict")
        after = self.store._db.execute("SELECT time_context,claim_text FROM memory_claims WHERE memory_id=?", (mid,)).fetchone()
        self.assertIsNone(after["time_context"])
        self.assertEqual(after["claim_text"], before["claim_text"])

    def test_event_identity_collision_rejects_and_rolls_back_all_new_evidence(self):
        dated = self.put([self.source(40)], request="dated")
        unknown = self.source(41, unknown=True)
        unresolved = self.put([unknown], request="unresolved")
        self.assertNotEqual(dated, unresolved)
        before = "\n".join(self.store._db.iterdump())
        with self.assertRaisesRegex(ValueError, "(?i)(collision|collid|another.*event)"):
            self.put([unknown, self.source(42)], request="colliding-enrichment")
        self.assertEqual("\n".join(self.store._db.iterdump()), before)
        self.assert_period(dated, "day", "2026-10-26")
        self.assert_period(unresolved, "unknown")


class HistoricalTimeRepairTests(_TimeFixture):
    # Explicit maintenance tests use disposable files for reopening and the CLI.
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cmwm-time-repair-")
        self.path = Path(self.temp.name) / "synthetic.sqlite3"
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.scope = dict(accountScope=ACCOUNT, chatKey="wechat:private:73901")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def reopen(self):
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)

    def test_legacy_fallback_dates_require_explicit_apply_and_preserve_provenance(self):
        record = self.source(30, unknown=True)
        mid = self.put([record])
        # Emulate a pre-fix row whose relative date was resolved from fallback observedAt.
        self.store._db.execute("UPDATE memory_time SET precision='day',event_start=?,event_end=? WHERE memory_id=?",
                               ("2026-10-26", "2026-10-26", mid))
        self.store._db.execute("INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,time_context,claim_text) VALUES(?,?,?,?,?)",
                               (mid, "synthetic_report", "completed", "2026-10-26", CLAIM))
        self.store._db.commit()
        before_source = tuple(self.store._db.execute("SELECT * FROM source_records").fetchone())
        before_memory = tuple(self.store._db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone())
        before_time = self.view(mid)["temporal"]
        snapshot = "\n".join(self.store._db.iterdump())
        self.reopen()
        self.assertEqual("\n".join(self.store._db.iterdump()), snapshot)
        self.assertEqual(self.view(mid)["temporal"], before_time)
        report = self.store.repair_unknown_event_dates()
        self.assertEqual(report, {"ok": True, "dryRun": True, "affectedCount": 1,
            "appliedCount": 0, "items": [{"memoryId": mid,
                "before": {"precision": "day", "eventStart": "2026-10-26",
                           "eventEnd": "2026-10-26", "timeContext": "2026-10-26"},
                "after": {"precision": "unknown", "eventStart": None,
                          "eventEnd": None, "timeContext": None}}]})
        self.assertEqual(self.store._repair_unknown_event_dates(), report)
        self.assertEqual(self.store.dry_run_event_date_repairs(), report)
        self.assertEqual("\n".join(self.store._db.iterdump()), snapshot)
        applied = self.store.repair_unknown_event_dates(apply=True)
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["appliedCount"], 1)
        self.assertEqual(applied["items"], report["items"])
        self.assert_period(mid, "unknown")
        repaired = self.view(mid)["temporal"]
        for field in ("text", "status", "observedAt"):
            self.assertEqual(repaired[field], before_time[field])
        self.assertEqual(tuple(self.store._db.execute("SELECT * FROM source_records").fetchone()), before_source)
        self.assertEqual(tuple(self.store._db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()), before_memory)
        self.assertIsNone(self.store._db.execute("SELECT time_context FROM memory_claims WHERE memory_id=?", (mid,)).fetchone()[0])
        after = self.store._db.iterdump()
        snapshot = "\n".join(after)
        self.reopen()
        self.assertEqual("\n".join(self.store._db.iterdump()), snapshot)
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["appliedCount"], 0)
        self.assertEqual("\n".join(self.store._db.iterdump()), snapshot)

    def test_legacy_absolute_date_with_unknown_observation_is_preserved(self):
        claim = "I completed the synthetic report on 2026-10-20"
        mid = self.put([self.source(31, unknown=True, text=claim)], claim=claim)
        before = self.view(mid)["temporal"]
        self.reopen()
        self.assertEqual(self.view(mid)["temporal"], before)
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])
        self.assert_period(mid, "day", "2026-10-20")

    def test_legacy_mixed_sources_keep_a_date_anchored_to_a_known_observation(self):
        known, unknown = self.source(32), self.source(33, "2026-10-29", unknown=True)
        mid = self.put([unknown, known])
        self.assertEqual(self.view(mid)["temporal"]["observedAt"], known["observedAt"])
        before = self.view(mid)["temporal"]
        self.reopen()
        self.assertEqual(self.view(mid)["temporal"], before)
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])
        self.assert_period(mid, "day", "2026-10-26")

    def test_legacy_mixed_sources_clear_a_date_anchored_to_a_fallback_observation(self):
        known, unknown = self.source(34), self.source(35, "2026-10-29", unknown=True)
        mid = self.put([known, unknown])
        self.store._db.execute("UPDATE memory_time SET event_start=?,event_end=?,observed_at=? WHERE memory_id=?",
                               ("2026-10-28", "2026-10-28", unknown["observedAt"], mid))
        self.store._db.commit()
        refs = self.view(mid)["sourceReferences"]
        self.reopen()
        self.assert_period(mid, "day", "2026-10-28")
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["appliedCount"], 1)
        self.assert_period(mid, "unknown")
        self.assertEqual(self.view(mid)["sourceReferences"], refs)

    def test_matching_known_source_at_the_same_observation_prevents_false_repair(self):
        known, unknown = self.source(36), self.source(37, unknown=True)
        mid = self.put([unknown, known])
        self.assert_period(mid, "day", "2026-10-26")
        before = self.view(mid)["temporal"]
        self.reopen()
        self.assertEqual(self.view(mid)["temporal"], before)
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])

    def test_missing_historical_known_anchor_prevents_false_repair(self):
        known, unknown = self.source(43), self.source(44, unknown=True)
        mid = self.put([known, unknown])
        self.store._db.execute("UPDATE source_records SET anchor_date=NULL WHERE source_id=?", (known["sourceId"],))
        self.store._db.commit()
        before = self.view(mid)["temporal"]
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])
        self.assertEqual(self.view(mid)["temporal"], before)

    def test_known_local_anchor_mismatch_does_not_protect_a_fallback_date(self):
        known, unknown = self.source(38), self.source(39, unknown=True)
        observed = int(datetime.fromisoformat("2026-10-27T00:30:00+00:00").timestamp() * 1000)
        known.update(observedAt=observed, anchorDate="2026-10-26")
        unknown.update(observedAt=observed, anchorDate="2026-10-26")
        mid = self.put([known, unknown])
        self.assert_period(mid, "day", "2026-10-25")
        self.store._db.execute("UPDATE memory_time SET event_start=?,event_end=? WHERE memory_id=?",
                               ("2026-10-26", "2026-10-26", mid))
        self.store._db.commit()
        self.reopen()
        self.assert_period(mid, "day", "2026-10-26")
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["appliedCount"], 1)
        self.assert_period(mid, "unknown")

    def test_cli_defaults_to_read_only_report_and_requires_apply(self):
        mid = self.put([self.source(45, unknown=True)])
        self.store._db.execute("UPDATE memory_time SET precision='day',event_start='2026-10-26',event_end='2026-10-26' WHERE memory_id=?", (mid,))
        self.store._db.commit()
        expected = self.store.repair_unknown_event_dates()
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "repair-event-dates.py"),
                   "--db", str(self.path)]
        self.store.close()
        before = self.path.read_bytes()
        report = run_utf8(command, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(report.stdout), expected)
        self.assertEqual(self.path.read_bytes(), before)
        applied = json.loads(run_utf8(command + ["--apply"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(applied["appliedCount"], 1)
        self.assertEqual(applied["items"], expected["items"])
        self.reopen()
        self.assert_period(mid, "unknown")
        again = json.loads(run_utf8(command + ["--apply"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(again["items"], [])

    def test_cli_does_not_create_missing_database(self):
        missing = Path(self.temp.name) / "missing.sqlite3"
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "repair-event-dates.py"),
                   "--db", str(missing)]
        for flags in ([], ["--apply"]):
            result = run_utf8(command + flags, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("event-date repair failed", result.stderr)
            self.assertFalse(missing.exists())

    def test_apply_requires_boolean_flag(self):
        for invalid in (1, "true", None):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "apply must be a boolean"):
                self.store.repair_unknown_event_dates(apply=invalid)

    def test_apply_rolls_back_event_date_if_claim_update_fails(self):
        mid = self.put([self.source(46, unknown=True)])
        self.store._db.execute("UPDATE memory_time SET precision='day',event_start='2026-10-26',event_end='2026-10-26' WHERE memory_id=?", (mid,))
        self.store._db.execute("INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,time_context) VALUES(?,?,?,?)",
                               (mid, "synthetic_report", "completed", "2026-10-26"))
        self.store._db.execute("CREATE TRIGGER fail_date_repair BEFORE UPDATE OF time_context ON memory_claims BEGIN SELECT RAISE(ABORT,'synthetic repair failure'); END")
        self.store._db.commit()
        before = "\n".join(self.store._db.iterdump())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic repair failure"):
            self.store.repair_unknown_event_dates(apply=True)
        self.assertFalse(self.store._db.in_transaction)
        self.assertEqual("\n".join(self.store._db.iterdump()), before)

    def test_report_lists_each_affected_id_once_in_stable_order(self):
        first = self.put([self.source(47, unknown=True), self.source(48, unknown=True)], request="first")
        claim = "I completed the synthetic memo yesterday"
        second = self.put([self.source(49, unknown=True, text=claim)], request="second", claim=claim)
        self.store._db.execute("UPDATE memory_time SET precision='day',event_start='2026-10-26',event_end='2026-10-26'")
        self.store._db.commit()
        before = "\n".join(self.store._db.iterdump())
        report = self.store.repair_unknown_event_dates()
        self.assertEqual(report["affectedCount"], 2)
        self.assertEqual([row["memoryId"] for row in report["items"]], sorted([first, second]))
        self.assertTrue(all(row["before"]["eventStart"] == "2026-10-26" and row["after"]["eventStart"] is None
                            for row in report["items"]))
        self.assertEqual("\n".join(self.store._db.iterdump()), before)


if __name__ == "__main__":
    unittest.main()
