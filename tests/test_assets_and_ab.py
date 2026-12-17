from pathlib import Path
import tempfile
import unittest
import json
import os
import sys
from unittest.mock import patch

from core.memory.DenseRecall import OnnxEmbedder
from core.memory.StoreFileLock import StoreFileLock, StoreFileLockError
from scripts.relocate_assets import relocate, rollback
from tests.experiments.semantic_ab import ROOT, QUERIES, FACTS
from core.utf8_io import run_utf8


class AssetsAndAblationTests(unittest.TestCase):
    def test_external_isolated_interpreter_bootstrap_finds_checkout_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            result=run_utf8([sys.executable,'-I','-S',str(ROOT/'scripts/bootstrap.py'),'memory_service','--help'],
                            cwd=directory,capture_output=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('--resource-dir',result.stdout)

    def test_owned_synthetic_test_root_is_cleaned_on_process_exit(self):
        env={k:v for k,v in os.environ.items() if k!='MEMORY_TEST_RUN_ROOT'}
        code="import tests,tempfile,json; leaked=tempfile.TemporaryDirectory(); print(json.dumps(tempfile.gettempdir()))"
        result=run_utf8([sys.executable,'-c',code],env=env,cwd=ROOT,capture_output=True,check=True,timeout=15)
        owned=Path(json.loads(result.stdout))
        self.assertTrue(owned.name.startswith('unittest-'))
        self.assertFalse(owned.exists())

    def test_query_instruction_is_not_added_to_passages(self):
        embedder=object.__new__(OnnxEmbedder)
        with patch.object(embedder,'encode',side_effect=lambda texts:texts):
            self.assertEqual(embedder.encode_queries(['合成查询']),['为这个句子生成表示以用于检索相关文章：合成查询'])
            self.assertEqual(embedder.encode(['合成原文']),['合成原文'])
            self.assertEqual(embedder.encode_queries(['合成查询'],instruction=''),['合成查询'])

    def test_ab_cases_are_paired_with_positive_and_abstention_labels(self):
        self.assertEqual(len(QUERIES),36)
        self.assertEqual(sum(label is None for _,label in QUERIES),12)
        self.assertTrue(all(label is None or 0 <= label < len(FACTS) for _,label in QUERIES))

    def test_only_allowlisted_synthetic_assets_move_and_rollback(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'runtime/test-data') as directory:
            base=Path(directory);source=base/'source';source.mkdir();destination=base/'assets'
            for name in ('models','runtime/python313','runtime/vendor313','runtime/model-manager'):
                (source/name).mkdir(parents=True,exist_ok=True)
                (source/name/'synthetic.txt').write_text('synthetic',encoding='utf-8')
            plan=relocate(source,destination)
            self.assertEqual(plan['status'],'dry-run');self.assertFalse(destination.exists())
            self.assertNotIn('runtime/model-manager',plan['paths'])
            journal=source/'synthetic-relocation.json'
            relocate(source,destination,apply=True,journal=journal)
            self.assertNotIn('platform/state',plan['paths'])
            self.assertTrue((source/'runtime/model-manager/synthetic.txt').exists())
            self.assertFalse((source/'models').exists())
            self.assertEqual(rollback(journal)['status'],'rolled-back')
            self.assertTrue((source/'models/synthetic.txt').exists())

    def test_relocation_rejects_overlap_and_overwrite(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'runtime/test-data') as directory:
            base=Path(directory);source=base/'source';(source/'models').mkdir(parents=True)
            with self.assertRaises(ValueError):relocate(source,source/'nested')
            (base/'destination/models').mkdir(parents=True)
            with self.assertRaises(ValueError):relocate(source,base/'destination')

    def test_abandoned_lock_release_failure_is_observable(self):
        lock=StoreFileLock(None)
        with patch.object(lock,'close',side_effect=StoreFileLockError('synthetic release failure')):
            with self.assertWarns(RuntimeWarning):lock.__del__()
