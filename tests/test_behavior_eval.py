import unittest
from tests.experiments.behavior_eval import run


class BehaviorReportingTests(unittest.TestCase):
    def test_report_separates_stages_and_does_not_average_away_hard_failures(self):
        report=run()
        self.assertFalse(report['isLongMemEvalResult'])
        self.assertEqual(report['extraction']['status'],'not_measured')
        self.assertEqual(report['naturalContinuationQuality']['status'],'not_measured')
        self.assertTrue(all(r['answer']['status']=='not_run' for r in report['cases']))
        self.assertNotIn('accuracy',report)
        self.assertEqual(report['hardFailures']['sameNameIdentityLeaks'],0)
        self.assertEqual(report['hardFailures']['unnecessaryHistoryInjections'],0)

    def test_ungrounded_fake_answers_are_counted_separately(self):
        report=run(lambda query,items:'虚构且无证据的答案')
        self.assertGreater(report['hardFailures']['fakeAnswerUngrounded'],0)
        self.assertTrue(all(r['answer']['status']=='fake_provider' for r in report['cases']))
        self.assertTrue(all(r['answer']['quality']=='not_measured' for r in report['cases']))
