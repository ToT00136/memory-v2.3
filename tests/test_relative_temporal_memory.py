"""Offline Chinese relative-calendar parsing and source-anchored store coverage."""
import itertools
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.memory.MemoryStore import MemoryStore
from core.memory.TemporalMemory import TemporalMemory
from services.MemoryService import validate_source_records


ACCOUNT, SUBJECT = "a" * 64, "b" * 64
WEEK_WORDS = ("上周", "上个星期", "上礼拜")
RELATIVE_WORDS = ("昨天", "前天", "大前天", *WEEK_WORDS, "上个月", "去年", "前年", "上半年",
                  "去年上半年", "前年上半年", "去年2月", "前年2月3日")


def millis(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


NOW = millis("2026-11-03T12:00:00+00:00")


class RelativeTemporalParsingTests(unittest.TestCase):
    def assert_period(self, text, anchor, precision, start, end=None, **kwargs):
        actual = TemporalMemory.parse(text, anchor_date=anchor, **kwargs)
        self.assertIsNotNone(actual, (text, anchor))
        self.assertEqual(actual["precision"], precision, actual)
        self.assertEqual(actual["eventStart"], start, actual)
        self.assertEqual(actual["eventEnd"], start if end is None else end, actual)
        return actual

    def test_relative_days_cross_month_year_and_leap_day(self):
        cases = (
            ("昨天", "2026-01-01", "2025-12-31"),
            ("前天", "2026-01-01", "2025-12-30"),
            ("大前天", "2026-01-01", "2025-12-29"),
            ("昨天", "2024-03-01", "2024-02-29"),
            ("前天", "2024-03-02", "2024-02-29"),
            ("大前天", "2024-03-03", "2024-02-29"),
            ("前天", "2025-03-01", "2025-02-27"),
        )
        for word, anchor, expected in cases:
            with self.subTest(word=word, anchor=anchor):
                actual = self.assert_period("我" + word + "完成了合成报告", anchor, "day", expected)
                self.assertEqual(actual["text"], word)

    def test_previous_week_is_monday_through_sunday_including_year_rollover(self):
        # A Sunday remains in its Monday-starting week; Monday starts a new one.
        for word in WEEK_WORDS:
            for anchor, start, end in (
                    ("2026-01-01", "2025-12-22", "2025-12-28"),
                    ("2026-01-04", "2025-12-22", "2025-12-28"),
                    ("2026-01-05", "2025-12-29", "2026-01-04")):
                with self.subTest(word=word, anchor=anchor):
                    actual = self.assert_period(word + "完成了合成报告", anchor, "week", start, end)
                    self.assertEqual(actual["text"], word)

    def test_previous_week_weekday_suffix_resolves_exact_day_for_every_alias(self):
        weekdays = ("一", "二", "三", "四", "五", "六", "日", "天")
        expected_days = ("2025-12-29", "2025-12-30", "2025-12-31", "2026-01-01",
                         "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-04")
        for word, (weekday, expected) in itertools.product(WEEK_WORDS, zip(weekdays, expected_days)):
            with self.subTest(word=word, weekday=weekday):
                actual = self.assert_period(word + weekday, "2026-01-05", "day", expected)
                self.assertEqual(actual["text"], word + weekday)

    def test_previous_month_covers_whole_month_at_year_and_leap_boundaries(self):
        for anchor, start, end in (
                ("2026-01-31", "2025-12-01", "2025-12-31"),
                ("2024-03-31", "2024-02-01", "2024-02-29"),
                ("2025-03-01", "2025-02-01", "2025-02-28")):
            with self.subTest(anchor=anchor):
                self.assert_period("上个月完成了合成报告", anchor, "month", start, end)

    def test_previous_years_cover_full_calendar_year(self):
        for word, anchor, year in (("去年", "2026-01-01", 2025),
                                   ("前年", "2026-01-01", 2024),
                                   ("去年", "2025-12-31", 2024)):
            with self.subTest(word=word, anchor=anchor):
                self.assert_period(word + "完成了合成报告", anchor, "year", f"{year}-01-01", f"{year}-12-31")

    def test_first_half_uses_source_calendar_year_even_before_july(self):
        for anchor in ("2026-01-01", "2026-06-30", "2026-07-01", "2026-12-31"):
            for word, year in (("上半年", 2026), ("去年上半年", 2025), ("前年上半年", 2024)):
                with self.subTest(word=word, anchor=anchor):
                    actual = self.assert_period(word, anchor, "half_year", f"{year}-01-01", f"{year}-06-30")
                    self.assertEqual(actual["text"], word)

    def test_relative_year_compounds_preserve_narrower_month_and_day(self):
        cases = (("去年2月", "month", "2024-02-01", "2024-02-29"),
                 ("前年2月3日", "day", "2023-02-03", "2023-02-03"),
                 ("去年2月29日", "day", "2024-02-29", "2024-02-29"))
        for word, precision, start, end in cases:
            with self.subTest(word=word):
                actual = self.assert_period(word, "2025-01-01", precision, start, end)
                self.assertEqual(actual["text"], word)
        for word in ("前年2月29日", "去年13月", "去年2月30日"):
            with self.subTest(invalid=word):
                self.assertIsNone(TemporalMemory.parse(word, anchor_date="2025-01-01"))

    def test_invalid_numeric_year_qualifiers_are_not_truncated_to_valid_dates(self):
        for word in ("去年2月100日", "去年123月", "去年0月", "去年2月0日"):
            with self.subTest(word=word):
                self.assertIsNone(TemporalMemory.parse(word, anchor_date="2026-01-05"))
                unresolved = TemporalMemory.parse(word, anchor_date="2026-01-05", time_unknown=True)
                if unresolved is not None:
                    self.assertEqual(unresolved["precision"], "unknown", unresolved)
                    self.assertIsNone(unresolved["eventStart"], unresolved)
                    self.assertIsNone(unresolved["eventEnd"], unresolved)

    def test_unknown_time_overrides_timestamp_timezone_and_incoming_anchor(self):
        phrases = (*RELATIVE_WORDS, *(word + day for word in WEEK_WORDS for day in ("一", "三", "日", "天")))
        for word, anchor in itertools.product(phrases, (None, "2026-01-05", "invalid-anchor")):
            with self.subTest(word=word, anchor=anchor):
                self.assertEqual(TemporalMemory.parse(word, NOW, "UTC", anchor, time_unknown=True),
                                 {"text": word, "precision": "unknown", "eventStart": None, "eventEnd": None})

    def test_no_implicit_server_calendar_anchor_and_derive_remains_unknown(self):
        for word in RELATIVE_WORDS:
            with self.subTest(word=word):
                self.assertIsNone(TemporalMemory.parse(word))
                self.assertIsNone(TemporalMemory.parse(word, NOW))
                self.assertIsNone(TemporalMemory.parse(word, NOW, "missing/timezone"))
                derived = TemporalMemory.derive(word, [{"text": word, "observed_at": NOW}])
                self.assertEqual(derived["precision"], "unknown", derived)
                self.assertIsNone(derived["eventStart"])
                self.assertIsNone(derived["eventEnd"])

    def test_explicit_source_anchor_precedes_timestamp_calendar(self):
        self.assert_period("前天", "2026-01-01", "day", "2025-12-30",
                           observed_at=NOW, timezone_name="UTC")
        self.assertEqual(TemporalMemory.parse("前天", millis("2026-01-01T00:30:00+00:00"),
                                             "UTC")["eventStart"], "2025-12-30")

    def test_approximations_keep_null_bounds_for_each_new_precision(self):
        for word, precision in (("大前天", "day"), ("上周", "week"), ("上个月", "month"),
                                ("去年", "year"), ("上半年", "half_year")):
            for text in ("大约" + word, word + "左右"):
                with self.subTest(text=text):
                    actual = self.assert_period(text, "2026-01-05", "approx_" + precision, None)
                    self.assertEqual(actual["text"], text)

    def test_unsupported_repeated_modifiers_do_not_match_shorter_suffix(self):
        for word in ("上上周", "上上周三", "上上个星期", "上上礼拜", "大大前天",
                     "大前年上半年", "前前年上半年"):
            with self.subTest(word=word):
                self.assertIsNone(TemporalMemory.parse(word, anchor_date="2026-01-05"))

    def test_absolute_year_half_is_not_reinterpreted_using_source_year(self):
        # Absolute year/half-year syntax is outside the supported grammar.
        for word in ("2024年上半年", "2025年上半年", "明年上半年", "后年上半年"):
            with self.subTest(word=word):
                self.assertIsNone(TemporalMemory.parse(word, anchor_date="2026-01-05"))

    def test_existing_day_before_month_preference_is_preserved(self):
        for text in ("last month we met yesterday", "上个月昨天"):
            with self.subTest(text=text):
                actual = self.assert_period(text, "2026-01-05", "day", "2026-01-04")
                self.assertEqual(actual["text"], "yesterday" if text.startswith("last") else "昨天")

    def test_existing_english_relative_day_and_month_forms_keep_their_intervals(self):
        cases = (("yesterday", "day", "2025-12-31", "2025-12-31"),
                 ("today", "day", "2026-01-01", "2026-01-01"),
                 ("tomorrow", "day", "2026-01-02", "2026-01-02"),
                 ("last month", "month", "2025-12-01", "2025-12-31"),
                 ("this month", "month", "2026-01-01", "2026-01-31"),
                 ("next month", "month", "2026-02-01", "2026-02-28"))
        for word, precision, start, end in cases:
            for text in (word, word.upper()):
                with self.subTest(text=text):
                    self.assert_period(text, "2026-01-01", precision, start, end)
                    self.assertEqual(TemporalMemory.parse(text, anchor_date="2026-01-01", time_unknown=True),
                                     {"text": text, "precision": "unknown", "eventStart": None, "eventEnd": None})

    def test_explicit_absolute_dates_remain_independent_of_unknown_source_time(self):
        self.assert_period("2024-02-29完成了合成报告", None, "day", "2024-02-29",
                           time_unknown=True)
        self.assert_period("2024年2月完成了合成报告", None, "month", "2024-02-01", "2024-02-29",
                           time_unknown=True)


class RelativeTemporalStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.scope = dict(accountScope=ACCOUNT, chatKey="wechat:private:74001")

    def source(self, number, text, anchor="2026-01-05", unknown=False):
        return dict(subjectId=SUBJECT, sourceId=f"{number:064x}", text=text, originalText=text,
                    observedAt=millis(anchor + "T12:00:00+00:00"), role="user", anchorDate=anchor,
                    timeUnknown=unknown)

    def put(self, claim, records, request="write"):
        result = self.store.remember(dict(self.scope, requestId=request, expectedGeneration=0,
            timeZone="UTC", sourceRecords=validate_source_records(records),
            items=[dict(subjectId=SUBJECT, subject="Synthetic user", kind="event", content=claim,
                        claimText=claim, sourceIds=[record["sourceId"] for record in records])]))
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["memoryIds"]), 1, result)
        return result["memoryIds"][0]

    def view(self, mid):
        return self.store.revalidate(dict(self.scope, memoryIds=[mid], subjectIds=[SUBJECT],
                                          expectedGeneration=0))["items"][0]

    def test_all_requested_expressions_use_source_anchor_and_retain_interval_in_read_apis(self):
        cases = (("前天", "day", "2026-01-03", "2026-01-03"),
                 ("大前天", "day", "2026-01-02", "2026-01-02"),
                 ("昨天", "day", "2026-01-04", "2026-01-04"),
                 ("上周", "week", "2025-12-29", "2026-01-04"),
                 ("上个星期三", "day", "2025-12-31", "2025-12-31"),
                 ("上礼拜天", "day", "2026-01-04", "2026-01-04"),
                 ("上个月", "month", "2025-12-01", "2025-12-31"),
                 ("去年", "year", "2025-01-01", "2025-12-31"),
                 ("前年", "year", "2024-01-01", "2024-12-31"),
                 ("上半年", "half_year", "2026-01-01", "2026-06-30"))
        for index, (word, precision, start, end) in enumerate(cases):
            with self.subTest(word=word):
                self.scope["chatKey"] = f"wechat:private:{74010 + index}"
                claim = f"我{word}完成了合成报告"
                mid = self.put(claim, [self.source(index + 1, claim)])
                view = self.view(mid)
                period = view["temporal"]
                self.assertEqual((period["text"], period["precision"], period["eventStart"], period["eventEnd"]),
                                 (word, precision, start, end))
                self.assertEqual(period["observedAt"], millis("2026-01-05T12:00:00+00:00"))
                recalled = self.store.recall(dict(self.scope, query="合成报告", subjectIds=[SUBJECT],
                                                 timeRange=dict(start=start, end=end)))["items"]
                self.assertEqual([item["id"] for item in recalled], [mid])
                outside = self.store.recall(dict(self.scope, query="合成报告", subjectIds=[SUBJECT],
                    timeRange=dict(start="2023-01-01", end="2023-01-01")))["items"]
                self.assertEqual(outside, [])
                identity = self.store._db.execute("SELECT norm_content FROM memories WHERE id=?", (mid,)).fetchone()[0]
                self.assertTrue(identity.endswith(f"\x1fdate:{start}:{end}"), identity)

    def test_unknown_sources_never_anchor_any_requested_expression(self):
        for index, word in enumerate(RELATIVE_WORDS):
            with self.subTest(word=word):
                self.scope["chatKey"] = f"wechat:private:{74100 + index}"
                claim = f"我{word}完成了合成报告"
                mid = self.put(claim, [self.source(100 + index, claim, unknown=True)])
                view = self.view(mid)
                period = view["temporal"]
                self.assertEqual(period["precision"], "unknown", period)
                self.assertIsNone(period["eventStart"], period)
                self.assertIsNone(period["eventEnd"], period)
                self.assertTrue(view["sourceReferences"][0]["timeUnknown"])
                recalled = self.store.recall(dict(self.scope, query="合成报告", subjectIds=[SUBJECT],
                    timeRange=dict(start="2024-01-01", end="2031-12-31")))["items"]
                self.assertEqual(recalled, [])

    def test_known_support_resolves_and_conflicting_source_anchors_remain_conflict(self):
        claim = "我上周三完成了合成报告"
        for index, order in enumerate(itertools.permutations([
                self.source(200, claim, unknown=True), self.source(201, claim)])):
            with self.subTest(known_order=index):
                self.scope["chatKey"] = f"wechat:private:{74200 + index}"
                mid = self.put(claim, list(order))
                period = self.view(mid)["temporal"]
                self.assertEqual(period["precision"], "day", period)
                self.assertEqual(period["eventStart"], "2025-12-31", period)
                self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)
        records = [self.source(202, claim, "2026-01-05"), self.source(203, claim, "2026-01-12")]
        for index, order in enumerate(itertools.permutations(records)):
            with self.subTest(conflicting_order=index):
                self.scope["chatKey"] = f"wechat:private:{74210 + index}"
                mid = self.put(claim, list(order))
                period = self.view(mid)["temporal"]
                self.assertEqual(period["precision"], "conflict", period)
                self.assertIsNone(period["eventStart"], period)
                self.assertIsNone(period["eventEnd"], period)
                self.assertEqual(len(self.view(mid)["sourceReferences"]), 2)

    def test_only_literal_support_can_supply_anchor_for_new_relative_forms(self):
        claim = "我前年完成了合成报告"
        records = [self.source(210, claim, unknown=True),
                   self.source(211, "另一份已完成的合成报告", "2026-01-05")]
        mid = self.put(claim, records)
        self.assertEqual(self.view(mid)["temporal"]["precision"], "unknown")
        self.assertIsNone(self.view(mid)["temporal"]["eventStart"])


if __name__ == "__main__":
    unittest.main()
