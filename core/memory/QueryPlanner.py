"""Cheap, deterministic per-turn memory retrieval planner.

This module does not call a language model, change permissions, or interpret a
retrieval score as factual confidence. The surrounding API must enforce scope.
"""
from __future__ import annotations

import re

DEFAULTS = {
    "enabled": False,
    "candidateLimit": 12,
    "implicitLimit": 2,
    "explicitLimit": 5,
    "evidenceLimit": 2,
    "evidenceChars": 800,
    "minRerankScore": 0.05,
    "explicitMinRerankScore": 0.005,
}

_SKIP = (
    re.compile(r"^(?:hi|hello|hey|thanks|thank you|ok|okay|got it|good morning|good night)[.!?, ]*$", re.I),
    re.compile(r"^(?:你好|您好|嗨|哈喽|在吗|早上好|下午好|晚上好|晚安|谢谢|多谢|收到|明白|嗯+|好+|行)(?:呀|哦|啦|呢|了|的|！|。|~)*$"),
)
_CLOCK = re.compile(r"(?:现在(?:几点|是什么时候)|现在的?(?:日期|时间)|今天(?:几号|日期)|当前(?:日期|时间)|what(?:'s| is) the (?:current )?(?:time|date)|what time is it|today's date)", re.I)
_EXPLICIT = re.compile(r"(?:记得|记住过|之前(?:跟我)?说过|上次(?:提到|说过|聊到)|我(?:以前|之前|当时)(?:说|提|告诉)|你(?:还)?记得|回忆一下|以前的原话|原话是什么|具体(?:说|写)了什么|根据(?:我的|之前的)记忆|what did i (?:say|tell you)|do you remember|what was the (?:original|exact) wording|last time (?:i|we) (?:said|discussed))", re.I)
_PERSONAL_LOOKUP = re.compile(r"(?:我(?:家|的).{0,12}(?:叫(?:什么|啥)|名字(?:是)?什么)|我.{0,16}(?:学|练|工作|住|开始).{0,12}(?:多久了|多长时间了)|我从什么时候开始)", re.I)
_SOURCE_REQUEST = re.compile(r"(?:你(?:是)?怎么(?:知道|记住|记得)|(?:你是)?根据哪(?:句|段|条)|(?:你是)?从哪(?:里|儿)?知道|哪(?:句|条|段).{0,8}(?:原话|消息|依据)|what (?:source|message)|how do you (?:know|remember))", re.I)
_HISTORY_STATE = re.compile(r"(?:原来|最初|更正前|修改前|更改前|旧版本|后来改成|后来换成|当时.*(?:学|住|喜欢|计划|工作)|以前.*(?:学|住|喜欢|计划|工作).*(?:后来|现在|改|换)|过去.*(?:偏好|安排|计划|学)|before (?:i|we) changed|used to (?:like|study|live)|what was .* before|previous version)", re.I)
_EXACT_EVIDENCE = re.compile(r"(?:原话|原文|一字不差|具体(?:句子|内容)|准确(?:内容|措辞)|记的(?:名字|编号|数字)|source wording|exact (?:quote|phrase|wording))", re.I)
_PROFILE = re.compile(r"(?:喜欢|偏好|不喜欢|不吃|过敏|讨厌|习惯|爱好|口味|吃什么|吃啥|晚饭|午饭|午餐|宵夜|点什么|菜单|食谱|好吃|学什么|正在学|工作|职业|住在|家里|我是谁|我的(?:背景|偏好|口味|习惯)|prefer|allergic|what should i eat|what.*(?:dinner|lunch)|usually eat|work as|live in|studying|my preference|what do i like)", re.I)
_EVENT = re.compile(r"(?:上次|明天|后天|下周|上周|昨天|今天|最近|这几天|这周|今晚|昨晚|今早|刚才|刚刚|计划|约定|安排|截止|完成|取消|哪天|什么时候|回头|后来|临时|下个月|last week|yesterday|tomorrow|next week|deadline|meeting|appointment|when did|what happened|recently|lately|just now)", re.I)


def _bounded(value, default, low, high, integer=True):
    if isinstance(value, bool):
        return default
    try:
        n = int(value) if integer else float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    if integer and value != n:
        return default
    if not low <= n <= high:
        return default
    return n


def _retrieval_settings(settings):
    settings = settings if isinstance(settings, dict) else {}
    retrieval = settings.get("retrieval") if isinstance(settings.get("retrieval"), dict) else settings
    out = dict(DEFAULTS)
    out.update({k: retrieval[k] for k in DEFAULTS if k in retrieval})
    out["candidateLimit"] = _bounded(out["candidateLimit"], 12, 1, 12)
    out["implicitLimit"] = _bounded(out["implicitLimit"], 2, 1, 5)
    out["explicitLimit"] = _bounded(out["explicitLimit"], 5, 1, 8)
    out["evidenceLimit"] = _bounded(out["evidenceLimit"], 2, 0, 8)
    out["evidenceChars"] = _bounded(out["evidenceChars"], 800, 0, 4000)
    score = _bounded(out["minRerankScore"], 0.05, 0.0, 1.0, integer=False)
    out["minRerankScore"] = score
    out["explicitMinRerankScore"] = _bounded(out["explicitMinRerankScore"], 0.005, 0.0, 1.0, integer=False)
    out["enabled"] = retrieval.get("enabled") is True
    out["timeZone"] = settings.get("timeZone", "Europe/London")
    return out


