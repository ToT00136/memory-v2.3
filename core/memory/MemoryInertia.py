"""Cognitive memory inertia: retrieval history that resists forgetting.

The default store model is single-directional decay — `relevance_decay()` only
ever goes down with age. This module adds the opposite force in a bounded way:

    a memory that keeps being recalled, restated by the user, and re-encountered
    in distinct contexts gets a longer effective half-life, so it decays slower.

Design boundaries (these are the whole point — read them before changing anything)
--------------------------------------------------------------------------------
1. **Inertia changes the half-life, never the content.** A memory strengthened by
   repeated recall is not made "more true". `confidence`, `importance` and the
   stored text are untouched. Inertia only slows the clock.
2. **It is bounded.** Inertia saturates logarithmically and the half-life extension
   has a hard ceiling (`max_multiplier`, default 3.0 → at most 4× the base life).
   A frequently recalled memory can never become immortal, and can never outrank a
   fresher memory on recency alone.
3. **Self-feedback is suppressed.** Assistant output that echoes a memory carries
   negative weight: without this, a model that keeps citing its own summary would
   inflate its own memories forever (the classic echo chamber failure). Only user
   restatement (`restated`) and distinct retrieval contexts (`contexts`) are
   treated as positive evidence of the memory actually mattering.
4. **Off by default.** `enabled=False` leaves `relevance_decay()` behaviour byte
   for byte unchanged, so existing callers and tests are unaffected.
5. **It dies with the memory.** The ledger has `ON DELETE CASCADE` to `memories`,
   so `forget()` removes it. Inertia is metadata about a memory, not a fact, and
   it is never resurrected by replaying a batch.

Why not just add a score bonus instead of stretching the half-life?
------------------------------------------------------------------
A score bonus would make a hot memory win immediately and forever, and it would
have to be re-tuned whenever ranking weights change. Extending the half-life keeps
every existing ranking term intact and expresses the intended semantics directly:
"this memory fades more slowly", not "this memory is more relevant right now".
"""

from __future__ import annotations

import json
import math
import time

# Weight per signal. Negative weight on self_outputs is deliberate: see boundary 3.
DEFAULT_WEIGHTS = {
    "restated": 1.0,
    "contexts": 0.6,
    "recalls": 0.2,
    "self_outputs": -0.35,
}

# Maximum number of distinct context keys remembered per memory. Prevents the
# ledger from growing without bound on a long-lived chat.
MAX_CONTEXTS = 12

# Restatement matching. A restatement is the strongest inertia signal we accept, so
# the matcher is deliberately dumb and conservative: character trigram overlap, no
# model. A false match inflates the wrong memory forever and nothing downstream can
# tell it apart from a right one.
#
# The two rules are not equally trustworthy, so they do not share a threshold:
#   * containment ("the fact appears verbatim inside this message") is near-proof;
#   * bare trigram overlap is a similarity guess, and a guess that scores 0.57 on
#     "我每天喝手冲咖啡" vs "我每天喝手冲茶" is exactly the failure we must not ship.
# Hence TRIGRAM_ONLY_THRESHOLD sits far above the caller-facing floor.
MIN_RESTATEMENT_CHARS = 6
RESTATEMENT_THRESHOLD = 0.55
TRIGRAM_ONLY_THRESHOLD = 0.78
# A restatement says roughly the same amount of thing. Three times the length means
# the message merely mentions it, which is not a re-assertion.
LENGTH_RATIO_LIMIT = 0.6

# Contradiction detection. "I don't like coffee any more" is the opposite of a
# restatement: boosting the old claim there would fight the user's own correction.
# These tokens are checked on the *message* only, and only when the stored fact does
# not already carry one — a negated fact being negated again is agreement, not conflict.
NEGATION_TOKENS = ("不喜欢", "不想", "不再", "不用", "不爱", "不喝", "不吃", "不去", "不学",
                   "不玩", "不做", "不", "没", "别", "停止", "戒", "改成", "换成")
CONTRADICTION_THRESHOLD = 0.45
# Below this the two texts are simply about different things; a stray 不 in an
# unrelated sentence must not be reported as a correction.
CONTRADICTION_FLOOR = 0.15


def trigrams(text):
    """Character trigrams. Chinese has no word boundaries, so n-grams beat tokens."""
    norm = " ".join(str(text or "").casefold().split())
    if len(norm) < 3:
        return set()
    return {norm[index : index + 3] for index in range(len(norm) - 2)}


