"""Bounded source-backed association expansion; not WMM replication."""
from __future__ import annotations
import math, re, unicodedata
from datetime import date
from core.memory.primitives import scope_subjects as _scope_subjects
from core.memory.EmotionRecall import _LABEL_TO_GROUP

MAX_SEEDS,MAX_SUBJECTS,MAX_SCAN,MAX_EXTRA=12,32,128,2
MIN_SHARED_CJK,MIN_SHARED_LATIN,MAX_FTS_ANCHORS=2,4,24
MAX_SHORT_ANCHORS=6
EVENT_TIME_WEIGHT,OBSERVED_TIME_WEIGHT,EMOTION_CONTRAST_WEIGHT=.8,.2,.8
_UNTRUSTED=re.compile(r"\x60{3}[\s\S]*?\x60{3}|\x60[^\x60]*\x60|^[ \t]*>.*$|[“「『][^”」』]*[”」』]|\"[^\"]*\"|'[^']*'|‘[^’]*’",re.M)
_GENERIC_CJK=("项目","计划","活动","工作","生活","学习","进展","后续","开发","研发","上线","下线","开始","启动","完成","结束","参加","执行","实现","部署","优化","修改","调整","更正","测试","修复","通过","讨论","任务","内容","问题","过程","情况","事件","最近","目前","之前","以后","今天","昨天","明天","当时","那次","时间","原因","结果","步骤","经历")
_GENERIC_LATIN={"user","person","people","topic","project","plan","event","activity","work","study","food","daily","life","family","friend","friends","task","launch","release","start","finish","complete","test","deploy","review","result","history","memory","current","later","before","after"}
_AFTER=re.compile(r"(?:后来|之后|后续|接下来|然后|再后来|后面|later|afterwards|subsequently)",re.I)
_BEFORE=re.compile(r"(?:之前|先前|此前|起初|最初|原先|先做|before|earlier|at first)",re.I)
_EMOTION_INTENT=re.compile(r"(?:情绪|心情|感受|感觉|感情|emotion|mood|feelings?)",re.I)
_EMOTION_CHANGE=re.compile(r"(?:变化|转变|改变|从.{0,28}到|比起.{0,24}(?:后来|之后)|如何.{0,8}(?:变化|转变)|change|transition|from.{0,30}to)",re.I)
_CJK=re.compile(r"[\u3400-\u9fff]+")
_LATIN=re.compile(r"[a-z][a-z0-9._'-]*",re.I)

def ensure_schema(store):
 db=getattr(store,"_db",None);lock=getattr(store,"_lock",None)
 if db is None or lock is None:raise ValueError("store must be an initialized MemoryStore")
 with lock:
  tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
  if not {"memories","episodes","episode_facts","memory_time","scopes","sources","source_records"}.issubset(tables):
   raise ValueError("memory association schema is unavailable")
  cols={row[1] for row in db.execute("PRAGMA table_info(memory_emotions)")} if "memory_emotions" in tables else set()
 return {"emotion":{"memory_id","label","valence","arousal","dominance","intensity","confidence","source_id","observed_at","is_current"}.issubset(cols)}

def _clean(value):
 return unicodedata.normalize("NFKC",_UNTRUSTED.sub(" ",str(value or ""))).casefold().strip()

def _specific(value):
 text=_clean(value)
 for term in sorted(_GENERIC_CJK,key=lambda item:(-len(item),item)):text=text.replace(term," ")
 text=re.sub(r"\bfield:[a-z0-9_-]+\b"," ",text)
 return re.sub(r"\d{4}(?:[-/年.]\d{1,2})?(?:[-/月.]\d{1,2})?(?:日)?"," ",text)

def _entity_tokens(value):
 text=_specific(value);tokens=set()
 for run in _CJK.findall(text):
  for width in range(MIN_SHARED_CJK,min(8,len(run))+1):
   for start in range(len(run)-width+1):
    token=run[start:start+width]
    if token not in _GENERIC_CJK:tokens.add(token)
 for token in _LATIN.findall(text):
  if sum(ch.isalpha() for ch in token)>=MIN_SHARED_LATIN and token not in _GENERIC_LATIN:tokens.add(token)
 return tokens