def plan_query(query, settings=None):
    """Return a bounded plan. Does not inspect or fabricate stored memories."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query is required")
    if len(query) > 4000:
        raise ValueError("query exceeds 4000 characters")
    cfg = _retrieval_settings(settings)
    q = " ".join(query.split())
    plan = {
        "enabled": cfg["enabled"], "action": "recall", "intent": "ordinary",
        "types": [], "limit": cfg["implicitLimit"],
        "candidateLimit": cfg["candidateLimit"], "includeArchived": False,
        "includeSuperseded": False, "expandEvidence": False,
        "evidenceLimit": 0, "evidenceChars": 0, "timeZone": cfg["timeZone"],
        "minRerankScore": cfg["minRerankScore"],
    }
    if not cfg["enabled"]:
        plan.update(action="disabled", intent="disabled", limit=0, candidateLimit=0)
        return plan
    time_requested = bool(_CLOCK.search(q))
    if time_requested:
        plan["timeRequested"] = True
        # A single message can ask for both the clock and stored history. Do
        # not drop memory retrieval just because it contains a time question.
        # A clock phrase such as 今天几号 contains 今天 itself; that is not an
        # independent event-memory request. Only inspect the remaining clauses.
        residual = _CLOCK.sub('', q)
        time_only = not (_EXPLICIT.search(residual) or _HISTORY_STATE.search(residual) or
                         _PROFILE.search(residual) or _EVENT.search(residual) or _EXACT_EVIDENCE.search(residual))
        if time_only:
            plan.update(action="clock", intent="current_time", limit=0, candidateLimit=0)
            return plan
    if q.strip("。！!？，, ") in ("原来如此", "原来是这样", "原来如此谢谢") or any(pattern.fullmatch(q) for pattern in _SKIP):
        plan.update(action="skip", intent="no_long_term_memory_needed", limit=0, candidateLimit=0)
        return plan
    unquoted = re.sub(r'```[\s\S]*?```|`[^`]*`|[“「『][^”」』]*[”」』]|"[^"]*"', ' ', q)
    history = bool(_HISTORY_STATE.search(q) or re.search(r'(?:先前|原先).{0,12}(?:学|住|喜欢|计划|工作)|后来(?:又)?(?:改成|改学|换成)', q)
                   or re.search(r'旧(?:说法|表述)|(?:更正前|修改前|最初|原先)的?(?:说法|表述)', unquoted))
    source_request = bool(_SOURCE_REQUEST.search(unquoted))
    explicit = bool(_EXPLICIT.search(q) or _PERSONAL_LOOKUP.search(q) or source_request)
    exact = bool(_EXACT_EVIDENCE.search(unquoted))
    plan['provenanceRequested'] = source_request or exact
    plan['expandEpisodes'] = bool(re.search(r'经过|后来|进展|怎么发展|为什么(?:改|换)|怎么(?:改|换)|发生了什么',unquoted))
    if re.search(r'20\d{2}',unquoted) and re.search(r'发生|做了|参加|完成|开始|结束|安排|活动|事件',unquoted) and not re.search(r'说过|告诉|消息|提到|原话',unquoted):
        from core.memory.TemporalMemory import TemporalMemory
        period=TemporalMemory.parse(unquoted)
        if period and period.get('eventStart') and period.get('eventEnd'):plan['timeRange']={'start':period['eventStart'],'end':period['eventEnd']}
    profile = bool(_PROFILE.search(q))
    event = bool(_EVENT.search(q))
    if history or explicit:
        plan["minRerankScore"] = cfg["explicitMinRerankScore"]
    if history:
        plan.update(intent="explicit_historical", types=["profile", "event", "record"],
                    limit=min(cfg["explicitLimit"], cfg["candidateLimit"]), includeArchived=True,
                    includeSuperseded=True)
    elif explicit:
        plan.update(intent="explicit_recall", types=["profile", "event", "record"],
                    limit=min(cfg["explicitLimit"], cfg["candidateLimit"]), includeArchived=True)
    elif profile and event:
        plan.update(intent="profile_event_context", types=["profile", "event", "record"],
                    limit=cfg["implicitLimit"])
    elif profile:
        plan.update(intent="profile_context", types=["profile", "record"], limit=cfg["implicitLimit"])
    elif event:
        plan.update(intent="event_context", types=["event", "record"], limit=cfg["implicitLimit"])
    if plan.get('timeRange'):
        plan.update(intent='explicit_temporal',types=['profile','event','record'],includeArchived=True,limit=min(cfg['explicitLimit'],cfg['candidateLimit']),minRerankScore=cfg['explicitMinRerankScore'])
    # Otherwise use a small untyped hybrid-retrieval budget; this catches
    # indirect mentions without making lexical rules a hard false-negative gate.
    # Change-detail questions can need predicates omitted from compact facts.
    # Reuse the bounded, source-linked evidence path rather than lowering the
    # relevance gate or treating a condensed fact as the entire source message.
    change_detail = bool(re.search(
        r'(?:有什么|有哪些|发生了?什么).{0,8}(?:变化|改变)|'
        r'(?:怎么|如何).{0,8}(?:变化|改变)|'
        r'what\s+(?:has\s+)?changed|what\s+(?:are\s+)?(?:the\s+)?changes|'
        r'how\s+.{0,24}changed', unquoted, re.I))
    plan["expandEvidence"] = bool(exact or source_request or change_detail)
    if plan["expandEvidence"]:
        plan["evidenceLimit"] = cfg["evidenceLimit"]
        plan["evidenceChars"] = cfg["evidenceChars"]
    plan["candidateLimit"] = max(plan["limit"], min(cfg["candidateLimit"], plan["limit"] * 2))
    return plan


__all__ = ["DEFAULTS", "plan_query"]