def trigram_overlap(left, right):
    """Jaccard over character trigrams, in [0, 1].

    Symmetric, and therefore length-sensitive: a short fact inside a long message
    scores low even when every part of it is present. Use `overlap_coefficient` when
    the question is "is the short thing inside the long thing".
    """
    a, b = trigrams(left), trigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def overlap_coefficient(left, right):
    """|A ∩ B| / min(|A|, |B|) — "is the shorter text contained in the longer one".

    The right measure for contradiction detection, where a stored fact is often much
    shorter than the message correcting it. Jaccard would drown it in the message's own
    vocabulary and report nothing.
    """
    a, b = trigrams(left), trigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def ensure_schema(db) -> None:
    """Create the inertia ledger. Caller owns the connection transaction."""
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS memory_inertia(
          memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
          account TEXT NOT NULL,
          chat TEXT NOT NULL,
          subject_id TEXT NOT NULL,
          recalls INTEGER NOT NULL DEFAULT 0,
          restated INTEGER NOT NULL DEFAULT 0,
          self_outputs INTEGER NOT NULL DEFAULT 0,
          contexts TEXT NOT NULL DEFAULT '[]',
          last_recalled_at INTEGER,
          updated_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS memory_inertia_scope
          ON memory_inertia(account,chat,subject_id);
        """
    )


def raw_inertia(recalls, restated, self_outputs, contexts, weights=None):
    """Unbounded weighted evidence. Always >= 0 so inertia can only ever slow decay."""
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: float(v) for k, v in weights.items() if k in DEFAULT_WEIGHTS})
    value = (
        w["restated"] * max(0, int(restated))
        + w["contexts"] * max(0, int(contexts))
        + w["recalls"] * max(0, int(recalls))
        + w["self_outputs"] * max(0, int(self_outputs))
    )
    return max(0.0, value)


def inertia_strength(raw, gain=1.0):
    """Logarithmically saturating strength. 0 evidence -> 0 strength, growth flattens."""
    return float(gain) * math.log1p(max(0.0, float(raw)))


def half_life_multiplier(inertia, max_multiplier=3.0):
    """Saturating multiplier in [1.0, 1.0 + max_multiplier].

    `1 - exp(-inertia)` approaches 1 without ever reaching it, so the ceiling is
    strict: a memory with enormous inertia still gets `1 + max_multiplier` at most.
    """
    cap = float(max_multiplier)
    if cap <= 0:
        return 1.0
    return 1.0 + cap * (1.0 - math.exp(-max(0.0, float(inertia))))


def effective_half_life(base_half_life, inertia, max_multiplier=3.0):
    base = float(base_half_life)
    if base <= 0:
        raise ValueError("base_half_life must be positive")
    return base * half_life_multiplier(inertia, max_multiplier)


def effective_decay(age_days, base_half_life, inertia, *, stable=False, max_multiplier=3.0):
    """Drop-in replacement for `relevance_decay` that honours inertia.

    With `inertia == 0` this is exactly `exp(-ln2 * age / base_half_life)`, which is
    what `relevance_decay` computes. `stable` memories (profiles, commitments) still
    return 1.0 unconditionally — inertia must not change their contract.
    """
    if stable:
        return 1.0
    half_life = effective_half_life(base_half_life, inertia, max_multiplier)
    return math.exp(-math.log(2) * (max(0.0, float(age_days)) / half_life))



from core.memory.CognitiveSupport import eligible,snapshot,canonical,digest,recall_sources
from core.memory.CognitiveSupport import normalize_perspective
import re

class MemoryInertia:
    SIGNALS=('recall','restated','self_output')
    def __init__(self,store,settings=None):
        self.store=store;self.config=dict(settings or {});self.enabled=self.config.get('enabled') is True
        self.max_multiplier=self.config.get('maxMultiplier',3.0)
        if type(self.max_multiplier) not in (int,float) or not math.isfinite(self.max_multiplier) or not 0<=self.max_multiplier<=20:raise ValueError('invalid maxMultiplier')
        self.gain=1.0;self.weights=None
        with store._lock:
            ensure_schema(store._db)
            columns={r[1] for r in store._db.execute('PRAGMA table_info(memory_inertia)')}
            for name,definition in (('perspective',"TEXT NOT NULL DEFAULT 'self'"),('memory_basis',"TEXT"),('events',"TEXT NOT NULL DEFAULT '[]'")):
                if name not in columns:store._db.execute('ALTER TABLE memory_inertia ADD COLUMN '+name+' '+definition)
            store._db.commit()

    def reinforcement_admission(self,account,chat,memory_id,subject_id=None,*,
                                perspective='self',expected_generation=None):
        """Read-only eligibility for counters, independent of normal recall.

        Incomplete provenance may still be recalled under legacy rules. It must
        remain pending review until its persisted authorship is known; neither
        recall history nor the current speaker supplies the missing role.
        Known assistant/system/third-party roles retain their existing signal
        semantics. This decision does not authorize public factual restatement.
        """
        if not isinstance(memory_id,str) or not 1<=len(memory_id)<=128:
            raise ValueError('bounded memory_id required')
        if subject_id is not None and (not isinstance(subject_id,str) or re.fullmatch('[0-9a-fA-F]{64}',subject_id) is None):
            raise ValueError('canonical subject_id required')
        if subject_id is not None:subject_id=subject_id.lower()
        perspective=normalize_perspective(perspective)
        with self.store._lock:
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
            generation=current[0] if current else 0
            result={'memoryId':memory_id,'allowed':False,'reason':'not_current_or_supported',
                    'state':'rejected','generation':generation,'memoryBasis':None,
                    'sourceIds':[],'evidence':False}
            if expected_generation is not None and (type(expected_generation) is not int or expected_generation!=generation):
                return dict(result,reason='stale_generation')
            memory=snapshot(self.store,account,chat,memory_id,perspective,subject_id)
            if memory is None or (memory['claim'] or {}).get('claim_state','current')!='current':
                return result
            sources=recall_sources(self.store,account,chat,memory_id,memory['subject_id'],perspective)
            if not sources:return dict(result,reason='invalid_source')
            # Keep role/extent binding specific to inertia: gestalt has its own
            # source-proof revision contract and stable hypothesis identity.
            result.update(memoryBasis=digest([memory['basis'],sources]),
                          sourceIds=[source['source_id'] for source in sources])
            if any(source['record'] is None or source['record'].get('role') in (None,'unknown') for source in sources):
                return dict(result,reason='unknown_source_role',state='pending-review')
            return dict(result,allowed=True,reason='validated_provenance',state='eligible')

    def public_admission(self,account,chat,memory_id,subject_id=None,*,
                         perspective='self',expected_generation=None,query='',
                         observations=None,memory_basis=None):
        """Check public use against current user evidence, never inertia counters.

        This read grants no factual confidence and records no new signal. The
        returned basis binds source authorship as well as canonical content, so a
        cached admission must be checked again before another answer step.
        ``observations`` contains current user messages with their subject IDs;
        it only suppresses old claims while asynchronous extraction catches up.
        """
        from core.memory.SourceAssessment import (assess_source,has_uncertainty,style_compatible,
                                                   QUOTES,CONDITIONAL,SELF_REPORT,THIRD)
        if not isinstance(memory_id,str) or not 1<=len(memory_id)<=128:
            raise ValueError('bounded memory_id required')
        if subject_id is not None and (not isinstance(subject_id,str) or re.fullmatch('[0-9a-fA-F]{64}',subject_id) is None):
            raise ValueError('canonical subject_id required')
        if subject_id is not None:subject_id=subject_id.lower()
        perspective=normalize_perspective(perspective)
        if not isinstance(query,str) or len(query)>8000:
            raise ValueError('bounded query required')
        if observations is None:observations=[]
        if not isinstance(observations,list) or len(observations)>32:
            raise ValueError('bounded observations required')
        for observation in observations:
            if (not isinstance(observation,dict) or observation.get('role')!='user'
                    or not isinstance(observation.get('subjectId'),str)
                    or re.fullmatch('[0-9a-fA-F]{64}',observation['subjectId']) is None
                    or not isinstance(observation.get('text'),str)
                    or len(observation['text'])>8000):
                raise ValueError('subject-bound current user observation required')
        if memory_basis is not None and (not isinstance(memory_basis,str) or re.fullmatch('[0-9a-f]{64}',memory_basis) is None):
            raise ValueError('invalid public admission basis')
        with self.store._lock:
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
            generation=current[0] if current else 0
            result={'memoryId':memory_id,'allowed':False,'reason':'stale_generation',
                    'generation':generation,'memoryBasis':None,'sourceIds':[],
                    'evidence':False}
            if type(expected_generation) is not int or expected_generation!=generation:
                return result
            memory=eligible(self.store,account,chat,memory_id,perspective,subject_id)
            if memory is None:
                return dict(result,reason='not_current_or_supported')
            # Reuse the same source validity/revocation decision as normal
            # recall. A second valid link must never revive revoked support.
            rows=[source['record'] for source in recall_sources(self.store,account,chat,
                memory_id,memory['subject_id'],perspective) if source['record'] is not None]
            basis=digest([memory['basis'],[dict(row) for row in rows]])
            result['memoryBasis']=basis
            if memory_basis is not None and memory_basis!=basis:
                return dict(result,reason='changed_basis')
            support=[];contradictions=[]
            for row in rows:
                if row['role']!='user':continue
                # Original wording can contain a correction omitted by a short
                # excerpt. Unsupported long originals stay private rather than
                # silently treating the assessor's 4k prefix as a whole source.
                text=row['original_text'] if row['original_text'] is not None else row['text']
                if len(text)>4000:continue
                assessment=assess_source(memory['content'],text)
                # The profile assessor intentionally leaves ordinary literal
                # events unresolved. Exact, unqualified user wording is also
                # support; quotes and reported speech cannot take this fallback.
                literal=(assessment['classification']=='unresolved'
                         and memory['content'].strip()==text.strip()
                         and not has_uncertainty(text)
                         and not QUOTES.search(text) and not CONDITIONAL.search(text)
                         and not SELF_REPORT.search(text) and not THIRD.search(text)
                         and not re.search(r'[?？]|[吗么][。.!！]?$',text.strip()))
                if assessment['eligible'] and not assessment['uncertain'] or literal:
                    support.append(row)
                elif assessment['classification']=='source_polarity_mismatch':
                    contradictions.append(row)
            if not support:
                return dict(result,reason='user_support_required')
            if contradictions and max(row['observed_at'] for row in contradictions)>=max(row['observed_at'] for row in support):
                return dict(result,reason='user_correction')
            current_texts=[row['text'] for row in observations
                           if row['subjectId'].lower()==memory['subject_id']]
            # With subject-bound observations, never apply another member's
            # aggregate query to this user's belief.
            if not observations and query:current_texts=[query]
            if memory['slot'] in {'reply_style','reply-style','communication_style','communication-style'}:
                if any(not style_compatible(text,memory['content']) for text in current_texts):
                    return dict(result,reason='current_request_conflict')
            if any(_public_correction(memory['content'],text) for text in current_texts):
                return dict(result,reason='current_user_correction')
            return dict(result,allowed=True,reason='current_user_support',
                        sourceIds=[row['source_id'] for row in support])

    def record(self,account,chat,subject_id,memory_id,signal,context_key=None,*,event_id=None,perspective='self',expected_generation=None):
        if not isinstance(memory_id,str) or not 1<=len(memory_id)<=128:raise ValueError('bounded memory_id required')
        if subject_id is not None and (not isinstance(subject_id,str) or re.fullmatch('[0-9a-fA-F]{64}',subject_id) is None):raise ValueError('canonical subject_id required')
        if subject_id is not None:subject_id=subject_id.lower()
        perspective=normalize_perspective(perspective)
        if signal not in self.SIGNALS:raise ValueError('invalid inertia signal')
        if not isinstance(event_id,str) or not 1<=len(event_id)<=128:raise ValueError('explicit event_id required')
        if context_key is not None and (not isinstance(context_key,str) or len(context_key)>128):raise ValueError('bounded context_key required')
        with self.store._lock:
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
            gen=current[0] if current else 0
            if type(expected_generation) is not int or expected_generation!=gen:raise ValueError('stale inertia generation')
            admission=self.reinforcement_admission(account,chat,memory_id,subject_id,
                perspective=perspective,expected_generation=gen)
            if not admission['allowed']:
                if admission['state']=='pending-review':
                    return {'memoryId':memory_id,'recorded':False,'generation':gen,
                            'reason':admission['reason'],'state':admission['state']}
                raise ValueError('current memory not found in scope/view or invalid source')
            memory=eligible(self.store,account,chat,memory_id,perspective,subject_id)
            if memory is None:raise ValueError('current memory not found in scope/view')
            if signal!='self_output' and not self._known_authorship(memory):
                raise ValueError('known source authorship required for positive inertia')
            old=self.store._db.execute('SELECT * FROM memory_inertia WHERE memory_id=?',(memory_id,)).fetchone()
            recalls=restated=self_outputs=0;contexts=[];events=[]
            if old and old['account']==account and old['chat']==chat and old['subject_id']==memory['subject_id'] and old['perspective']==perspective and old['memory_basis']==admission['memoryBasis']:
                recalls=old['recalls'];restated=old['restated'];self_outputs=old['self_outputs'];contexts=json.loads(old['contexts']);events=json.loads(old['events'])
            event=signal+'\0'+event_id
            if event in events:return {'memoryId':memory_id,'recorded':False,'duplicate':True,'generation':gen}
            if signal=='recall':recalls=min(1000000,recalls+1)
            elif signal=='restated':restated=min(1000000,restated+1)
            else:self_outputs=min(1000000,self_outputs+1)
            # Assistant echoes never earn positive context novelty.
            if signal!='self_output' and context_key and context_key not in contexts:contexts=(contexts+[context_key])[-MAX_CONTEXTS:]
            events=(events+[event])[-128:]
            self.store._db.execute('INSERT INTO memory_inertia(memory_id,account,chat,subject_id,recalls,restated,self_outputs,contexts,last_recalled_at,updated_at,perspective,memory_basis,events) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(memory_id) DO UPDATE SET recalls=excluded.recalls,restated=excluded.restated,self_outputs=excluded.self_outputs,contexts=excluded.contexts,last_recalled_at=excluded.last_recalled_at,updated_at=excluded.updated_at,perspective=excluded.perspective,memory_basis=excluded.memory_basis,events=excluded.events',(memory_id,account,chat,memory['subject_id'],recalls,restated,self_outputs,canonical(contexts),self.store.now(),self.store.now(),perspective,admission['memoryBasis'],canonical(events)))
            self.store._db.commit()
            return {'memoryId':memory_id,'recorded':True,'generation':gen,'signal':signal,'recalls':recalls,'restated':restated,'selfOutputs':self_outputs}

    def _known_authorship(self,memory):
        # Only current, in-scope supporting sources from the canonical snapshot
        # count. A legacy/missing role cannot earn positive retrieval history.
        sources=memory['sourceIds']
        if not sources:return False
        return self.store._db.execute(
            'SELECT 1 FROM source_records WHERE account=? AND chat=? AND subject_id=? '
            'AND source_id IN ('+','.join('?' for _ in sources)+') '
            "AND role IN ('user','assistant','third-party','system') LIMIT 1",
            (memory['account'],memory['chat'],memory['subject_id'],*sources)).fetchone() is not None

    def load(self,memory_ids):
        out={}
        if not self.enabled:return out
        with self.store._lock:
            for mid in memory_ids:
                row=self.store._db.execute('SELECT * FROM memory_inertia WHERE memory_id=?',(mid,)).fetchone()
                if row is None:continue
                admission=self.reinforcement_admission(row['account'],row['chat'],mid,row['subject_id'],perspective=row['perspective'])
                if not admission['allowed'] or admission['memoryBasis']!=row['memory_basis']:continue
                memory=eligible(self.store,row['account'],row['chat'],mid,row['perspective'],row['subject_id'])
                if memory is None or not self._known_authorship(memory):continue
                n=len(json.loads(row['contexts']));raw=raw_inertia(row['recalls'],row['restated'],row['self_outputs'],n)
                out[mid]={'strength':inertia_strength(raw),'evidence':False,'signals':{'recalls':row['recalls'],'restated':row['restated'],'selfOutputs':row['self_outputs'],'contexts':n}}
        return out

    def decay(self,memory_id,age_days,base_half_life,stable=False,loaded=None):
        value=(loaded if loaded is not None else self.load([memory_id])).get(memory_id,{})
        return effective_decay(age_days,base_half_life,value.get('strength',0),stable=stable,max_multiplier=self.max_multiplier)

    def stats(self):
        with self.store._lock:ids=[r[0] for r in self.store._db.execute('SELECT memory_id FROM memory_inertia')]
        rows=self.load(ids)
        return {'enabled':self.enabled,'rows':len(rows),'maxMultiplier':self.max_multiplier,'signalsAreEvidence':False}


def _public_correction(content,text):
    """Bounded pending-correction guard; questions and reports are not updates."""
    from core.memory.SourceAssessment import assess_source,QUOTES,SELF_REPORT,THIRD
    plain=QUOTES.sub(' ',text).strip()
    if not plain or plain.endswith(('?','？','吗','么')):
        return False
    if SELF_REPORT.search(plain) or THIRD.search(plain):
        return False
    assessment=assess_source(content,plain)
    if assessment['classification']=='source_polarity_mismatch':
        return True
    withdraw=re.search(r'忘记|删除|撤回|撤销|作废|别再|不要再|更正|纠正|改成|换成|\b(?:forget|revoke|retract|correction|correct|no longer|instead)\b',plain,re.I)
    return bool(withdraw and overlap_coefficient(content,plain)>=CONTRADICTION_FLOOR)
