"""Bounded provenance checks, not a general semantic entailment model.

Only source-local self assertions can support a derived user understanding.
The return value contains codes/booleans, never retained source wording.
"""
import re
UNCERTAIN=re.compile(r'可能(?!性)|也许|或许|不确定|不一定|大概|似乎|好像|猜测|我猜(?!中|对|出|谜|拳|题|歌|答案|数字|猜|看)|不清楚\s*(?:是否|是不是|能否|会不会)|推测|说不准|未必|\b(?:maybe|might|perhaps|probably)\b|not sure',re.I)
CONDITIONAL=re.compile(r'如果|假如|假设|要是|万一|倘若|倘使|要不是|假使|假若|即使|即便|哪怕|如若|若是|若非|纵使|纵然|\b(?:if|would|suppose|supposing)\b',re.I)
HYPOTHETICAL_DISCLAIMER=re.compile(r'(?:这|那)?(?:只是|仅(?:仅)?是)(?:一个)?假设|\b(?:just|only) (?:a )?hypothe(?:tical|sis)\b',re.I)
PAST_SCOPE=re.compile(r'以前|之前|曾经|过去|小时候|儿时|童年(?:时)?|从前|当年|\b(?:used to|previously|in the past|as a child|when I was (?:a child|young))\b',re.I)
CURRENT_SCOPE=re.compile(r'现在|目前|如今|\b(?:now|currently)\b',re.I)
DURABLE=re.compile(r'以后|平时|一向|通常|一般|长期|一直|习惯|\b(?:usually|always|prefer)\b',re.I)
TRANSIENT=re.compile(r'本次|这次|这一轮|这回|今天先|暂时|仅此一次|\b(?:this time|for now)\b',re.I)
QUOTES=re.compile(r'```[\s\S]*?```|`[^`]*`|“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"|‘[^’]*’|^[ \t]*>.*$',re.M)
RELATION=r'朋友|同事|同学|家人|妈妈|爸爸|爸|妈|爹|父亲|母亲|父母|哥哥|姐姐|弟弟|妹妹|哥|姐|弟|妹|儿子|女儿|孩子|妻子|丈夫|伴侣|男朋友|女朋友|室友|老师|老板'
THIRD=re.compile(r'^(?:我(?:的)?)?(?:'+RELATION+r')|^(?:别人|有人|他|她|他们|她们)|^(?:my\s+(?:friend|colleague|father|mother|brother|sister|partner)|he\b|she\b|they\b)',re.I)
SELF=re.compile(r'^(?:我(?!们)|本人)(?!的?(?:'+RELATION+r'))|^I\b',re.I)
SELF_REPORT=re.compile(r'^(?:我|本人)(?:只是|正在|在|要)?(?:引用|转述|复述|摘录|听说|听到.{0,12}说)',re.I)
CONFIRM=re.compile(r'更正|纠正|确认|确定|肯定|明确|\b(?:confirm|correction|definitely)\b',re.I)
NEGATIVE=re.compile(r'不(?:太)?喜欢|不吃|不学|不再|从不|并不|讨厌|\b(?:not|never|dislike)\b',re.I)
def _plain(s):return re.sub(r'[\s\ue000\ue001]+','',str(s).lower())
def _grams(s):
 s=re.sub(r'^(?:用户|本人|该用户|我|the user|user)','',_plain(s))
 return {s[i:i+2] for i in range(max(0,len(s)-1))}
def _clauses(s):
 return [x.strip() for x in re.split(r'[，,。；;！？!?\n]|(?:但是|可是|不过|然而|但|而我|至于我)',s.replace('而我','，我').replace('至于我','，我')) if x.strip()]
def _mask_quote(match):
 raw=match.group(0);inner=raw[1:-1]
 if raw[:1] in {'“','「','『','"','‘'} and 0<len(inner)<=32 and not re.search(r'我|本人|喜欢|认为|觉得|说|[。！？?!]|\bI\b|\blike\b',inner,re.I):return '\ue000'+inner+'\ue001'
 return ' '*len(raw)

def has_uncertainty(text):
 value=QUOTES.sub(_mask_quote,str(text or ''))
 return bool(UNCERTAIN.search(re.sub(r'\ue000.*?\ue001',' ',value)))