def _select_anchors(tokens):
 # Reserve short-entity capacity before filling the shared global budget.
 unique=set(tokens)
 short=sorted(x for x in unique if len(x)<3)[:min(MAX_SHORT_ANCHORS,MAX_FTS_ANCHORS)]
 long=sorted((x for x in unique if len(x)>=3),key=lambda x:(-len(x),x))
 return long[:MAX_FTS_ANCHORS-len(short)]+short

def _association_diagnostics(result,tokens,anchors):
 short_count=sum(len(x)<3 for x in anchors);reasons=[]
 if len(anchors)>=MAX_FTS_ANCHORS:reasons.append("anchor_limit_reached")
 if short_count>=MAX_SHORT_ANCHORS:reasons.append("short_anchor_limit_reached")
 if result.get("budgetExhausted"):reasons.append("scan_limit_reached")
 truncated=tokens is not None and len(tokens)>len(anchors)
 # Nested exhaustion includes anchor quotas; the existing scan flag is unchanged.
 result["diagnostics"]={"anchorCount":len(anchors),"shortAnchorCount":short_count,
  "anchorTruncated":truncated,"anchorSelectionComplete":tokens is not None and not truncated,
  "budgetExhausted":bool(reasons),"reasons":reasons}
 return result

def _norm_topic(value):
 return re.sub(r"[\s\u3000\-_/|:：,，.。()（）\[\]【】]","",unicodedata.normalize("NFKC",str(value or "")).casefold())

def _named(value):
 return bool(value) and not str(value).casefold().startswith("field:") and len(_norm_topic(value))>=2

def _topic_in_query(topic,query):
 return _named(topic) and (_norm_topic(topic) in _norm_topic(query) or bool(_entity_tokens(topic)&_entity_tokens(query)))

def _shared_entity(seed,candidate,query):
 left,right=seed["topic_key"],candidate["topic_key"]
 if not _named(left) or not _named(right) or _norm_topic(left)==_norm_topic(right):return None
 common=_entity_tokens(left)&_entity_tokens(right)&_entity_tokens(query)&_entity_tokens(seed["content"])&_entity_tokens(candidate["content"])
 return max(common,key=lambda token:(len(token),token)) if common else None

def _date(value):
 if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",value):return None
 try:return date.fromisoformat(value)
 except ValueError:return None

def _direction(original):
 text=_clean(original);after=list(_AFTER.finditer(text));before=list(_BEFORE.finditer(text))
 if after and before:return "after" if after[-1].start()>before[-1].start() else "before"
 return "after" if after else "before" if before else None

def _time_signal(seed,candidate,direction):
 ls,le=_date(seed.get("event_start")),_date(seed.get("event_end"));rs,re_=_date(candidate.get("event_start")),_date(candidate.get("event_end"))
 if ls and rs:
  le=le or ls;re_=re_ or rs
  if rs>le:relation,gap="after",(rs-le).days
  elif re_<ls:relation,gap="before",(ls-re_).days
  elif ls<=re_ and rs<=le:relation,gap="overlap",0
  else:return None,"unknown","event"
  if direction=="after" and relation!="after":return None,relation,"event"
  if direction=="before" and relation!="before":return None,relation,"event"
  return 1/(1+max(0,gap)/30),relation,"event"
 left,right=seed.get("observed_at"),candidate.get("observed_at")
 if isinstance(left,int) and isinstance(right,int):
  return 1/(1+abs(right-left)/86_400_000/60),"nearby_observations","observed"
 return None,"unknown","none"

def _transition_query(original,body):
 text=_clean(original);forced=body.get("emotionIntent",body.get("affectIntent")) in {"contrast","change","transition","mood_change","emotional_change"}
 emotion=bool(_EMOTION_INTENT.search(text) or re.search(r"(?:从.{0,24}(?:难过|失望|焦虑|开心|兴奋|安心).{0,16}到|(?:难过|失望|焦虑|开心|兴奋|安心).{0,16}(?:转为|变成|后来)|from.{0,24}(?:sad|anxious|happy|excited).{0,16}to)",text,re.I))
 return (forced or emotion) and bool(_EMOTION_CHANGE.search(text))

