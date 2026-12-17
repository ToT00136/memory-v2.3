"""Scoped lookup of explicitly requested, source-grounded emotional memories."""
from __future__ import annotations

import re

from core.memory.primitives import scope_subjects as _scope_subjects
from core.memory.EmotionMemory import _AFFECT_ALIASES, _mask_untrusted_emotion_text

_HISTORY = re.compile(r"(?:以前|之前|先前|曾经|过去|那次|那时候|那时|当时|哪次|哪件事|哪件事情|哪些事|回忆|回顾|记得|旧事|past|previously|before|remember|recall|back then|used to)", re.I)
_EMOTION_INTENT = re.compile(r"(?:情绪|心情|感受|感觉|感情|felt|feeling|emotion|emotional|mood)", re.I)
_RECALL_ACT = re.compile(r"(?:哪件事|哪件事情|哪次|什么事|什么事情|什么时候|哪一天|哪天|什么(?:感觉|情绪|心情)|怎么回事|回忆|回顾|记得|找出|说说|告诉我|what|which|when|where|remember|recall|tell me|look up)", re.I)
_QUESTION = re.compile(r"[?？]|(?:吗|么)\s*[。！!]*$")
_NEGATED_AFFECT = re.compile(r"(?:不(?:太|怎么|很|那么)?|没(?:有)?|不是|并非|never|not(?:\s+(?:very|really|too|that|so))?)\s*$", re.I)

_LABEL_GROUPS = {
    "happy": {"happy","happiness","joy","joyful","开心","高兴","快乐","愉快"},
    "excited": {"excited","excitement","兴奋","激动"},
    "grateful": {"grateful","thankful","gratitude","感激","感谢","感恩"},
    "calm": {"calm","peaceful","relieved","relief","安心","放心","平静"},
    "relieved": {"relieved","relief","calm","peaceful","安心","放心","平静"},
    "sad": {"sad","sadness","unhappy","难过","伤心","悲伤","难受"},
    "angry": {"angry","anger","irritated","生气","愤怒","恼火","气愤"},
    "anxious": {"anxious","anxiety","worried","worry","焦虑","担心","忧虑","不安"},
    "afraid": {"afraid","scared","fearful","害怕","恐惧","吓坏"},
    "nervous": {"nervous","tense","stressed","stress","紧张","忐忑"},
    "disappointed": {"disappointed","disappointment","frustrated","frustration","失望","沮丧","挫败"},
    "lonely": {"lonely","loneliness","孤独","孤单"},
    "tired": {"tired","exhausted","exhaustion","疲惫","疲倦","累"},
    "confused": {"confused","confusion","困惑","迷茫"},
    "neutral": {"neutral","平常"},
}
_LABEL_TO_GROUP = {}
for _group,_aliases in _LABEL_GROUPS.items():
    for _alias in _aliases:
        # “安心/平静” is a calm feeling; deterministic first-family ownership
        # prevents later overlapping aliases from changing query semantics.
        _LABEL_TO_GROUP.setdefault(_alias,_group)
def _label_in_query(alias,text):
    if alias.isascii() and re.fullmatch(r"[A-Za-z0-9_]+",alias):
        return bool(re.search(r"(?<![A-Za-z0-9_])"+re.escape(alias)+r"(?![A-Za-z0-9_])",text,re.I))
    return alias.casefold() in text.casefold()


def _query_plan(query):
    text=_mask_untrusted_emotion_text(query or "").strip()
    labels=set()
    mentioned=False
    negated_only=False
    for surface,group in _LABEL_TO_GROUP.items():
        if not surface:continue
        pattern=(r"(?<![A-Za-z0-9_])"+re.escape(surface)+r"(?![A-Za-z0-9_])") if surface.isascii() and re.fullmatch(r"[A-Za-z0-9_]+",surface) else re.escape(surface)
        for match in re.finditer(pattern,text,re.I):
            mentioned=True
            clause_start=max((text.rfind(mark,0,match.start()) for mark in "，,。；;！？!?"),default=-1)+1
            if _NEGATED_AFFECT.search(text[clause_start:match.start()]):
                negated_only=True
            else:
                labels.add(group)
    history=bool(_HISTORY.search(text))
    affect=bool(_EMOTION_INTENT.search(text) or labels)
    asks=bool(_QUESTION.search(text) or _RECALL_ACT.search(text))
    # "not happy" is not itself evidence of sadness; do not map negated
    # polarity onto an antonym or silently fan out to every affect tag.
    eligible=history and affect and asks and not (mentioned and negated_only and not labels)
    return eligible,text,sorted(labels)