def _masked_scopes(source):
 marked=re.sub(r'(?:但是|可是|不过|然而|但|而|至于)(?=我)',',__own__',str(source or ''))
 return QUOTES.sub(_mask_quote,marked)

def _correction_clauses(masked,*,destructive=False):
 # Only adjacent, unquoted clauses form a correction. Do not borrow a
 # first-person subject from a reporting frame or across sentence boundaries.
 scope_id=0
 for match in re.finditer(r'((?:[^。；;！？!?\n.]|\.(?!\s|$)|\.{2,})+)([。；;！？!?\n]|(?<!\.)\.(?=\s|$)|$)', masked):
  sentence,ending=match.groups()
  if ending in {'？','?'} or sentence.rstrip().endswith(('吗','么')):continue
  sentence_condition=bool(destructive and HYPOTHETICAL_DISCLAIMER.search(re.sub(r'\ue000.*?\ue001',' ',sentence)))
  conditional=sentence_condition;past=False;scope_id+=1
  parts=re.split(r'[，,]|…+|\.{2,}',sentence)
  for index,part in enumerate(parts):
   clause=part.strip()
   if not clause:continue
   # Explicit recording instructions select the enclosed value; the wrapper
   # is maintenance language, not a third-party subject or a new fact.
   selected=re.fullmatch(r'(?:现在)?(?:明确)?按(.{1,80})(?:来记|记录|为准)',clause)
   current_selection=bool(selected and clause.startswith('现在'))
   if selected:clause=('现在' if clause.startswith('现在') else '')+'我'+selected[1]
   following=parts[index+1].strip() if index+1<len(parts) else ''
   if re.fullmatch(r'(?:其实)?(?:不对|才不是呢|没有)',following):continue
   if re.search(r'(?:其实不对|才不是呢|不对|没有)$',clause):continue
   # The rejected object must not become positive support via lexical overlap.
   if re.match(r'^(?:我说的)?不是',clause):continue
   previous=parts[index-1].strip() if index else ''
   if re.match(r'^是(?!不是)',clause) and re.match(r'^(?:我说的)?不是[^，,。；;]+$',previous):
    clause='我'+clause
   for clause in _clauses(clause):
    # Keep leading qualifiers even when their own clause is not a candidate.
    # Conservatively inherit past scope across a comma without an explicit
    # current marker, even when the next first-person clause changes topic.
    rules=re.sub(r'\ue000.*?\ue001',' ',clause.removeprefix('__own__')).strip()
    rules=re.sub(r'^(?:(?:更正|纠正|确认|后来|其实|至于|明确)[：: ]*)+','',rules)
    front_temporal=bool(CURRENT_SCOPE.match(rules) or PAST_SCOPE.match(rules))
    rules=re.sub(r'^(?:我(?!们)|本人|I\b)\s*','',rules,flags=re.I)
    own_reset=clause.startswith('__own__')
    if own_reset:
     # A contrast starts fresh; the clause's own temporal prefix still applies.
     conditional=past=False;scope_id+=1
    temporal=CURRENT_SCOPE.match(rules) or PAST_SCOPE.match(rules)
    if CURRENT_SCOPE.search(rules):
     # An explicit current marker anywhere in the clause (including after
     # its subject) ends profile qualifier scope. Destructive corrections need
     # an independent recording instruction: a hypothetical can concern now.
     if not destructive or not conditional or current_selection:
      conditional=past=False
      if not own_reset:scope_id+=1
    elif temporal:
     past=True
     if not conditional or (front_temporal and not destructive) or own_reset:
      conditional=False
      if not own_reset:scope_id+=1
    if temporal:
     rules=re.sub(r'^(?:我(?!们)|本人|I\b)\s*','',rules[temporal.end():].lstrip('：: '),flags=re.I)
    # A new temporal qualifier may itself introduce another condition.
    if CONDITIONAL.search(rules):conditional=True
    if sentence_condition:conditional=True
    yield clause,conditional,past,scope_id

