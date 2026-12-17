"""Only synthetic fixtures; the private corpus is never needed by unittest."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('scenario_harness',Path(__file__).parent/'scenario'/'run_scenarios.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class ScenarioHarnessTests(unittest.TestCase):
    def test_redactor(self):
        secrets=['password: synthetic-pass','密码是 synthetic-pass','sk-synthetickey123456','ghp_synthetic123456','AKIA1234567890123456','person@example.org','13812345678','+44 7700 900123','212-555-0199','token=synthetic-token']
        for value in secrets:
            with self.subTest(value=value):self.assertEqual(m.redact(value),'[REDACTED]')
            self.assertEqual(m.redact(m.redact(value)),m.redact(value))
        self.assertEqual(m.redact('普通学习偏好'),'普通学习偏好')

    def test_embedded_markdown_is_not_a_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'Cursor').mkdir()
            (p/'Cursor'/'example.md').write_text('### 1. 👤 用户\nhello\n### 2. 🤖 助手\n```markdown\n### 1. 👤 用户\nfake\n```\n<details><summary>tool</summary>\n### 3. 👤 用户\nfake\n</details>', encoding='utf-8')
            obs,_,_=m.parse_pack(p)
            self.assertEqual([o['role'] for o in obs],['user','assistant'])
            self.assertEqual(len({o['sourceId'] for o in obs}),2)

    @unittest.skipUnless(shutil.which('node'),'Node unavailable')
    def test_session_revocation_preserves_independently_supported_memory(self):
        with tempfile.TemporaryDirectory(prefix='scenario-shared-fixture-') as tmp:
            root=Path(tmp);pack=root/'pack'
            for folder in ('Cursor','Deepseek'):
                (pack/folder).mkdir(parents=True)
                (pack/folder/'session.md').write_text('# Synthetic\n| 文件时间 | 2026-11-01 12:00:00 |\n### 1. 👤 用户\n我喜欢简短回复\n', encoding='utf-8')
            cases=root/'cases';cases.mkdir()
            (cases/'cases.json').write_text(json.dumps([{'id':'privacy','category':'privacy'}]), encoding='utf-8')
            metrics=m.run(pack,cases,root/'out',synthetic=True)
            revoked=next(c for c in metrics['cases'] if c['id']=='revoke_session')
            self.assertTrue(revoked['passed'],revoked)
            self.assertEqual((revoked['detail']['survivingAffectedFacts'],revoked['detail']['facts']),(1,1))
            self.assertEqual((revoked['detail']['remainingSourceLinks'],revoked['detail']['remainingSourceRecords']),(0,0))

    @unittest.skipUnless(shutil.which('node'),'Node unavailable')
    def test_synthetic_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix='scenario-fixture-') as tmp:
            root=Path(tmp);pack=root/'pack';(pack/'Cursor').mkdir(parents=True)
            (pack/'Deepseek').mkdir()
            (pack/'Cursor'/'session.md').write_text('# Synthetic\n| 文件时间 | 2026-11-01 12:00:00 |\n\n### 1. 👤 用户\n\n我通常不允许助手修改文件，必须先获得许可\n\n### 2. 🤖 助手\n\n我喜欢蓝色\n\n### 3. 👤 用户\n\n我喜欢简短回复\n', encoding='utf-8')
            (pack/'Deepseek'/'secret.md').write_text('# Synthetic\n| 创建时间 | 2026-11-02 12:00:00 |\n### 1. 👤 用户\n密码是 synthetic-pass\n', encoding='utf-8')
            obs,audit,secrets=m.parse_pack(pack)
            self.assertEqual([o['role'] for o in obs],['user','assistant','user','user'])
            self.assertTrue(secrets);self.assertNotIn('synthetic-pass',json.dumps(obs))
            cases=root/'cases';cases.mkdir()
            (cases/'cases.json').write_text(json.dumps([
                {'id':'own','category':'extraction','sourceId':obs[0]['sourceId'],'contains':'禁止修改文件','expected':True},
                {'id':'assistant','category':'boundary','sourceId':obs[1]['sourceId'],'expected':False},
                {'id':'recall','category':'recall','query':'用户对修改文件的要求是什么','contains':'禁止修改文件'},
                {'id':'exact-recall','category':'recall','query':'修改文件','contains':'禁止修改文件'},
                {'id':'privacy','category':'privacy'}]), encoding='utf-8')
            metrics=m.run(pack,cases,root/'out',synthetic=True)
            self.assertEqual(metrics['importErrors'],{})
            self.assertTrue(metrics['privacy']['passed'])
            self.assertTrue(all(c['passed'] for c in metrics['cases'] if c['category'] != 'recall'),metrics['cases'])
            self.assertTrue(next(c for c in metrics['cases'] if c['id']=='exact-recall')['passed'])
            forgotten=next(c for c in metrics['cases'] if c['id']=='forget_subject')['detail']
            self.assertTrue(forgotten['rawSourcesUnchanged'])
            self.assertGreater(forgotten['remainingSourceRecords'],0)
            self.assertEqual((forgotten['remainingSourceLinks'],forgotten['facts'],forgotten['recallHits']),(0,0,0))
            revoked=next(c for c in metrics['cases'] if c['id']=='revoke_session')['detail']
            self.assertEqual((revoked['remainingSourceLinks'],revoked['remainingSourceRecords']),(0,0))
            self.assertEqual(len(metrics['cases']),9) # Evaluation failures remain reportable.
            self.assertTrue((root/'out'/'failures.md').exists())
            self.assertEqual(json.loads((root/'out'/'metrics.json').read_text(encoding='utf-8'))['importErrors'],{})
