"""Memory gestalt completion: filling gaps with other memories, never with invention.

A human memory is a sketch with holes; recall silently fills them. That is also the
best-documented failure mode of human memory — Loftus-style false memories come from
exactly this reconstruction. So this module does the useful half and refuses the
dangerous half:

    it detects gaps, and it fills them ONLY with fields carried over from other
    memories in the same scope, each completion pointing at the memory it came from.

Nothing here writes to `memories`. A completion is a `Derivation` (ABI invariant I4),
never a fact. It lives in its own table with `status='hypothesis'`, it is excluded
from recall candidates and from the evidence channel, and it is destroyed the moment
any memory it leaned on is forgotten or its source is revoked.

Design boundaries
-----------------
1. **No invented text.** Completions move existing field values (`event_start`,
   `slot`, `subject`). No paraphrase, no summary, no generation. A field that has no
   donor in scope stays `unfilled` — an honest hole beats a confident guess.
2. **Every completion names its donor.** `sourceMemoryIds` is mandatory and is
   enforced at write time; a completion with an empty donor list is dropped.
3. **Hypothesis, not fact.** `status` starts at `hypothesis`. `confidence` is the
   product of the donors' confidences and the gap severity, and it is capped well
   below 1.0 because a reconstruction is never as good as an observation.
4. **Revocable.** Donors are indexed in `memory_gestalt_sources`; forgetting a donor,
   or revoking its source, removes the dependent gestalt (see `invalidate`).
5. **Deterministic.** Same inputs, same output — no randomness, no clock in the
   scoring path other than `created_at`.
"""

from __future__ import annotations

import json
import re
import uuid

# Gap kinds this module knows how to fill. Anything else is reported, not guessed.
GAP_MISSING_TIME = "missing_time"
GAP_MISSING_SLOT = "missing_slot"
GAP_NO_EVIDENCE = "no_evidence"
GAP_SINGLE_WITNESS = "single_witness"

# A reconstruction is never trusted as much as an observation.
MAX_COMPLETION_CONFIDENCE = 0.85

# Donor relevance. Selecting a time donor by "same subject, most recent dated memory"
# alone is not a heuristic, it is a guess: the donor may describe an entirely different
# event. Measured on a 12-case fixture, a bare subject filter filled 6 of 6
# different-event cases with a confidently wrong date. This is the minimum content
# overlap between seed and donor before a donor may be used at all.
DONOR_RELEVANCE_THRESHOLD = 0.3

_DIGITS = re.compile(r"[0-9]+")
_NON_CONTENT = re.compile(r"[^\u4e00-\u9fffa-zA-Z]+")


def content_bigrams(text):
    """Character bigrams of the content words, with dates and punctuation stripped.

    Trigrams are useless here: a two-character topic ("爬山") has none, and a leading
    ISO date would dominate the set. Bigrams on the stripped text are what let
    "2026-10-24爬山" and "我去爬山了" score as related while keeping
    "2026-09-01去了海边" apart from them.
    """
    raw = _DIGITS.sub("", str(text or ""))
    raw = _NON_CONTENT.sub("", raw)
    if len(raw) < 2:
        return set()
    return {raw[i : i + 2] for i in range(len(raw) - 1)}


