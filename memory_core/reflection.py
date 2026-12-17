"""Deterministic local consistency rules. Input is trusted, already scoped evidence.

No network or model dependency, source mutation, tool execution, or self approval
is possible here. A result is review guidance, never a new canonical assertion.
The runtime pins the returned source references and rechecks them at consumption.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

RULE_VERSION = 'local-consistency-v2'

_DEADLINE = re.compile(r'(?:截止(?:日期|时间)?|到期(?:日期|时间)?|期限|due(?:\s+date)?|deadline)\s*[:：为是]?\s*(\d{4}-\d{2}-\d{2})(?!\d)', re.I)


def _instant(value):
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if result.tzinfo is None:
                return None
            return int(result.timestamp() * 1000)
        except (ValueError, OverflowError):
            return None
    return value if type(value) is int and value >= 0 else None


class LocalRuleBackend:
    rule_version = RULE_VERSION

    def evaluate(self, memories, *, now_ms, max_candidates=24, working_set=(), ast_references=()):
        """Check bounded structured evidence, retaining uncertainty in every output.

        ``memories`` carry memoryId, subjectId, perspective, kind, content, slot,
        sourceRefs and optional sourceStates, validFrom/validUntil. Source refs
        include role and status only when supplied by a trusted collector.
        ``working_set`` and ``ast_references`` are optional trusted projections;
        absence is reported as unchecked rather than assumed consistent.
        """
        if (type(now_ms) is not int or now_ms < 0 or type(max_candidates) is not int
                or not 1 <= max_candidates <= 96 or not isinstance(memories, (list, tuple))):
            raise ValueError('invalid local rule input')
        selected = list(memories[:96])
        checks = {'sources': 0, 'authorship': 0, 'conflicts': 0, 'deadlines': 0,
                  'workingSet': 0, 'astReferences': 0}
        candidates, seen = [], set()
        by_id = {m['memoryId']: m for m in selected}

        def emit(reason, content, donors):
            donors = sorted(donors, key=lambda m: m['memoryId'])
            identity = (reason, tuple(m['memoryId'] for m in donors))
            if identity in seen:
                return
            seen.add(identity)
            refs = {}
            for donor in donors:
                for ref in donor.get('sourceRefs', []):
                    # Inactive source content is never copied into guidance.
                    if ref.get('status', 'active') != 'active':
                        continue
                    clean = {k: ref[k] for k in ('subjectId', 'sourceId')}
                    refs[(clean['subjectId'], clean['sourceId'])] = clean
            candidates.append({'feature': 'reflection', 'reason': reason, 'content': content,
                'dependencies': [m['memoryId'] for m in donors], 'sourceRefs': list(refs.values()),
                'subjectId': donors[0]['subjectId'], 'perspective': donors[0].get('perspective', 'self'),
                'status': 'pending', 'epistemicStatus': 'inferred', 'confidence': 0.5,
                'ruleVersion': self.rule_version})

        groups = {}
        for memory in selected:
            refs = memory.get('sourceRefs', [])
            checks['sources'] += 1
            if not refs or any(ref.get('status', 'active') != 'active' for ref in refs):
                emit('source_unavailable', '此主张的部分来源已不可用；需复核剩余证据，不能沿用原有支持程度。', [memory])
            active = [ref for ref in refs if ref.get('status', 'active') == 'active']
            checks['authorship'] += 1
            if active and any(ref.get('role', 'unknown') == 'unknown' for ref in active):
                emit('unverified_authorship', '来源作者尚未由可信采集器确认；使用此主张前需要复核。', [memory])
            start, end = _instant(memory.get('validFrom')), _instant(memory.get('validUntil'))
            if start is not None or end is not None:
                checks['deadlines'] += 1
                if start is not None and end is not None and end < start:
                    emit('invalid_validity_interval', '此主张的有效期起止顺序矛盾；需要复核日期。', [memory])
                elif end is not None and end <= now_ms:
                    emit('expired_evidence', '此主张的显式有效期已结束；需确认是否仍然适用。', [memory])
                elif start is not None and start > now_ms:
                    emit('future_evidence', '此主张尚未到显式生效时间；不应当作当前状态。', [memory])
            elif memory.get('kind') in ('commitment', 'event'):
                match = _DEADLINE.search(memory.get('content', ''))
                if match:
                    checks['deadlines'] += 1
                    try:
                        # Date-only deadlines are checked after that UTC date ended.
                        deadline = datetime.fromisoformat(match[1]).replace(tzinfo=timezone.utc).timestamp() * 1000 + 86400000
                    except ValueError:
                        emit('invalid_deadline', '此事项含有无法解析的明确截止日期；需要复核。', [memory])
                    else:
                        if deadline <= now_ms:
                            emit('deadline_review', '此事项记载的截止日期已过去；完成情况尚需来源确认。', [memory])
            if memory.get('slot'):
                key = (memory['subjectId'], memory.get('perspective', 'self'), memory['slot'])
                groups.setdefault(key, []).append(memory)
        for peers in groups.values():
            for index, left in enumerate(peers):
                for right in peers[index + 1:]:
                    checks['conflicts'] += 1
                    if (left.get('content') != right.get('content') and
                            left.get('supersedes') != right['memoryId'] and right.get('supersedes') != left['memoryId']):
                        emit('conflicting_slot', '同一槽位有不同主张，需要复核来源与有效范围。', [left, right])
        for projection in list(working_set)[:96]:
            checks['workingSet'] += 1
            donor = by_id.get(projection.get('memoryId'))
            if donor and (projection.get('content') != donor.get('content') or
                          set(projection.get('evidenceIds', [])) != set(donor.get('evidenceIds', []))):
                emit('working_set_mismatch', '工作集内容或证据引用与当前记忆不一致；需按当前依据重建。', [donor])
        for reference in list(ast_references)[:96]:
            checks['astReferences'] += 1
            donor = by_id.get(reference.get('memoryId'))
            if donor and (reference.get('status') != 'resolved' or
                          reference.get('snapshotId') != reference.get('currentSnapshotId') or
                          reference.get('indexGeneration') != reference.get('currentIndexGeneration')):
                emit('ast_reference_mismatch', '代码引用尚未与当前结构快照核对；需要重新解析后使用。', [donor])
        return {'ruleVersion': self.rule_version, 'candidates': candidates[:max_candidates],
                'checks': checks, 'truncated': len(memories) > 96 or len(candidates) > max_candidates,
                'status': 'complete' if len(memories) <= 96 and len(candidates) <= max_candidates else 'partial'}