def correction_is_conditional(content,source,claim_text=None):
 """Fence destructive corrections using the same source-local qualifier scopes.

 This deliberately does not require profile entailment: legacy facts and
 source-less supersedes keep their existing contract. A narrowed claimText
 cannot erase a condition in the original source. Independent statements and
 explicit current recording instructions can end it; bare time words cannot
 authorize a destructive correction of a hypothetical.
 """
 # SourceTracing bounds originalText at 100000; do not truncate to the shorter
 # profile-assessment window and lose a late condition around an excerpt.
 masked=_masked_scopes(str(source or '')[:100_000]);need=_grams(content);candidates=[];conditioned=[]
 for index,(clause,conditional,_,_) in enumerate(_correction_clauses(masked,destructive=True)):
  rules=re.sub(r'\ue000.*?\ue001',' ',clause)
  conditional=bool(conditional or CONDITIONAL.search(rules))
  conditioned.append(conditional)
  score=len(need&_grams(clause))
  if score>=2 or (claim_text and str(claim_text).strip() in clause):
   candidates.append((score,index,conditional))
 if candidates:return max(candidates)[2]
 # If the candidate cannot be aligned, a condition is not correction authority.
 # Questions are omitted by the shared iterator, so include their literal cue
 # only when there is no independent statement to assess.
 return any(conditioned) or (not conditioned and bool(CONDITIONAL.search(masked)))

def assess_source(content,source,claim_text=None):
 source=str(source or '')[:4000];content=str(content or '')[:500]
 masked=_masked_scopes(source);need=_grams(content)
 # A named rejected object outranks a weaker match to the shared predicate
 # ('学的是Go' must not support '学的是Rust'). Never use masked quotes here.
 rejected=re.findall(r'(?:^|[，,])\s*(?:我说的)?不是([^，,。；;！？!?\n]+)',masked)
 if any(_plain(content).rstrip('。.!！').endswith(_plain(value)) for value in rejected if _plain(value)):
  return {'version':2,'eligible':False,'uncertain':True,'classification':'source_polarity_mismatch','durable':False,'transient':False}
 candidates=[];third=False;report_next=False
 for index,(clause,conditional,past,scope_id) in enumerate(_correction_clauses(masked)):
  own_reset=clause.startswith('__own__');clause=clause.removeprefix('__own__')
  inherited_report=report_next and not own_reset
  report_next=bool(re.search(r'(?:说|说道|表示|写道|原文如下|原话是|引用|转述)[：: ]*$',clause)) and not bool(SELF.search(clause))
  rules=re.sub(r'\ue000.*?\ue001',' ',clause)
  clause=re.sub(r'^(?:更正|纠正|确认|现在|目前|如今|后来|其实|至于|明确)[：: ]*','',clause)
  score=len(need&_grams(clause));literal=bool(claim_text and str(claim_text).strip() in clause)
  if score<2:continue
  if inherited_report:third=True;continue
  if THIRD.search(clause) or SELF_REPORT.search(clause):third=True;continue
  explicit=bool(SELF.search(clause))
  # An unquoted fragment can be an ordinary first-person answer, but a
  # reporting frame such as 'he said I...' cannot borrow that authority.
  reported=bool(re.search(r'(?:他|她|朋友|同事|别人).{0,12}(?:说|觉得|认为|喜欢)|\b(?:said|says|thinks)\b',clause,re.I))
  if reported and not explicit:third=True;continue
  if not explicit and re.match(r'^[\u4e00-\u9fff]{2,4}(?:喜欢|偏好|希望|讨厌|认为|觉得)',clause) and not re.match(r'^(?:平时|通常|一直|一般|长期|以后)',clause):third=True;continue
  if not explicit and (re.search(r'[“”「」『』"]',clause) or not re.match(r'^(?:喜欢|不喜欢|偏好|讨厌|习惯|住在|来自|在学|正在学|最近|开始|工作|计划|平时|通常|一直|一般|长期|以后)|^(?:like|prefer|usually)\b',clause,re.I)):continue
  if re.search(r'(?:引用|转述|摘录)(?:一句|一下|原文|这段|如下|[：:])|原(?:文|话)(?:如下|是|[：:])',clause):continue
  hedged=bool(UNCERTAIN.search(rules))
  uncertain=bool(hedged or conditional or CONDITIONAL.search(rules))
  # A past assertion cannot establish an unqualified/current profile. Keep
  # inherited scope until a sentence boundary, independent contrast or an
  # explicit current clause.
  summary_rules=re.sub(r'\ue000.*?\ue001',' ',QUOTES.sub(_mask_quote,content))
  if (past or PAST_SCOPE.search(rules)) and (not PAST_SCOPE.search(summary_rules) or CURRENT_SCOPE.search(summary_rules)):
   continue
  # Polarity is clause-local. A compound preference such as
  # "不吃辣，喜欢清淡的面食" must not reject its own positive clause just
  # because another clause in the same summary carries a negation.
  clause_neg=bool(NEGATIVE.search(rules))
  matched_content_neg=None
  for content_clause in _clauses(summary_rules):
   if len(need&_grams(content_clause))<2 and not (claim_text and str(claim_text).strip() in content_clause):
    continue
   content_clause_neg=bool(NEGATIVE.search(content_clause))
   if matched_content_neg is None or content_clause_neg==clause_neg:
    matched_content_neg=content_clause_neg
    if content_clause_neg==clause_neg:break
  polarity_conflict=clause_neg!=(bool(NEGATIVE.search(summary_rules)) if matched_content_neg is None else matched_content_neg)
  candidates.append({'score':score,'index':index,'scope':scope_id,'hedged':hedged,'uncertain':uncertain,'polarityConflict':polarity_conflict,'confirmed':bool(CONFIRM.search(rules)) and not uncertain,'durable':bool(DURABLE.search(rules)),'transient':bool(TRANSIENT.search(rules))})
 if not candidates:return {'version':2,'eligible':False,'uncertain':True,'classification':'third_party' if third else 'quoted_or_unresolved' if QUOTES.search(source) else 'unresolved','durable':False,'transient':False}
 # An unrelated, less-aligned confirmation cannot clear this fact's hedge.
 best_score=max(x['score'] for x in candidates)
 confirmed=[x for x in candidates if x['confirmed'] and x['score']==best_score]
 target=max(confirmed or candidates,key=lambda x:(x['score'],x['index']))
 # Without an explicit newer confirmation, a source-local uncertainty cannot
 # be removed by summary confidence or a narrower supplied claim span.
 if target['polarityConflict']:return {'version':2,'eligible':False,'uncertain':True,'classification':'source_polarity_mismatch','durable':False,'transient':False}
 # Conditional uncertainty ends with its scope; lexical hedges still need
 # an explicit confirmation rather than confidence in a later summary.
 uncertain=target['uncertain'] or (not confirmed and any(x['uncertain'] and x['score']==best_score and (x['hedged'] or x['scope']==target['scope']) for x in candidates))
 return {'version':2,'eligible':True,'uncertain':uncertain,'classification':'uncertain_self' if uncertain else 'explicit_self','durable':target['durable'],'transient':target['transient']}

