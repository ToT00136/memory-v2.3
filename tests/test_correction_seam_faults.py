"""Offline checks for source-local correction authority; no Store or providers."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest
from core.memory.SourceAssessment import assess_source


class CorrectionSeamFaults(unittest.TestCase):
    def test_selected_value_cannot_borrow_authority_from_question_or_hedge(self):
        for source in ['可能现在明确按不喜欢辣味来记。', '现在明确按不喜欢辣味来记？']:
            with self.subTest(source=source):
                result = assess_source('用户不喜欢辣味', source)
                self.assertTrue(not result['eligible'] or result['uncertain'])

    def test_truncated_correction_does_not_revive_rejected_object(self):
        for source in ['不是Rust，', '我说的不是Rust，是', '不是Rust，是“我学习Go']:
            with self.subTest(source=source):
                self.assertFalse(assess_source('用户学习Rust', source)['eligible'])
