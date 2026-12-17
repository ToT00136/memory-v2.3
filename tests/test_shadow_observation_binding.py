"""Cold event observation is separate from literal-profile completeness."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from copy import deepcopy
import unittest

from core.memory.MemoryStore import MemoryStore
from core.memory.ResidentIdentity import bind_result, physical_binding

A, S, CHAT = 'a' * 64, 'b' * 64, 'wechat:private:123'
BODY = {'accountScope': A, 'chatKey': CHAT, 'subjectIds': [S], 'query': '星河项目'}


class ShadowObservationBindingTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:')
        self.addCleanup(self.store.close)
        self.store.remember({**BODY, 'requestId': 'cold-event', 'expectedGeneration': 0,
            'items': [{'subjectId': S, 'subject': '用户', 'kind': 'event',
                'slot': 'project_stage', 'content': '星河项目完成复审。', 'sourceIds': ['c' * 64]}],
            'sourceRecords': [{'subjectId': S, 'sourceId': 'c' * 64,
                'text': '星河项目完成复审。', 'observedAt': self.store.now()}]})

    def test_event_has_scoped_cold_observation_but_no_profile_admission(self):
        result = self.store.recall(BODY)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['residentBindings'], {})
        binding = result['observationBinding']
        self.assertEqual(binding['purpose'], 'shadow_observation')
        self.assertEqual(binding['identityBinding'], result['readIdentity'])
        self.assertEqual(binding['physicalScopeBinding'],
                         physical_binding(A, CHAT, [S], 'shadow_observation'))
        self.assertEqual(binding['generation'], result['generation'])
        self.assertNotIn('coverage', result)
        self.assertNotIn('complete', binding)

    def test_noncanonical_rows_and_old_generation_cannot_carry_observation(self):
        result = self.store.recall(BODY)
        for field, value in [('content', 'invented event'), ('subjectId', 'd' * 64)]:
            with self.subTest(field=field):
                changed = deepcopy(result)
                changed['items'][0][field] = value
                self.assertIsNone(bind_result(self.store, BODY, changed)['observationBinding'])
        changed = {**result, 'generation': result['generation'] + 1}
        self.assertIsNone(bind_result(self.store, BODY, changed)['observationBinding'])


if __name__ == '__main__':
    unittest.main()