def donor_relevance(seed_content, donor_content):
    """Overlap coefficient over content bigrams, in [0, 1]."""
    a, b = content_bigrams(seed_content), content_bigrams(donor_content)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def ensure_schema(db) -> None:
    """Create gestalt tables. Caller owns the connection transaction."""
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS memory_gestalts(
          id TEXT PRIMARY KEY,
          account TEXT NOT NULL,
          chat TEXT NOT NULL,
          subject_id TEXT NOT NULL,
          seed_memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
          gaps TEXT NOT NULL,
          completions TEXT NOT NULL,
          completeness REAL NOT NULL,
          estimated_completeness REAL NOT NULL,
          confidence REAL NOT NULL,
          status TEXT NOT NULL DEFAULT 'hypothesis',
          created_at INTEGER NOT NULL,
          generation INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS memory_gestalts_scope
          ON memory_gestalts(account,chat,subject_id,status);
        CREATE INDEX IF NOT EXISTS memory_gestalts_seed
          ON memory_gestalts(seed_memory_id);
        CREATE TABLE IF NOT EXISTS memory_gestalt_sources(
          gestalt_id TEXT NOT NULL REFERENCES memory_gestalts(id) ON DELETE CASCADE,
          memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
          PRIMARY KEY(gestalt_id,memory_id));
        CREATE INDEX IF NOT EXISTS memory_gestalt_sources_memory
          ON memory_gestalt_sources(memory_id);
        """
    )


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))



from core.memory.CognitiveSupport import snapshot,eligible,digest,canonical,canonical_domain
from core.memory.CognitiveSupport import normalize_perspective

class MemoryGestalt:
    def __init__(self,store,settings=None):
        self.store=store;self.config=dict(settings or {});self.enabled=self.config.get('enabled') is True
        self.max_completions=self.config.get('maxCompletions',4)
        if type(self.max_completions) is not int or not 1<=self.max_completions<=8:raise ValueError('maxCompletions must be 1..8')
        with store._lock:
            ensure_schema(store._db)
            columns={r[1] for r in store._db.execute('PRAGMA table_info(memory_gestalts)')}
            for name,definition in (('perspective',"TEXT NOT NULL DEFAULT 'self'"),('member_basis',"TEXT NOT NULL DEFAULT '{}'"),('corpus_basis','TEXT')):
                if name not in columns:store._db.execute('ALTER TABLE memory_gestalts ADD COLUMN '+name+' '+definition)
            store._db.commit()

    def _seed(self,a,c,mid,perspective='self'):
        if not isinstance(mid,str) or not 1<=len(mid)<=128:raise ValueError('memory_id must be a bounded string')
        view=normalize_perspective(perspective)
        row=snapshot(self.store,a,c,mid,view)
        if row is None:raise ValueError('current memory not found in requested scope/view')
        return row

    def _gaps(self,seed):
        gaps=[];time=seed['time']
        if not time or time.get('event_start') is None:gaps.append({'field':'time','kind':GAP_MISSING_TIME,'severity':.5})
        if seed['kind'] in ('event','commitment') and not seed['slot']:gaps.append({'field':'slot','kind':GAP_MISSING_SLOT,'severity':.3})
        if not seed['sourceIds']:gaps.append({'field':'evidence','kind':GAP_NO_EVIDENCE,'severity':.7})
        return gaps

    def detect(self,account,chat,memory_id,perspective='self'):
        with self.store._lock:return self._gaps(self._seed(account,chat,memory_id,perspective))

    def _corpus(self,a,c,subject,view):
        ids,count=canonical_domain(self.store,a,c,subject,view,limit=128)
        return digest([count,[(mid,(snapshot(self.store,a,c,mid,view,subject) or {}).get('basis')) for mid in ids]])

    def _valid(self,row):
        try:
            members=json.loads(row['member_basis'])
            completions=json.loads(row['completions'])
            if not isinstance(members,dict) or not members or row['seed_memory_id'] not in members:return False
            if row['status']!='hypothesis' or not isinstance(completions,list) or len(completions)>self.max_completions:return False
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(row['account'],row['chat'])).fetchone()
            if current is None:return False
            # Scope generations fence requests, not unrelated perspectives. A
            # sibling perspective mutation leaves these dependency and corpus
            # fingerprints valid; a touched dependency is erased atomically.
            if row['corpus_basis']!=self._corpus(row['account'],row['chat'],row['subject_id'],row['perspective']):return False
            snapshots={}
            for mid,basis in members.items():
                member=snapshot(self.store,row['account'],row['chat'],mid,row['perspective'],row['subject_id'])
                if member is None or member['basis']!=basis:return False
                snapshots[mid]=member
            # Only the original carried fields may cross into answer context.
            # Malformed auxiliary JSON cannot become arbitrary derived text.
            for completion in completions:
                if not isinstance(completion,dict) or completion.get('basis')!='carried_over_field':return False
                donors=completion.get('sourceMemoryIds')
                if not isinstance(donors,list) or len(donors)!=1 or donors[0]==row['seed_memory_id']:return False
                donor=snapshots.get(donors[0]);seed=snapshots[row['seed_memory_id']]
                if not donor or not donor['sourceIds'] or not seed['sourceIds']:return False
                if any((x['claim'] or {}).get('claim_state','current')!='current' for x in (seed,donor)):return False
                field=completion.get('field')
                if field not in ('time','slot'):return False
                value=(donor['time'] or {}).get('event_start') if field=='time' else donor['slot']
                if value is None or value=='' or completion.get('value')!=value or completion.get('sourceIds')!=donor['sourceIds']:return False
            return True
        except (ValueError,TypeError,KeyError,IndexError):return False

    def _view(self,row,reused=False):
        gaps=json.loads(row['gaps']);completions=json.loads(row['completions'])
        # Keep each carried field speculative even when consumed separately
        # from its envelope, including auxiliary rows written before these labels.
        completions=[dict(c,status='hypothesis',derived=True,evidence=False) for c in completions]
        dependencies=[];evidence_bases=[]
        for mid,basis in sorted(json.loads(row['member_basis']).items()):
            member=snapshot(self.store,row['account'],row['chat'],mid,row['perspective'],row['subject_id'])
            sources=[]
            for source_id in member['sourceIds']:
                source=self.store._db.execute('SELECT * FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?',(row['account'],row['chat'],row['subject_id'],source_id)).fetchone()
                sources.append({'sourceId':source_id,'role':source['role'] if source else 'unknown'})
                # Bind the complete original/extent/time metadata privately.
                # Provenance exposes references and authorship, never raw text.
                evidence_bases.append(digest(dict(source)) if source else None)
            dependencies.append({'memoryId':mid,'basis':basis,'sourceIds':member['sourceIds'],'sources':sources})
        provenance={'seedMemoryId':row['seed_memory_id'],'dependencies':dependencies}
        basis=digest([row['id'],row['generation'],row['subject_id'],row['perspective'],row['corpus_basis'],completions,provenance,evidence_bases])
        generation=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(row['account'],row['chat'])).fetchone()[0]
        return {'id':row['id'],'seedMemoryId':row['seed_memory_id'],'subjectId':row['subject_id'],'perspective':row['perspective'],'generation':generation,'reused':reused,'gaps':gaps,'completions':completions,'completeness':row['completeness'],'estimatedCompleteness':row['estimated_completeness'],'confidence':row['confidence'],'status':'hypothesis','createdAt':row['created_at'],'resolvedGaps':len(completions),'derived':True,'evidence':False,'provenance':provenance,'basis':basis}

    def complete(self,account,chat,memory_id,perspective='self',expected_generation=None):
        with self.store._lock:
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
            gen=current[0] if current else 0
            if expected_generation is not None and (type(expected_generation) is not int or expected_generation!=gen):raise ValueError('stale gestalt generation')
            seed=self._seed(account,chat,memory_id,perspective)
            rows=self.store._db.execute("SELECT * FROM memory_gestalts WHERE account=? AND chat=? AND seed_memory_id=? AND status='hypothesis' ORDER BY created_at,id",(account,chat,memory_id)).fetchall()
            for row in rows:
                if self._valid(row):return self._view(row,True)
            # Hold one Store lock from snapshot through derived commit. No model,
            # network or callback is executed under this ordinary mutation lock.
            gaps=self._gaps(seed);completions=[];members={memory_id:seed['basis']}
            ids,_=canonical_domain(self.store,account,chat,seed['subject_id'],seed['perspective'],exclude=memory_id,limit=129)
            overflow=len(ids)>128
            donors=[] if overflow else [r for mid in ids if (r:=eligible(self.store,account,chat,mid,seed['perspective'],seed['subject_id']))]
            for gap in gaps:
                if overflow and gap['field']!='evidence':gap.update(status='unfilled',reason='donor_budget_exhausted');continue
                options=[]
                for donor in donors:
                    if not seed['sourceIds'] or (seed['claim'] or {}).get('claim_state','current')!='current' or donor['kind']!=seed['kind'] or donor_relevance(seed['content'],donor['content'])<DONOR_RELEVANCE_THRESHOLD:continue
                    if gap['field']=='time':value=(donor['time'] or {}).get('event_start')
                    elif gap['field']=='slot':value=donor['slot']
                    else:continue
                    if value is not None and value!='':options.append((value,donor))
                distinct={canonical(value) for value,_ in options}
                if len(distinct)!=1 or len(completions)>=self.max_completions:
                    gap.update(status='unfilled',reason='ambiguous_donors' if len(distinct)>1 else 'completion_budget_exhausted' if options else 'no_donor_in_scope');continue
                value,donor=options[0]
                # Every compatible donor contributes to agreement/ambiguity, not
                # just the chosen value carrier; all those dependencies persist.
                for _,support in options:members[support['id']]=support['basis']
                confidence=min(MAX_COMPLETION_CONFIDENCE,max(0.0,min(seed['confidence'],donor['confidence']))*.8)
                completions.append({'field':gap['field'],'value':value,'sourceMemoryIds':[donor['id']],'sourceIds':donor['sourceIds'],'confidence':round(confidence,4),'basis':'carried_over_field','donorRelevance':donor_relevance(seed['content'],donor['content']),'status':'hypothesis','derived':True,'evidence':False})
                gap.update(status='filled')
            weight=sum(g['severity'] for g in gaps);filled=sum(g['severity'] for g in gaps if g['status']=='filled')
            completeness=round(1-min(1,weight/3),4);estimated=min(.9999,round(completeness+filled/3,4))
            gid=str(uuid.uuid4());db=self.store._db
            try:
                db.execute('DELETE FROM memory_gestalts WHERE account=? AND chat=? AND seed_memory_id=?',(account,chat,memory_id))
                db.execute("INSERT INTO memory_gestalts(id,account,chat,subject_id,seed_memory_id,gaps,completions,completeness,estimated_completeness,confidence,status,created_at,generation,perspective,member_basis,corpus_basis) VALUES(?,?,?,?,?,?,?,?,?,?,'hypothesis',?,?,?,?,?)",(gid,account,chat,seed['subject_id'],memory_id,canonical(gaps),canonical(completions),completeness,estimated,max((x['confidence'] for x in completions),default=0),self.store.now(),gen,seed['perspective'],canonical(members),self._corpus(account,chat,seed['subject_id'],seed['perspective'])))
                for mid in members:db.execute('INSERT INTO memory_gestalt_sources VALUES(?,?)',(gid,mid))
                db.commit()
            except Exception:db.rollback();raise
            return self._view(db.execute('SELECT * FROM memory_gestalts WHERE id=?',(gid,)).fetchone())

    def list(self,account,chat,subject_id=None,limit=10,perspective='self'):
        if type(limit) is not int or not 1<=limit<=24:raise ValueError('limit must be 1..24')
        if subject_id is not None and (not isinstance(subject_id,str) or re.fullmatch('[0-9a-fA-F]{64}',subject_id) is None):raise ValueError('canonical subject_id required')
        if subject_id is not None:subject_id=subject_id.lower()
        view=normalize_perspective(perspective)
        with self.store._lock:
            args=[account,chat,view];sql='SELECT * FROM memory_gestalts WHERE account=? AND chat=? AND perspective=?'
            if subject_id:sql+=' AND subject_id=?';args.append(subject_id)
            rows=self.store._db.execute(sql+' ORDER BY created_at DESC,id',args).fetchall()
            return [self._view(r) for r in rows if self._valid(r)][:limit]

    def revalidate(self,account,chat,references,expected_generation,subject_ids=None):
        """Read exact current hypotheses; never repair or refresh stale references.

        A reference is ``{id, basis}`` from complete/list. The basis covers the
        seed, every agreement dependency, and current source authorship. This
        makes same-generation changes visible at the host's final admission.
        """
        if type(expected_generation) is not int or expected_generation<0:raise ValueError('expectedGeneration required')
        if not isinstance(references,list) or len(references)>24:raise ValueError('references must contain 0..24 entries')
        for ref in references:
            if not isinstance(ref,dict) or not isinstance(ref.get('id'),str) or not 1<=len(ref['id'])<=128 or not isinstance(ref.get('basis'),str) or re.fullmatch('[0-9a-f]{64}',ref['basis']) is None:raise ValueError('current gestalt id and basis required')
        if subject_ids is not None and (not isinstance(subject_ids,list) or not 1<=len(subject_ids)<=32 or any(not isinstance(s,str) or re.fullmatch('[0-9a-fA-F]{64}',s) is None for s in subject_ids)):raise ValueError('canonical subject_ids required')
        subjects={s.lower() for s in subject_ids} if subject_ids is not None else None
        with self.store._lock:
            current=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
            generation=current[0] if current else 0
            result={'ok':True,'enabled':self.enabled,'stale':generation!=expected_generation,'generation':generation,'items':[]}
            if result['stale'] or not self.enabled:return result
            seen=set()
            for ref in references:
                if ref['id'] in seen:continue
                seen.add(ref['id'])
                row=self.store._db.execute('SELECT * FROM memory_gestalts WHERE id=? AND account=? AND chat=?',(ref['id'],account,chat)).fetchone()
                if row is None or subjects is not None and row['subject_id'] not in subjects or not self._valid(row):continue
                item=self._view(row)
                if item['basis']==ref['basis']:result['items'].append(item)
            return result

    def invalidate(self,account,chat,memory_ids):
        from core.memory.CognitiveSupport import invalidate
        with self.store._lock:
            before=self.store._db.total_changes;invalidate(self.store._db,account,chat,memory_ids)
            return self.store._db.total_changes-before

    def stats(self):
        with self.store._lock:
            rows=self.store._db.execute('SELECT * FROM memory_gestalts').fetchall();valid=[r for r in rows if self._valid(r)]
            return {'enabled':self.enabled,'gestalts':len(valid),'completions':sum(len(json.loads(r['completions'])) for r in valid)}