def recall_emotions(store, body, limit=3):
    """Find source-tagged feeling episodes only on a direct emotional-history ask.

    The memory table is still authoritative: this helper returns its original
    facts and an event tag, never a synthesized narrative or mood-based result.
    """
    if not isinstance(body,dict):
        raise ValueError("body must be an object")
    if type(limit) is not int or not 1<=limit<=5:
        raise ValueError("limit must be 1..5")
    if store._perspective(body)!="self":raise ValueError("emotion recall supports only self perspective")
    account,chat=store._scope(body)
    subjects=_scope_subjects(body,required=True,limit=32)
    expected=body.get("expectedGeneration")
    if type(expected) is not int or expected<0:
        raise ValueError("expectedGeneration is required")
    include_history=body.get("includeHistory",False)
    include_archived=body.get("includeArchived",False)
    include_evidence=body.get("includeEvidence",False)
    if any(type(flag) is not bool for flag in (include_history,include_archived,include_evidence)):
        raise ValueError("emotion-history flags must be boolean")
    query=body.get("query","")
    if not isinstance(query,str) or len(query)>1000:
        raise ValueError("query must be a bounded string")
    eligible,text,requested_labels=_query_plan(query)
    if not eligible:
        with store._lock:
            generation=store._generation(account,chat)
            store._db.commit()
        return {"ok":True,"stale":generation!=expected,"generation":generation,
                "eligible":False,"matchedLabels":[],"items":[]}

    with store._lock:
        generation=store._generation(account,chat)
        if generation!=expected:
            store._db.commit()
            return {"ok":True,"stale":True,"generation":generation,
                    "eligible":True,"matchedLabels":requested_labels,"items":[]}
        clauses=[
            "m.account=? AND m.chat=? AND m.subject_id IN ("+",".join("?" for _ in subjects)+")",
            "EXISTS (SELECT 1 FROM sources s JOIN source_records sr "
            "ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id "
            "WHERE s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id "
            "AND s.memory_id=m.id AND s.source_id=ev.source_id)",
        ]
        if "perspective" in {r[1] for r in store._db.execute("PRAGMA table_info(memories)")}:
            clauses.append("m.perspective='self'")
        args=[account,chat,*subjects]
        if not include_history:
            clauses.append("m.active=1")
            clauses.append("NOT EXISTS (SELECT 1 FROM memory_supersessions ms WHERE ms.older_id=m.id)")
        else:
            clauses.append("(m.active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer "
                           "ON newer.id=ms.newer_id WHERE ms.older_id=m.id AND newer.account=m.account "
                           "AND newer.chat=m.chat AND newer.subject_id=m.subject_id))")
        if not include_archived:
            clauses.append("NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)")
        if requested_labels:
            match=[]
            for group in requested_labels:
                aliases=_LABEL_GROUPS.get(group,{group})
                match.append("ev.label COLLATE NOCASE IN ("+",".join("?" for _ in aliases)+")")
                args.extend(sorted(aliases))
            clauses.append("("+" OR ".join(match)+")")
        sql=("SELECT m.id AS memory_id,m.subject_id,m.subject,m.kind,m.slot,m.content,m.observed_at AS fact_observed_at,"
             "tm.event_start,tm.event_end,tm.precision,ev.source_id,ev.label,ev.valence,ev.arousal,ev.dominance,"
             "ev.intensity,ev.confidence,ev.evidence_text,ev.observed_at AS emotion_observed_at,ev.is_current "
             "FROM memory_emotion_events ev JOIN memories m ON m.id=ev.memory_id "
             "LEFT JOIN memory_time tm ON tm.memory_id=m.id WHERE "+" AND ".join(clauses)+
             " ORDER BY ev.intensity DESC,ev.confidence DESC,ev.observed_at DESC,m.id LIMIT 128")
        rows=store._db.execute(sql,args).fetchall()
        store._db.commit()

    # The initial candidate read and the final reply are separated by work in
    # the bridge. Recheck generation and exact IDs so a concurrent forget or
    # archive can never yield stale emotion/source content.
    candidate_ids=list(dict.fromkeys(row['memory_id'] for row in rows))
    if candidate_ids:
        allowed=set()
        for offset in range(0,len(candidate_ids),12):
            valid=store.revalidate({"accountScope":account,"chatKey":chat,"subjectIds":subjects,
                "memoryIds":candidate_ids[offset:offset+12],"expectedGeneration":generation,
                "includeSuperseded":include_history,"includeArchived":include_archived})
            if valid.get('stale') or valid.get('generation')!=generation:
                return {"ok":True,"stale":True,"generation":valid.get('generation',generation),
                        "eligible":True,"matchedLabels":requested_labels,"items":[]}
            allowed.update(x['id'] for x in valid.get('items',[]) if isinstance(x,dict))
        rows=[row for row in rows if row['memory_id'] in allowed]

    # Rank only semantically matched event tags; intensity/confidence are
    # tie-breaks, and mood does not supply a recall seed.
    items=[];seen=set()
    for row in rows:
        event_key=(row["memory_id"],row["source_id"])
        if event_key in seen:continue
        seen.add(event_key)
        event={"label":row["label"],"valence":row["valence"],"arousal":row["arousal"],
               "dominance":row["dominance"],"intensity":row["intensity"],
               "confidence":row["confidence"],"observedAt":row["emotion_observed_at"],
               "current":bool(row["is_current"])}
        item={"id":row["memory_id"],"subjectId":row["subject_id"],"subject":row["subject"],
              "kind":row["kind"],"slot":row["slot"],"content":row["content"],
              "observedAt":row["fact_observed_at"],"emotionMatch":event}
        if row["event_start"] or row["event_end"] or row["precision"]:
            item["temporal"]={"eventStart":row["event_start"],"eventEnd":row["event_end"],"precision":row["precision"]}
        if include_evidence and re.search(r"(?:原话|原文|出处|哪句|来源|quote|source wording)",text,re.I):
            item["emotionMatch"]={**event,"sourceId":row["source_id"],"evidenceText":row["evidence_text"]}
        items.append(item)
        if len(items)>=limit:break
    matched=sorted({item["emotionMatch"]["label"] for item in items})
    return {"ok":True,"stale":False,"generation":generation,"eligible":True,
            "matchedLabels":matched,"items":items}
