"""Offline journal -> Store correction fixture shared by Python and Node tests."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal

ACCOUNT = 'a' * 64
SUBJECT = 'b' * 64
SOURCE = 'c' * 64
NOW = 1_800_000_000_000

# These repros exercise the original wording, not an extractor's narrowed claim.
# Keep the same cases available to Python and Node's real journal/store bridge.
CONDITIONAL_CORRECTION_CASES = (
    '万一我说错了，其实我不喜欢辣味。',
    '倘若我说错了，其实我不喜欢辣味。',
    '要不是我说错了，其实我不喜欢辣味。',
    '假使我说错了，更正：我不喜欢辣味。',
    '即使我说错了，更正：我不喜欢辣味。',
    '哪怕我说错了，更正：我不喜欢辣味。',
    '如若我说错了，更正：我不喜欢辣味。',
    '要是我记错了的话，更正：我不喜欢辣味。',
    '要是…的话，更正：我不喜欢辣味。',
    '倘使我说错了，更正：我不喜欢辣味。',
    '假若我说错了，更正：我不喜欢辣味。',
    '即便我说错了，更正：我不喜欢辣味。',
    '若是我说错了，更正：我不喜欢辣味。',
    '若非我说错了，更正：我不喜欢辣味。',
    '纵使我说错了，更正：我不喜欢辣味。',
    '纵然我说错了，更正：我不喜欢辣味。',
)


def apply_case(text, candidate, *, persisted_text=None, excerpt=None):
    store = MemoryStore(':memory:', now=lambda: NOW)
    try:
        scope = {'accountScope': ACCOUNT, 'chatKey': 'wechat:private:12345'}
        item = {'subjectId': SUBJECT, 'subject': '用户', 'kind': 'preference',
                'slot': 'diet_preference', 'content': '用户喜欢辣味',
                'sourceIds': ['d' * 64], 'claimText': '我喜欢辣味。'}
        previous = store.remember({**scope, 'requestId': 'old', 'expectedGeneration': 0,
                                   'items': [item], 'sourceRecords': [{
                                       'subjectId': SUBJECT, 'sourceId': 'd' * 64,
                                       'text': '我喜欢辣味。', 'observedAt': NOW}]})['memoryIds'][0]
        if persisted_text is not None:
            # Seed the immutable original of the correction source via an
            # ordinary separate fact, then attempt to replay changed wording.
            store.remember({**scope, 'requestId': 'persist-source', 'expectedGeneration': 0,
                            'items': [{**item, 'content': '用户喜欢咖啡', 'sourceIds': [SOURCE]}],
                            'sourceRecords': [{'subjectId': SUBJECT, 'sourceId': SOURCE,
                                               'text': persisted_text, 'observedAt': NOW}]})
        journal = WriteJournal(store)
        observation = {'subjectId': SUBJECT, 'subject': '用户', 'sourceId': SOURCE,
                       'text': text, 'sourceText': text, 'at': NOW, 'role': 'user'}
        journal.enqueue({**scope, 'requestId': 'correction', 'expectedGeneration': 0,
                         'subjectIds': [SUBJECT], 'sourceIds': [SOURCE],
                         'text': text, 'observations': [observation]})
        claim = journal.claim({**scope, 'workerId': 'fixture'})['items'][0]
        selected = {**candidate, 'subjectId': SUBJECT, 'sourceIds': [SOURCE], 'subject': '用户'}
        if selected.get('supersedes'):
            selected['supersedes'] = previous
        record = {'subjectId': SUBJECT, 'sourceId': SOURCE, 'text': excerpt or text,
                  'observedAt': NOW, 'role': 'user'}
        if excerpt is not None:
            record.update(originalText=text, originalLength=len(text), sourceStart=text.index(excerpt))
        response = store.remember({**scope, 'requestId': claim['requestId'], 'expectedGeneration': 0,
                                   'writeJobId': claim['jobId'], 'writeLeaseToken': claim['leaseToken'],
                                   'items': [selected], 'sourceRecords': [record]})
        return {'response': response,
                'oldActive': store._db.execute('SELECT active FROM memories WHERE id=?', (previous,)).fetchone()[0],
                'edges': store._db.execute('SELECT count(*) FROM memory_supersessions').fetchone()[0],
                'jobStatus': journal.status({**scope, 'jobId': claim['jobId']})['status']}
    finally:
        store.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--cases']:
        print(json.dumps(CONDITIONAL_CORRECTION_CASES, ensure_ascii=False))
    else:
        payload = json.load(sys.stdin)
        print(json.dumps(apply_case(**payload), ensure_ascii=False))