def _family(label):
 group=_LABEL_TO_GROUP.get(str(label or "").casefold())
 if group in {"happy","excited","grateful","calm","relieved","positive"}:return "positive"
 if group in {"sad","angry","anxious","afraid","nervous","disappointed","lonely","tired","confused","negative"}:return "negative"
 return None

def _families_in_query(query):
 text=_clean(query);found=[]
 for alias,family in _LABEL_TO_GROUP.items():
  pattern=(r"(?<![a-z0-9_])"+re.escape(alias)+r"(?![a-z0-9_])") if alias.isascii() else re.escape(alias)
  for match in re.finditer(pattern,text,re.I if alias.isascii() else 0):
   if not any(old==family for old,_ in found):found.append((family,match.start()))
 return [family for family,_ in sorted(found,key=lambda row:row[1])]

def _contrast(seed,candidate):
 left,right=seed.get("_emotion"),candidate.get("_emotion")
 if not left or not right:return None
 try:
  dv=float(right["valence"])-float(left["valence"]);da=float(right["arousal"])-float(left["arousal"]);dd=float(right["dominance"])-float(left["dominance"])
  intensity=math.sqrt(max(0,float(left["intensity"]))*max(0,float(right["intensity"])))
  confidence=min(float(left.get("confidence",0)),float(right.get("confidence",0)))
 except (KeyError,TypeError,ValueError,OverflowError):return None
 if not all(math.isfinite(x) for x in (dv,da,dd,intensity,confidence)):return None
 distance=math.sqrt((dv/2)**2+da**2+dd**2)/math.sqrt(3)
 return max(0,min(1,distance*intensity*confidence))

def _sourced_affect(store,row,account,chat,enabled):
 if not enabled:return None
 return store._db.execute(
  "SELECT me.label,me.valence,me.arousal,me.dominance,me.intensity,me.confidence,me.source_id,me.observed_at,me.is_current "
  "FROM memory_emotions me JOIN sources s ON s.account=? AND s.chat=? AND s.subject_id=? AND s.memory_id=me.memory_id AND s.source_id=me.source_id "
  "JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id "
  "WHERE me.memory_id=? ORDER BY me.observed_at DESC,me.source_id LIMIT 1",
  (account,chat,row["subject_id"],row["id"])).fetchone()

def _fact_item(store,row,account,chat,episode_topic):
 meta=store._memory_metadata(row,account,chat)
 item={"id":row["id"],"subjectId":row["subject_id"],"subject":row["subject"],"kind":row["kind"],"slot":row["slot"],
  "content":row["content"],"importance":row["importance"],"confidence":row["confidence"],"observedAt":row["observed_at"],
  "createdAt":row["created_at"],"updatedAt":row["updated_at"],"archived":meta["archived"],"status":meta["status"],
  "claimState":meta["claimState"],"conflictIds":meta["conflictIds"],"topicKey":episode_topic,
  "memoryType":meta["memoryType"],"memoryTypes":meta["memoryTypes"],"hasEvidence":meta["hasEvidence"]}
 if "temporal" in meta:item["temporal"]=meta["temporal"]
 if "emotion" in meta:item["emotion"]=meta["emotion"]
 return item

def _gen(store,account,chat):
 value=type(store)._generation(store,account,chat);store._db.commit();return value

