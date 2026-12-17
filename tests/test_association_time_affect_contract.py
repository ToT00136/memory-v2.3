"""Public-path contract tests for association event time and sourced affect.

These tests intentionally build records through MemoryStore.remember and never
write memory_time, memory_emotions, or source tables directly.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.memory.AssociationRecall import expand_associations
from core.memory.MemoryStore import MemoryStore


ACCOUNT = "a" * 64
SUBJECT = "c" * 64
OTHER_SUBJECT = "d" * 64
CHAT = "wechat:private:99123401"
OTHER_CHAT = "wechat:group:99123401"
NOW = 1_793_117_270_000

EMOTIONS = {
    "sad": (-0.8, 0.6, 0.2, 0.9),
    "excited": (0.9, 0.9, 0.8, 0.9),
    "happy": (0.8, 0.7, 0.7, 0.8),
    "calm": (0.2, 0.2, 0.5, 0.4),
}


class AssociationTimeAffectContractTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / "work" / "evaluation-20261028" / "association-contract"
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.clock = NOW
        self.store = MemoryStore(Path(self.temp.name) / "memory.sqlite3", now=lambda: self.clock)
        self.next_id = 1

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def add(self, phase: str, event_date: str | None = None, *, observed_at: int | None = None,
            emotion: str | None = None, subject: str = SUBJECT, chat: str = CHAT,
            emotion_source: str = "bound", cite_source: bool = True) -> tuple[str, str]:
        number = self.next_id
        self.next_id += 1
        source_id = f"{number:064x}"
        topic = f"星河{phase}"
        date_prefix = f"{event_date} " if event_date else ""
        feeling = {
            "sad": "我当时很难过",
            "excited": "我当时很兴奋",
            "happy": "我当时很开心",
            "calm": "我当时很安心",
        }.get(emotion, "")
        text = f"{date_prefix}{topic}发生了阶段记录；{feeling}".rstrip("；")
        actual_observed = observed_at or self.clock
        item = {
            "subjectId": subject,
            "subject": "实验成员",
            "kind": "event",
            "slot": "project_event",
            "topicKey": topic,
            "content": text,
            "claimText": text,
            "importance": 0.8,
            "confidence": 0.95,
            "sourceIds": [source_id],
        }
        records = []
        if cite_source:
            records.append({"subjectId": subject, "sourceId": source_id,
                            "text": text, "observedAt": actual_observed})
        if emotion:
            valence, arousal, dominance, intensity = EMOTIONS[emotion]
            item["emotion"] = {
                "label": emotion,
                "valence": valence,
                "arousal": arousal,
                "dominance": dominance,
                "intensity": intensity,
                "confidence": 0.95,
                "evidenceText": feeling,
                "sourceId": source_id if emotion_source == "bound" else f"{number + 100:064x}",
            }
        result = self.store.remember({
            "accountScope": ACCOUNT,
            "chatKey": chat,
            "requestId": f"association-contract-{number}",
            "expectedGeneration": self.store.stats({"accountScope": ACCOUNT, "chatKey": chat})["generation"],
            "items": [item],
            "sourceRecords": records,
        })
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("stored"), 1, result)
        return result["memoryIds"][0], source_id

    def recall(self, seed: str, query: str, *, subject: str = SUBJECT,
               chat: str = CHAT) -> dict:
        scope = {"accountScope": ACCOUNT, "chatKey": chat}
        generation = self.store.stats(scope)["generation"]
        return expand_associations(self.store, {
            **scope,
            "subjectIds": [subject],
            "memoryIds": [seed],
            "expectedGeneration": generation,
            "query": query,
            "originalQuery": query,
            "queryBasis": "literal_query",
        }, limit=2)

    @staticmethod
    def link_for(result: dict, memory_id: str) -> dict | None:
        return next((link for link in result["links"] if link["memoryId"] == memory_id), None)

    def test_01_dated_successor_is_returned_as_event_after(self):
        seed, _ = self.add("阶段A", "2026-01-10")
        successor, _ = self.add("阶段B", "2026-01-20")
        result = self.recall(seed, "星河阶段后来有什么进展？")
        link = self.link_for(result, successor)
        self.assertIsNotNone(link, result)
        self.assertEqual((link["relation"], link["timeBasis"]), ("after", "event"))

    def test_02_dated_predecessor_is_not_returned_for_after_query(self):
        seed, _ = self.add("阶段B", "2026-01-20")
        predecessor, _ = self.add("阶段A", "2026-01-10")
        result = self.recall(seed, "星河阶段后来有什么进展？")
        self.assertIsNone(self.link_for(result, predecessor), result)

    def test_03_dated_predecessor_is_returned_as_event_before(self):
        seed, _ = self.add("阶段B", "2026-01-20")
        predecessor, _ = self.add("阶段A", "2026-01-10")
        result = self.recall(seed, "星河阶段之前发生了什么？")
        link = self.link_for(result, predecessor)
        self.assertIsNotNone(link, result)
        self.assertEqual((link["relation"], link["timeBasis"]), ("before", "event"))

    def test_04_dated_successor_is_not_returned_for_before_query(self):
        seed, _ = self.add("阶段A", "2026-01-10")
        successor, _ = self.add("阶段B", "2026-01-20")
        result = self.recall(seed, "星河阶段之前发生了什么？")
        self.assertIsNone(self.link_for(result, successor), result)

    def test_05_equal_event_dates_do_not_count_as_after(self):
        seed, _ = self.add("阶段A", "2026-01-10")
        same_day, _ = self.add("阶段B", "2026-01-10")
        result = self.recall(seed, "星河阶段后来发生了什么？")
        self.assertIsNone(self.link_for(result, same_day), result)

    def test_06_event_overlap_does_not_count_as_after(self):
        # Month precision is a real interval from the public text parser;
        # the candidate day falls inside that interval.
        seed, _ = self.add("阶段A", "2026年1月")
        same_day, _ = self.add("阶段B", "2026-01-20")
        result = self.recall(seed, "星河阶段后来发生了什么？")
        self.assertIsNone(self.link_for(result, same_day), result)

    def test_07_event_dates_override_opposite_observation_order(self):
        seed, _ = self.add("阶段A", "2026-01-10", observed_at=NOW + 20_000)
        successor, _ = self.add("阶段B", "2026-01-20", observed_at=NOW + 10_000)
        result = self.recall(seed, "星河阶段后来有什么进展？")
        link = self.link_for(result, successor)
        self.assertIsNotNone(link, result)
        self.assertEqual(link["timeBasis"], "event")

    def test_08_both_event_dates_missing_use_observed_basis_when_directional(self):
        seed, _ = self.add("阶段A", observed_at=NOW)
        candidate, _ = self.add("阶段B", observed_at=NOW - 86_400_000)
        result = self.recall(seed, "星河阶段后续怎么样？")
        link = self.link_for(result, candidate)
        self.assertIsNotNone(link, result)
        self.assertEqual(link["timeBasis"], "observed")
        self.assertEqual(link["relation"], "nearby_observations")
        self.assertEqual(link["axes"]["time"]["basis"], "observed")
        self.assertLessEqual(link["score"], 0.2)

    def test_09_seed_event_date_missing_uses_observed_fallback(self):
        seed, _ = self.add("阶段A", observed_at=NOW)
        candidate, _ = self.add("阶段B", "2026-01-20", observed_at=NOW - 86_400_000)
        link = self.link_for(self.recall(seed, "星河阶段后来怎么样？"), candidate)
        self.assertIsNotNone(link)
        self.assertEqual((link["timeBasis"], link["relation"]), ("observed", "nearby_observations"))

    def test_10_candidate_event_date_missing_uses_observed_fallback(self):
        seed, _ = self.add("阶段A", "2026-01-10", observed_at=NOW)
        candidate, _ = self.add("阶段B", observed_at=NOW - 86_400_000)
        link = self.link_for(self.recall(seed, "星河阶段后来怎么样？"), candidate)
        self.assertIsNotNone(link)
        self.assertEqual((link["timeBasis"], link["relation"]), ("observed", "nearby_observations"))

    def test_11_no_direction_can_use_observed_nearness_without_claiming_event_time(self):
        seed, _ = self.add("阶段A", observed_at=NOW)
        candidate, _ = self.add("阶段B", observed_at=NOW - 86_400_000)
        result = self.recall(seed, "星河阶段的记录有哪些？")
        link = self.link_for(result, candidate)
        self.assertIsNotNone(link, result)
        self.assertEqual((link["timeBasis"], link["relation"]), ("observed", "nearby_observations"))

    def test_12_emotion_change_query_adds_ordered_sourced_contrast(self):
        seed, seed_source = self.add("阶段A", "2026-01-10", emotion="sad")
        later, later_source = self.add("阶段B", "2026-01-20", emotion="excited")
        result = self.recall(seed, "星河项目从难过到兴奋的情绪后来如何变化？")
        link = self.link_for(result, later)
        self.assertIsNotNone(link, result)
        self.assertGreater(link["axes"]["emotionalContrast"]["score"], 0, result)
        self.assertEqual(link["linkType"], "emotional_contrast")
        self.assertEqual(link["timeBasis"], "event")
        recalled = next(item for item in result["items"] if item["id"] == later)
        self.assertEqual(recalled["emotion"]["sourceId"], later_source)
        self.assertNotEqual(seed_source, later_source)

    def test_13_reverse_emotion_order_does_not_claim_forward_change(self):
        seed, _ = self.add("阶段A", "2026-01-10", emotion="sad")
        later, _ = self.add("阶段B", "2026-01-20", emotion="excited")
        result = self.recall(seed, "星河项目从兴奋到难过的情绪后来如何变化？")
        link = self.link_for(result, later)
        self.assertIsNotNone(link, result)
        self.assertNotIn("emotionalContrast", link["axes"])

    def test_19_calm_is_not_the_explicitly_requested_excited_destination(self):
        seed, _ = self.add("阶段A", "2026-01-10", emotion="sad")
        excited, _ = self.add("阶段B", "2026-01-20", emotion="excited")
        calm, _ = self.add("阶段C", "2026-01-21", emotion="calm")
        result = self.recall(seed, "星河项目从难过到兴奋的情绪后来如何变化？")
        self.assertIn(excited, {item["id"] for item in result["items"]})
        self.assertNotIn(calm, {item["id"] for item in result["items"]})

    def test_14_ordinary_progress_query_does_not_add_emotional_axis(self):
        seed, _ = self.add("阶段A", "2026-01-10", emotion="sad")
        later, _ = self.add("阶段B", "2026-01-20", emotion="excited")
        link = self.link_for(self.recall(seed, "星河项目后来进展如何？"), later)
        self.assertIsNotNone(link)
        self.assertNotIn("emotionalContrast", link["axes"])

    def test_15_unmatched_emotion_source_is_not_used_as_evidence(self):
        seed, _ = self.add("阶段A", "2026-01-10", emotion="sad", emotion_source="unbound")
        later, _ = self.add("阶段B", "2026-01-20", emotion="excited")
        result = self.recall(seed, "星河项目从难过到兴奋的情绪后来如何变化？")
        link = self.link_for(result, later)
        self.assertIsNotNone(link, result)
        self.assertNotIn("emotionalContrast", link["axes"])

    def test_16_other_member_fact_cannot_enter_subject_scoped_result(self):
        seed, _ = self.add("阶段A", "2026-01-10", subject=SUBJECT)
        foreign, _ = self.add("阶段B", "2026-01-20", subject=OTHER_SUBJECT)
        result = self.recall(seed, "星河阶段后来有什么进展？", subject=SUBJECT)
        self.assertIsNone(self.link_for(result, foreign), result)

    def test_17_other_chat_fact_cannot_enter_chat_scoped_result(self):
        seed, _ = self.add("阶段A", "2026-01-10", chat=CHAT)
        foreign, _ = self.add("阶段B", "2026-01-20", chat=OTHER_CHAT)
        result = self.recall(seed, "星河阶段后来有什么进展？", chat=CHAT)
        self.assertIsNone(self.link_for(result, foreign), result)

    def test_18_observed_only_weight_is_lower_than_event_time_evidence(self):
        event_seed, _ = self.add("阶段A", "2026-01-10", observed_at=NOW)
        event_later, _ = self.add("阶段B", "2026-01-20", observed_at=NOW - 10 * 86_400_000)
        event_link = self.link_for(self.recall(event_seed, "星河阶段后来怎么样？"), event_later)
        self.assertIsNotNone(event_link)
        self.assertEqual(event_link["timeBasis"], "event")

        observed_seed, _ = self.add("阶段A", observed_at=NOW)
        observed_later, _ = self.add("阶段B", observed_at=NOW - 10 * 86_400_000)
        observed_link = self.link_for(self.recall(observed_seed, "星河阶段后来怎么样？"), observed_later)
        self.assertIsNotNone(observed_link)
        self.assertEqual(observed_link["timeBasis"], "observed")
        self.assertLessEqual(observed_link["score"], 0.2)
        self.assertGreater(event_link["score"], observed_link["score"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
