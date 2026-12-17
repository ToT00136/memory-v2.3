"""Offline maintenance coverage for Chinese relative-date fallback rows."""

from core.utf8_io import run_utf8
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from services.MemoryService import validate_source_records


ACCOUNT, SUBJECT = "a" * 64, "b" * 64
ANCHOR = "2026-01-01"
OBSERVED = int(datetime.fromisoformat(ANCHOR + "T12:00:00+00:00").timestamp() * 1000)
NOW = int(datetime.fromisoformat("2026-11-03T12:00:00+00:00").timestamp() * 1000)
# Expected intervals also exercise the year/month boundary and Monday week start.
PERIODS = (
    ("昨天", "2025-12-31", "2025-12-31"),
    ("前天", "2025-12-30", "2025-12-30"),
    ("大前天", "2025-12-29", "2025-12-29"),
    ("上周", "2025-12-22", "2025-12-28"),
    ("上个星期", "2025-12-22", "2025-12-28"),
    ("上礼拜", "2025-12-22", "2025-12-28"),
    ("上周三", "2025-12-24", "2025-12-24"),
    ("上个星期三", "2025-12-24", "2025-12-24"),
    ("上礼拜三", "2025-12-24", "2025-12-24"),
    ("上周日", "2025-12-28", "2025-12-28"),
    ("上个星期天", "2025-12-28", "2025-12-28"),
    ("上礼拜一", "2025-12-22", "2025-12-22"),
    ("上个月", "2025-12-01", "2025-12-31"),
    ("去年", "2025-01-01", "2025-12-31"),
    ("前年", "2024-01-01", "2024-12-31"),
    ("上半年", "2026-01-01", "2026-06-30"),
    ("去年上半年", "2025-01-01", "2025-06-30"),
    ("前年上半年", "2024-01-01", "2024-06-30"),
    ("去年2月", "2025-02-01", "2025-02-28"),
    ("前年2月3日", "2024-02-03", "2024-02-03"),
)


class RelativeEventDateRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cmwm-relative-repair-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.sqlite3"
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.scope = dict(accountScope=ACCOUNT, chatKey="wechat:private:73902")

    def legacy(self, phrase, number, *, start="2026-01-01", end="2026-01-01",
               known_anchor=None):
        text = f"我{phrase}完成了合成报告{number}"
        unknown = dict(subjectId=SUBJECT, sourceId=f"{number * 2:064x}", text=text,
                       originalText=text, role="user", observedAt=OBSERVED,
                       anchorDate=ANCHOR, timeUnknown=True)
        records = [unknown]
        if known_anchor is not None:
            records.append({**unknown, "sourceId": f"{number * 2 + 1:064x}",
                            "timeUnknown": False, "anchorDate": known_anchor})
        result = self.store.remember(dict(self.scope, requestId=f"legacy-{number}",
            expectedGeneration=0, timeZone="UTC", sourceRecords=validate_source_records(records),
            items=[dict(subjectId=SUBJECT, subject="Synthetic user", kind="event", content=text,
                        claimText=text, sourceIds=[r["sourceId"] for r in records])]))
        self.assertTrue(result["ok"], result)
        mid = result["memoryIds"][0]
        # Emulate historical fallback inference independently of today's parser.
        self.store._db.execute(
            "INSERT OR REPLACE INTO memory_time VALUES(?,?,?,?,?,?,?)",
            (mid, phrase, "day", start, end, "completed", OBSERVED))
        self.store._db.execute(
            "INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,time_context,claim_text) VALUES(?,?,?,?,?)",
            (mid, "synthetic_report", str(number), start, text))
        self.store._db.commit()
        return mid

    def snapshot(self):
        return "\n".join(self.store._db.iterdump())

    def test_every_relative_form_is_reported_then_cleared_only_on_explicit_apply(self):
        mids = [self.legacy(phrase, n) for n, (phrase, _, _) in enumerate(PERIODS, 1)]
        before = self.snapshot()
        provenance = [tuple(row) for row in self.store._db.execute("SELECT * FROM source_records ORDER BY source_id")]
        memories = [tuple(row) for row in self.store._db.execute("SELECT * FROM memories ORDER BY id")]
        report = self.store.repair_unknown_event_dates()
        self.assertTrue(report["dryRun"])
        self.assertEqual(report["affectedCount"], len(PERIODS))
        self.assertEqual(report["appliedCount"], 0)
        self.assertEqual([item["memoryId"] for item in report["items"]], sorted(mids))
        for item in report["items"]:
            self.assertEqual(item["before"], dict(precision="day", eventStart="2026-01-01",
                             eventEnd="2026-01-01", timeContext="2026-01-01"))
            self.assertEqual(item["after"], dict(precision="unknown", eventStart=None,
                             eventEnd=None, timeContext=None))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.repair_unknown_event_dates(), report)
        applied = self.store.repair_unknown_event_dates(apply=True)
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["appliedCount"], len(PERIODS))
        self.assertEqual(applied["items"], report["items"])
        for mid, (phrase, _, _) in zip(mids, PERIODS):
            with self.subTest(phrase=phrase):
                row = self.store._db.execute("SELECT * FROM memory_time WHERE memory_id=?", (mid,)).fetchone()
                self.assertEqual((row["time_text"], row["precision"], row["event_start"], row["event_end"],
                                  row["event_status"], row["observed_at"]),
                                 (phrase, "unknown", None, None, "completed", OBSERVED))
                self.assertIsNone(self.store._db.execute(
                    "SELECT time_context FROM memory_claims WHERE memory_id=?", (mid,)).fetchone()[0])
        self.assertEqual([tuple(row) for row in self.store._db.execute("SELECT * FROM source_records ORDER BY source_id")], provenance)
        self.assertEqual([tuple(row) for row in self.store._db.execute("SELECT * FROM memories ORDER BY id")], memories)
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["appliedCount"], 0)

    def test_known_anchor_support_preserves_each_relative_interval(self):
        for number, (phrase, start, end) in enumerate(PERIODS, 100):
            self.legacy(phrase, number, start=start, end=end, known_anchor=ANCHOR)
        before = self.snapshot()
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])
        self.assertEqual(self.snapshot(), before)

    def test_known_anchor_mismatch_does_not_protect_new_relative_forms(self):
        mids = [self.legacy(phrase, n, start="2020-01-01", end="2020-01-01", known_anchor=ANCHOR)
                for n, (phrase, _, _) in enumerate(PERIODS, 200)]
        report = self.store.repair_unknown_event_dates(apply=True)
        self.assertEqual(report["appliedCount"], len(PERIODS))
        self.assertEqual({item["memoryId"] for item in report["items"]}, set(mids))

    def test_relative_repair_requires_matching_unknown_time_provenance(self):
        unmatched_text = self.legacy("上周三", 300)
        unmatched_time = self.legacy("前年", 301)
        known_only = self.legacy("大前天", 302)
        absolute = self.legacy("2025-12-24", 303)
        self.store._db.execute("UPDATE source_records SET text='没有日期的合成记录' WHERE source_id=?", (f"{600:064x}",))
        self.store._db.execute("UPDATE memory_time SET observed_at=observed_at+1 WHERE memory_id=?", (unmatched_time,))
        self.store._db.execute("UPDATE source_records SET time_unknown=0,anchor_date=? WHERE source_id=?", (ANCHOR, f"{604:064x}"))
        self.store._db.commit()
        before = self.snapshot()
        self.assertEqual(self.store.repair_unknown_event_dates(apply=True)["items"], [])
        self.assertEqual(self.snapshot(), before)

    def test_cli_default_is_read_only_and_apply_covers_every_relative_form(self):
        for number, (phrase, _, _) in enumerate(PERIODS, 400):
            self.legacy(phrase, number)
        expected = self.store.repair_unknown_event_dates()
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "repair-event-dates.py"),
                   "--db", str(self.path)]
        # Close WAL before comparing the physical database across the dry-run.
        self.store.close()
        before = self.path.read_bytes()
        reported = run_utf8(command, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(reported.stdout), expected)
        self.assertEqual(self.path.read_bytes(), before)
        applied = json.loads(run_utf8(command + ["--apply"], check=True,
                                           capture_output=True, text=True).stdout)
        self.assertEqual(applied["items"], expected["items"])
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["appliedCount"], len(PERIODS))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_time WHERE precision='unknown' AND event_start IS NULL AND event_end IS NULL").fetchone()[0], len(PERIODS))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_claims WHERE time_context IS NOT NULL").fetchone()[0], 0)
        again = json.loads(run_utf8(command + ["--apply"], check=True,
                                         capture_output=True, text=True).stdout)
        self.assertEqual(again["appliedCount"], 0)


if __name__ == "__main__":
    unittest.main()
