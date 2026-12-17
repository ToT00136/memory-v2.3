import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('memory_planner_v4_test', ROOT/'platform/scripts/memory_planner.py')
planner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = planner
spec.loader.exec_module(planner)


class V4QueryPlannerTests(unittest.TestCase):
    enabled={'retrieval':{'enabled':True}}

    def plan(self,q):return planner.plan_query(q,self.enabled)

    def test_skip_only_exact_greetings_acknowledgements_and_closings(self):
        for q in ['你好','嗯嗯','谢谢','晚安','Hello!']:
            p=self.plan(q);self.assertEqual(p['action'],'skip',q);self.assertEqual(p['limit'],0)
        self.assertNotEqual(self.plan('你好，记得我之前说过什么吗？')['action'],'skip')
        self.assertNotEqual(self.plan('晚安，最近睡眠有点差')['action'],'skip')

    def test_clock_returns_clock_plan_without_ANN_or_memory_search(self):
        p=self.plan('伦敦现在几点？');self.assertEqual((p['action'],p['intent']),('clock','current_time'))
        self.assertEqual(p['candidateLimit'],0);self.assertEqual(p['limit'],0);self.assertEqual(p['timeZone'],'Europe/London');self.assertTrue(p['timeRequested'])
        plain=self.plan('你现在几点？');self.assertEqual(plain['action'],'clock')
        for query in ['今天几号？','今天日期是什么？',"what is today's date?"]:
            self.assertEqual(self.plan(query)['action'],'clock',query)
        self.assertEqual(self.plan('今天几号？今天安排了什么？')['action'],'recall')
        mixed=self.plan('现在几点？我之前说在学什么？');self.assertEqual(mixed['action'],'recall');self.assertEqual(mixed['intent'],'explicit_recall');self.assertTrue(mixed['timeRequested'])

    def test_explicit_recall_uses_bounded_all_type_search(self):
        p=self.plan('你还记得我在学什么吗？');self.assertEqual(p['intent'],'explicit_recall')
        self.assertEqual(set(p['types']),{'profile','event','record'});self.assertEqual(p['limit'],5)

    def test_personal_fact_lookup_is_not_advice_or_unknown_history_assertion(self):
        for q in ['我家宠物叫什么名字？','我学吉他多久了？','我从什么时候开始学吉他？']:
            self.assertEqual(self.plan(q)['intent'],'explicit_recall',q)
        self.assertNotEqual(self.plan('晚餐吃什么比较好？')['intent'],'explicit_recall')
        self.assertTrue(self.plan('我先前学什么，后来又改成什么？')['includeSuperseded'])
        self.assertFalse(self.plan('我同学家宠物叫什么？')['includeSuperseded'])

    def test_historical_state_requires_explicit_past_value_language(self):
        old=self.plan('我更正前学的是什么，后来改成什么？')
        self.assertEqual(old['intent'],'explicit_historical');self.assertTrue(old['includeArchived']);self.assertTrue(old['includeSuperseded'])
        ordinary=self.plan('上次聊天你还记得我学什么吗？')
        self.assertEqual(ordinary['intent'],'explicit_recall');self.assertFalse(ordinary['includeSuperseded'])

    def test_explicit_verbatim_request_enables_small_evidence_budget(self):
        p=self.plan('把你记下的原话原文告诉我。')
        self.assertTrue(p['expandEvidence']);self.assertLessEqual(p['evidenceChars'],800);self.assertLessEqual(p['evidenceLimit'],2)
        source=self.plan('你是根据哪句知道我改学 Go 的？')
        self.assertTrue(source['expandEvidence']);self.assertTrue(source['provenanceRequested'])
        ordinary=self.plan('我之前说过学哪门语言？')
        self.assertFalse(ordinary['expandEvidence'])
        historical=self.plan('我原来学什么，后来改学什么？')
        self.assertTrue(historical['includeSuperseded']);self.assertFalse(historical['expandEvidence'])
        self.assertFalse(self.plan('代码中的“原话是什么”只是示例。')['expandEvidence'])

    def test_implicit_profile_and_event_types_stay_small(self):
        profile=self.plan('晚饭吃什么，我不吃辣。')
        self.assertEqual(profile['intent'],'profile_context');self.assertEqual(profile['types'],['profile','record']);self.assertEqual(profile['limit'],2)
        composite=self.plan('最近晚上加班不做饭了，按我的口味晚饭吃什么？')
        self.assertEqual(composite['intent'],'profile_event_context');self.assertEqual(set(composite['types']),{'profile','event','record'})
        dinner=self.plan('今晚吃什么？')
        self.assertEqual(dinner['intent'],'profile_event_context');self.assertIn('profile',dinner['types']);self.assertLessEqual(dinner['limit'],2)
        event=self.plan('下周和同事的约定是什么？')
        self.assertEqual(event['intent'],'event_context');self.assertEqual(event['types'],['event','record']);self.assertEqual(event['limit'],2)

    def test_unknown_query_is_not_hard_skipped_or_hard_type_filtered(self):
        p=self.plan('接着说说那个事。')
        self.assertEqual(p['action'],'recall');self.assertEqual(p['intent'],'ordinary');self.assertEqual(p['types'],[]);self.assertEqual(p['limit'],2)

    def test_missing_or_disabled_feature_preserves_legacy_as_noop(self):
        self.assertEqual(planner.plan_query('我学什么？',{})['action'],'disabled')
        self.assertEqual(planner.plan_query('我学什么？',{'retrieval':{'enabled':False}})['action'],'disabled')

    def test_all_query_budgets_and_char_limits_are_clamped(self):
        cfg={'retrieval':{'enabled':True,'candidateLimit':900,'implicitLimit':True,'explicitLimit':99,'evidenceLimit':99,'evidenceChars':100000,'minRerankScore':4}}
        p=planner.plan_query('准确原话',cfg)
        self.assertLessEqual(p['candidateLimit'],12);self.assertGreaterEqual(p['candidateLimit'],p['limit'])
        self.assertLessEqual(p['limit'],8);self.assertEqual(p['limit'],2);self.assertLessEqual(p['evidenceLimit'],8);self.assertLessEqual(p['evidenceChars'],4000);self.assertLessEqual(p['minRerankScore'],1)

    def test_empty_oversized_and_wrong_type_queries_are_rejected(self):
        for q in ['',None,3,'x'*4001]:
            with self.assertRaises(ValueError):planner.plan_query(q,self.enabled)


if __name__=='__main__':unittest.main(verbosity=2)