def expand_associations(store,body,limit=2):
 """Expand explicitly seeded, source-backed memories within one hard scope."""
 seed_anchors=None;anchors=[]
 def finish(result):return _association_diagnostics(result,seed_anchors,anchors)
 if not isinstance(body,dict):raise ValueError("body must be an object")
 if store._perspective(body)!="self":raise ValueError("association recall supports only self perspective")
 account,chat=store._scope(body);subjects=_scope_subjects(body,required=True,limit=MAX_SUBJECTS)
 ids=body.get("memoryIds");expected=body.get("expectedGeneration");original=body.get("originalQuery",body.get("query",""));query=body.get("query","")
 basis=body.get("queryBasis","literal_query");include_history=body.get("includeSuperseded",False);include_archived=body.get("includeArchived",False)
 if not isinstance(ids,list) or not 1<=len(ids)<=MAX_SEEDS or any(not isinstance(x,str) or not 1<=len(x)<=128 for x in ids):raise ValueError("memoryIds must contain 1..12 IDs")
 ids=list(dict.fromkeys(ids))
 if type(expected) is not int or expected<0:raise ValueError("expectedGeneration is required")
 if type(include_history) is not bool or type(include_archived) is not bool:raise ValueError("history flags must be boolean")
 if type(limit) is not int or isinstance(limit,bool) or not 1<=limit<=MAX_EXTRA:raise ValueError("limit must be 1..2")
 if basis=="literal":basis="literal_query"
 if basis not in {"literal_query","resolved_reference"}:raise ValueError("queryBasis must be literal_query or resolved_reference")
 if not isinstance(original,str) or len(original)>4000 or not isinstance(query,str) or len(query)>4000:raise ValueError("originalQuery and query must be bounded")
 anchor_query=_clean(query if basis=="resolved_reference" else original);direction=_direction(original)
 contrast_requested=_transition_query(original,body);families=_families_in_query(original)
 if not anchor_query:return finish({"ok":True,"stale":False,"generation":expected,"items":[],"links":[],"scanned":0,"rowsRead":0,"queryCount":0,"queryBasis":basis,"reason":"empty_anchor_query"})
 with store._lock:
  db=store._db;generation=_gen(store,account,chat)
  if generation!=expected:
   db.commit();return finish({"ok":True,"stale":True,"generation":generation,"items":[],"links":[],"scanned":0,"rowsRead":0,"queryCount":0,"queryBasis":basis})
  sm,im=",".join("?" for _ in subjects),",".join("?" for _ in ids)
  history="(m.active=1 OR ?)";archives="(? OR NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id))"
  view_clause="m.perspective='self' AND " if "perspective" in {r[1] for r in db.execute("PRAGMA table_info(memories)")} else ""
  sourced=("EXISTS(SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat "
   "AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id WHERE s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id AND s.memory_id=m.id)")
  seed_sql=("SELECT m.rowid AS rowid,m.*,e.topic_key,mt.time_text,mt.precision,mt.event_start,mt.event_end,mt.event_status FROM memories m JOIN episode_facts ef ON ef.memory_id=m.id "
   "JOIN episodes e ON e.id=ef.episode_id AND e.account=m.account AND e.chat=m.chat AND e.subject_id=m.subject_id "
   "LEFT JOIN memory_time mt ON mt.memory_id=m.id "
   "WHERE "+view_clause+"m.account=? AND m.chat=? AND m.subject_id IN ("+sm+") AND m.id IN ("+im+") AND "+history+" AND "+archives+" AND "+sourced+
   " ORDER BY m.subject_id,e.topic_key,m.id LIMIT ?")
  seed_rows=db.execute(seed_sql,(account,chat,*subjects,*ids,int(include_history),int(include_archived),MAX_SCAN+1)).fetchall()
  seed_count=len(seed_rows)
  if seed_count>MAX_SCAN:
   db.commit();return finish({"ok":True,"stale":False,"generation":generation,"items":[],"links":[],"scanned":MAX_SCAN,"rowsRead":MAX_SCAN,"queryCount":1,"queryBasis":basis,"budgetExhausted":True})
  seeds=[]
  for row in seed_rows:
   topic=_clean(row["topic_key"])
   if not _named(topic):continue
   seed=dict(row);seed["topic_key"]=topic;tag=_sourced_affect(store,row,account,chat,ensure_schema(store)["emotion"]);seed["_emotion"]=dict(tag) if tag else None
   seeds.append(seed)
  if {row["id"] for row in seeds}!=set(ids):
   db.commit();return finish({"ok":True,"stale":False,"generation":generation,"items":[],"links":[],"scanned":seed_count,"rowsRead":seed_count,"queryCount":1,"queryBasis":basis,"reason":"invalid_seed_or_missing_topic"})
  pairs=sorted({(row["subject_id"],row["topic_key"]) for row in seeds});seed_anchors={};query_tokens=_entity_tokens(anchor_query)
  for seed in seeds:
   shared=_entity_tokens(seed["topic_key"])&_entity_tokens(seed["content"])&query_tokens
   for anchor in shared:seed_anchors.setdefault(anchor,set()).add(seed["id"])
  anchors=_select_anchors(seed_anchors)
  relation=" OR ".join("(m.subject_id=? AND e.topic_key=?)" for _ in pairs) or "0";pair_args=[v for pair in pairs for v in pair];fts_args=[]
  if anchors:
   extra=[]
   ftsable=[x for x in anchors if len(x)>=3]
   if ftsable and getattr(store,"_has_fts",False):
    extra.append("m.rowid IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?)")
    fts_args.append(' OR '.join('"'+x.replace('"','""')+'"' for x in ftsable))
   for x in anchors:
    extra.append("m.content LIKE ?");fts_args.append("%"+x+"%")
   relation="("+relation+") OR "+" OR ".join(extra)
  remaining=MAX_SCAN-seed_count
  if remaining<=0 or (not pairs and not anchors):
   db.commit();return finish({"ok":True,"stale":False,"generation":generation,"items":[],"links":[],"scanned":seed_count,"rowsRead":seed_count,"queryCount":1,"queryBasis":basis,"budgetExhausted":remaining<=0})
  candidate_sql=("SELECT m.rowid AS rowid,m.*,e.topic_key,mt.time_text,mt.precision,mt.event_start,mt.event_end,mt.event_status FROM memories m JOIN episode_facts ef ON ef.memory_id=m.id "
   "JOIN episodes e ON e.id=ef.episode_id AND e.account=m.account AND e.chat=m.chat AND e.subject_id=m.subject_id "
   "LEFT JOIN memory_time mt ON mt.memory_id=m.id "
   "WHERE "+view_clause+"m.account=? AND m.chat=? AND m.subject_id IN ("+sm+") AND ("+relation+") AND m.id NOT IN ("+im+") "
   "AND "+history+" AND "+archives+" AND "+sourced+" GROUP BY m.id,e.topic_key,mt.time_text,mt.precision,mt.event_start,mt.event_end,mt.event_status ORDER BY m.updated_at DESC,m.id,e.topic_key LIMIT ?")
  args=[account,chat,*subjects,*pair_args,*fts_args,*ids,int(include_history),int(include_archived),remaining]
  candidates=db.execute(candidate_sql,args).fetchall();rows_read=seed_count+len(candidates);db.commit()
  if remaining and len(candidates)==remaining:
   latest=_gen(store,account,chat);return finish({"ok":True,"stale":latest!=generation,"generation":latest,"items":[],"links":[],"scanned":rows_read,"rowsRead":rows_read,"queryCount":2,"candidateQueryCount":1,"queryBasis":basis,"budgetExhausted":True})
  affect_schema=ensure_schema(store)["emotion"];candidate_rows=[]
  for row in candidates:
   topic=_clean(row["topic_key"])
   if not _named(topic):continue
   candidate=dict(row);candidate["topic_key"]=topic;tag=_sourced_affect(store,row,account,chat,affect_schema);candidate["_emotion"]=dict(tag) if tag else None
   candidate_rows.append(candidate)
  ranked={}
  for candidate in candidate_rows:
   best=None
   for seed in seeds:
    if seed["subject_id"]!=candidate["subject_id"]:continue
    same=_norm_topic(seed["topic_key"])==_norm_topic(candidate["topic_key"])
    if same:gate,anchor="shared_topic",seed["topic_key"]
    else:
     anchor=_shared_entity(seed,candidate,anchor_query)
     if not anchor:continue
     gate="shared_entity"
    if not _topic_in_query(seed["topic_key"],anchor_query):continue
    tscore,relation_name,tbasis=_time_signal(seed,candidate,direction)
    if tbasis=="event" and tscore is None:continue
    axes={};weighted=[]
    if not same and tscore is not None:
     weight=EVENT_TIME_WEIGHT if tbasis=="event" else OBSERVED_TIME_WEIGHT
     axes["time"]={"score":round(tscore,5),"basis":tbasis,"relation":relation_name};weighted.append((tscore,weight))
    contrast=None
    if contrast_requested and tbasis=="event" and relation_name=="after":
     contrast=_contrast(seed,candidate)
     if contrast is not None and len(families)>=2:
      left=_LABEL_TO_GROUP.get(str(seed["_emotion"]["label"]).casefold()) if seed.get("_emotion") else None
      right=_LABEL_TO_GROUP.get(str(candidate["_emotion"]["label"]).casefold()) if candidate.get("_emotion") else None
      # A matched starting feeling does not license a different destination:
      # calm is positive, but it is not the explicitly requested excitement.
      if left==families[0] and right is not None and right!=families[-1]:continue
      if (left,right)!=(families[0],families[-1]):contrast=None
     if contrast is not None and contrast>0:
      axes["emotionalContrast"]={"score":round(contrast,5),"basis":"ordered_event_PAD"};weighted.append((contrast,EMOTION_CONTRAST_WEIGHT))
    # Observation proximity is weaker evidence, not a dated event relation.
    # Do not normalize its sole 0.2 weight back to a full-strength score.
    normalizer=max(1.0,sum(w for _,w in weighted)) if tbasis=="observed" else sum(w for _,w in weighted)
    score=round(sum(v*w for v,w in weighted)/normalizer,6) if weighted else None
    link={"src":"association","seedId":seed["id"],"memoryId":candidate["id"],"subjectId":candidate["subject_id"],
     "anchor":anchor,"linkType":"emotional_contrast" if "emotionalContrast" in axes else gate,
     "relation":relation_name if tbasis=="event" else "nearby_observations" if tbasis=="observed" else "unknown",
     "timeBasis":tbasis,"seedEventStart":seed.get("event_start"),"seedEventEnd":seed.get("event_end"),
     "eventStart":candidate.get("event_start"),"eventEnd":candidate.get("event_end"),"queryBasis":basis,
     "gate":{"topic":seed["topic_key"],"kind":gate},"axes":axes,"score":score}
    rank=(score is not None,score if score is not None else -1,axes.get("emotionalContrast",{}).get("score",-1),
          -candidate["updated_at"],candidate["id"],seed["id"])
    if best is None or rank>best[0]:best=(rank,link,candidate)
   if best:ranked[candidate["id"]]=best[1:]
  chosen=sorted(ranked.values(),key=lambda pair:(pair[0]["score"] is None,-(pair[0]["score"] if pair[0]["score"] is not None else 0),-pair[1]["updated_at"],pair[1]["id"],pair[0]["seedId"]))[:limit]
  finalids=list(dict.fromkeys([*ids,*[row["id"] for _,row in chosen]]));fresh={}
  for mid in finalids:
   check=store.revalidate({"accountScope":account,"chatKey":chat,"subjectIds":subjects,"memoryIds":[mid],
    "expectedGeneration":generation,"includeSuperseded":include_history,"includeArchived":include_archived})
   if check.get("stale") or check.get("generation")!=generation:
    latest=_gen(store,account,chat);return finish({"ok":True,"stale":True,"generation":latest,"items":[],"links":[],"scanned":rows_read,"rowsRead":rows_read,"queryCount":2+len(finalids),"candidateQueryCount":1,"queryBasis":basis})
   if check.get("items") and check["items"][0].get("hasEvidence") is True:fresh[mid]=check["items"][0]
  if any(mid not in fresh for mid in ids):
   latest=_gen(store,account,chat);return finish({"ok":True,"stale":latest!=generation,"generation":latest,"items":[],"links":[],"scanned":rows_read,"rowsRead":rows_read,"queryCount":2+len(finalids),"candidateQueryCount":1,"queryBasis":basis,"reason":"seed_revalidation_failed"})
  out,links=[],[]
  for link,row in chosen:
   item=fresh.get(row["id"])
   if item is None:continue
   item={**item,"topicKey":row["topic_key"]};tag=row.get("_emotion")
   if tag:item["emotion"]={"label":tag["label"],"valence":tag["valence"],"arousal":tag["arousal"],"dominance":tag["dominance"],"intensity":tag["intensity"],"confidence":tag["confidence"],"sourceId":tag["source_id"],"observedAt":tag["observed_at"],"current":bool(tag["is_current"])}
   out.append(item);links.append(link)
  latest=_gen(store,account,chat)
  if latest!=generation:return finish({"ok":True,"stale":True,"generation":latest,"items":[],"links":[],"scanned":rows_read,"rowsRead":rows_read,"queryCount":2+len(finalids),"candidateQueryCount":1,"queryBasis":basis})
  return finish({"ok":True,"stale":False,"generation":generation,"items":out,"links":links,"associationItemIds":[x["id"] for x in out],
   "associationLinks":links,"wormholeLinks":links,"scanned":rows_read,"rowsRead":rows_read,"queryCount":2+len(finalids),
   "candidateQueryCount":1,"queryBasis":basis,"budgetExhausted":False})