def _style_cues(text):
 text=str(text or '');want=set();avoid=set()
 for kind,pattern in [('brief',r'简洁|简短|简略|短答|只要结论|一句话|\bbrief\b|\bconcise\b'),('detailed',r'详细|完整(?:解释|推导|展开|步骤)|展开|逐步|长篇(?:地)?(?:论述|说明|分析|回答|回复)|逐点(?:说明|解释|分析|阐述|论述)|\bdetailed\b|in detail|step.by.step')]:
  for match in re.finditer(pattern,text,re.I):
   # Asking about a style term is not itself an instruction to use it.
   if re.match(r'^[”」』"’]?(?:这个词|一词|这个术语|这句话|是什么意思|的意思|怎么翻译)',text[match.end():]):continue
   # A negation in the previous clause must not negate the next instruction.
   prefix=re.split(r'[，,。；;！？!?\n]',text[:match.start()])[-1][-12:]
   (avoid if re.search(r'不要|别|不必|不用|无需|不喜欢|不希望|不想|not\s*|don.t\s*',prefix,re.I) else want).add(kind)
 return want,avoid
def style_compatible(query,content):
 want,avoid=_style_cues(query);old,old_avoid=_style_cues(content)
 if old&avoid or want&old_avoid:return False
 if want=={'detailed'} and old=={'brief'}:return False
 if want=={'brief'} and old=={'detailed'}:return False
 return True
