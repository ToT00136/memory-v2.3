import importlib.util
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('memory_api_v4_test',ROOT/'platform/scripts/memory-api.py')
api=importlib.util.module_from_spec(spec);sys.modules[spec.name]=api;spec.loader.exec_module(api)

class V4APIContractTests(unittest.TestCase):
    def test_unconfigured_v3_retrieval_settings_stay_disabled(self):
        v=api.validate_retrieval_settings({'enabled':True})
        self.assertFalse(v['enabled']);self.assertEqual(v['candidateLimit'],12);self.assertEqual(v['timeZone'],'Europe/London')

    def test_v4_budget_defaults_and_timezone_are_accepted(self):
        v=api.validate_retrieval_settings({'retrieval':{'enabled':True},'timeZone':'America/Los_Angeles'})
        self.assertTrue(v['enabled']);self.assertEqual(v['implicitLimit'],2);self.assertEqual(v['explicitLimit'],5)
        self.assertEqual(v['evidenceLimit'],2);self.assertEqual(v['evidenceChars'],800)

    def test_timezone_names_are_validated_before_clock_context(self):
        for z in ['', '../etc/passwd','/etc/localtime','UTC\nINJECT']:
            with self.assertRaises(api.ApiError):api.current_time_context(z)

    def test_current_time_context_returns_utc_instant_and_never_an_event_date(self):
        fixed=datetime(2026,10,26,12,34,56,tzinfo=timezone.utc)
        r=api.current_time_context('Europe/London',now=lambda:fixed)
        self.assertEqual(r,{'timeZone':'Europe/London','currentUtc':'2026-10-26T12:34:56Z'})
        self.assertNotIn('eventTime',r);self.assertNotIn('occurredAt',r)

    def test_timezone_context_accepts_naive_clock_as_utc(self):
        fixed=datetime(2026,10,26,12,34,56)
        self.assertEqual(api.current_time_context('UTC',now=lambda:fixed)['currentUtc'],'2026-10-26T12:34:56Z')

    def test_source_records_are_bounded_schema_checked_and_preserve_text(self):
        a='a'*64;s='b'*64;text='I said “Rust, not Go” because that is the exact quote.'
        out=api.validate_source_records([{'subjectId':a,'sourceId':s,'text':text,'observedAt':1793010000000}])
        self.assertEqual(out[0]['text'],text);self.assertFalse(out[0]['truncated'])
        self.assertEqual(api.validate_source_records(None),None)
        with self.assertRaises(api.ApiError):api.validate_source_records([{'subjectId':a,'sourceId':s,'text':'','observedAt':1}])
        with self.assertRaises(api.ApiError):api.validate_source_records([{'subjectId':a,'sourceId':s,'text':'quoted','observedAt':True}])
        with self.assertRaises(api.ApiError):api.validate_source_records([{'subjectId':a,'sourceId':s,'text':'x'*1201,'observedAt':1}])

    def test_source_count_and_total_chars_are_bounded(self):
        a='a'*64;records=[{'subjectId':a,'sourceId':format(i,'064x'),'text':'x'*1000,'observedAt':1} for i in range(9)]
        with self.assertRaises(api.ApiError):api.validate_source_records(records)
        with self.assertRaises(api.ApiError):api.validate_source_records(records[:8]+[{'subjectId':a,'sourceId':'f'*64,'text':'a','observedAt':1}])

    def test_selector_and_subject_scope_inputs_fail_closed(self):
        self.assertEqual(api.validate_subject_ids(['A'*64]),['a'*64])
        for v in [None,'a'*64,[],['x'*64]]:
            with self.assertRaises(api.ApiError):api.validate_subject_ids(v)
        self.assertIsNone(api.validate_subject_ids(None,allow_absent=True))
        self.assertEqual(api.validate_subject_ids(['A'*64]),['a'*64])


if __name__=='__main__':unittest.main(verbosity=2)