_PHASE_SUFFIXES=("筹备","研发","开发","上线","交付","复审","初审","验收","维护","运维","进展","启动","建设","设计","测试","联调","完成","暂停","延期","发布","部署","复核")
_AMBIGUITY_QUERY=re.compile(r"(?:同名|重名|另一个|不同(?:的)?对象|不是同一个|不一定是同一个|是否同一个|是不是同一个|分别|another|namesake|same name|different object)",re.I)

def _complete_object_name(topic):
 """Strip only a bounded, explicit stage suffix; never infer identity from overlap."""
 value=_norm_topic(topic)
 for _ in range(3):
  changed=False
  for suffix in sorted(_PHASE_SUFFIXES,key=len,reverse=True):
   normalized=_norm_topic(suffix)
   if value.endswith(normalized) and len(value)>len(normalized):
    value=value[:-len(normalized)];changed=True;break
  if not changed:break
 return value

def _has_generic_ambiguity(query,*contents):
 return any(_AMBIGUITY_QUERY.search(_clean(value)) for value in (query,*contents))

def _is_full_object(value):
 return bool(value and value not in _GENERIC_CJK and _entity_tokens(value))

def adopt_associations(store,body,expansion):
 """Apply a read-only full-name identity gate to an already bounded expansion."""
 result=dict(expansion) if isinstance(expansion,dict) else {"ok":False,"items":[],"links":[]}
 result["identityRejectedIds"]=[];result["identityValidationCalls"]=0
 original_items=result.get("items",[]);original_links=result.get("links",[])
 if result.get("stale") is True or not isinstance(body,dict) or not isinstance(original_items,list) or not isinstance(original_links,list):
  if result.get("stale") is True:
   result.update(items=[],links=[],associationItemIds=[],associationLinks=[],wormholeLinks=[])
  return result
 if store._perspective(body)!="self":raise ValueError("association recall supports only self perspective")
 account,chat=store._scope(body);subjects=_scope_subjects(body,required=True,limit=MAX_SUBJECTS)
 seed_ids=list(dict.fromkeys(x for x in body.get("memoryIds",[]) if isinstance(x,str)))
 target_ids=list(dict.fromkeys(x.get("id") for x in original_items if isinstance(x,dict) and isinstance(x.get("id"),str)))
 if not seed_ids or not target_ids:
  result.update(items=[],links=[],associationItemIds=[],associationLinks=[],wormholeLinks=[])
  return result
 expected=body.get("expectedGeneration")
 basis=body.get("queryBasis","literal_query");query=body.get("query","")
 if basis in {"literal","literal_query"}:anchor_query=body.get("originalQuery",query)
 elif basis=="resolved_reference":anchor_query=query
 else:anchor_query=""
 if not isinstance(anchor_query,str):anchor_query=""
 seed_ids=seed_ids[:MAX_SEEDS];target_ids=target_ids[:MAX_EXTRA]
 all_ids=list(dict.fromkeys([*seed_ids,*target_ids]));validated={};calls=0;stale=False
 for start in range(0,len(all_ids),12):
  calls+=1
  checked=store.revalidate({"accountScope":account,"chatKey":chat,"subjectIds":subjects,"memoryIds":all_ids[start:start+12],
   "expectedGeneration":expected,"includeSuperseded":False,"includeArchived":False})
  if checked.get("ok") is not True or checked.get("stale") is True or checked.get("generation")!=expected:
   stale=True;break
  validated.update((x.get("id"),x) for x in checked.get("items",[]) if isinstance(x,dict) and isinstance(x.get("id"),str))
 result["identityValidationCalls"]=calls
 if stale:
  result.update(stale=True,items=[],links=[],associationItemIds=[],associationLinks=[],wormholeLinks=[],identityRejectedIds=target_ids)
  return result
 by_id={x.get("id"):x for x in original_items if isinstance(x,dict)}
 rejected=[];accepted=[];selected=[]
 query_norm=_norm_topic(anchor_query)
 for link in original_links:
  if not isinstance(link,dict):continue
  sid,mid=link.get("seedId"),link.get("memoryId")
  seed=validated.get(sid);target=validated.get(mid)
  visible=by_id.get(mid)
  if not seed or not target or not visible or seed.get("hasEvidence") is not True or target.get("hasEvidence") is not True:
   if isinstance(mid,str):rejected.append(mid)
   continue
  if any(row.get("status")!="current" or row.get("claimState")!="current" or row.get("archived") is True for row in (seed,target)):
   rejected.append(mid);continue
  if seed.get("subjectId") not in subjects or target.get("subjectId")!=seed.get("subjectId") or target.get("subjectId") not in subjects:
   rejected.append(mid);continue
  seed_topic=seed.get("topicKey");target_topic=target.get("topicKey")
  seed_content=seed.get("content");target_content=target.get("content")
  if not all(isinstance(x,str) and x for x in (seed_topic,target_topic,seed_content,target_content)) or _has_generic_ambiguity(anchor_query,seed_content,target_content):
   rejected.append(mid);continue
  same=_norm_topic(seed_topic)==_norm_topic(target_topic)
  if same:
   object_name=_complete_object_name(seed_topic)
   valid=bool(_is_full_object(object_name) and object_name in query_norm)
  else:
   left,right=_complete_object_name(seed_topic),_complete_object_name(target_topic)
   object_name=left if left==right else ""
   seed_identity={"topic_key":seed_topic,"content":seed_content}
   target_identity={"topic_key":target_topic,"content":target_content}
   shared_anchor=_shared_entity(seed_identity,target_identity,anchor_query)
   anchor_tokens=_entity_tokens(seed_topic)&_entity_tokens(target_topic)&_entity_tokens(seed_content)&_entity_tokens(target_content)&_entity_tokens(anchor_query)
   link_anchor=_clean(link.get("anchor"))
   valid=bool(_is_full_object(object_name) and shared_anchor and link_anchor in anchor_tokens and object_name in query_norm and object_name in _norm_topic(seed_topic)
    and object_name in _norm_topic(target_topic) and object_name in _norm_topic(seed_content)
    and object_name in _norm_topic(target_content))
  if valid and _topic_in_query(seed_topic,anchor_query):
   accepted.append(link);selected.append(target)
  else:rejected.append(mid)
 accepted_ids={link.get("memoryId") for link in accepted}
 unique={}
 for item in selected:
  if item.get("id") in accepted_ids:unique[item.get("id")]=item
 filtered=[unique[mid] for mid in dict.fromkeys(link.get("memoryId") for link in accepted) if mid in unique]
 final_state=store.context_state({"accountScope":account,"chatKey":chat,"subjectIds":subjects})
 if final_state.get("ok") is not True or final_state.get("generation")!=expected:
  result.update(stale=True,items=[],links=[],associationItemIds=[],associationLinks=[],wormholeLinks=[],identityRejectedIds=target_ids)
  return result
 result.update(items=filtered,links=accepted,associationItemIds=[x["id"] for x in filtered],
  associationLinks=accepted,wormholeLinks=accepted,identityRejectedIds=list(dict.fromkeys(rejected)))
 return result

__all__=["MAX_SEEDS","MAX_SUBJECTS","MAX_SCAN","MAX_EXTRA","expand_associations","adopt_associations"]
