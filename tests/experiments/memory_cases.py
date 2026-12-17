from __future__ import annotations

GROUPS = (
    'explicit_profile','semantic_recall','unknown_abstention','account_isolation',
    'chat_isolation','member_isolation','correction','temporal_filter',
    'association','emotion_history','source_evidence','context_budget','ordinary_chat_skip')

def build_cases():
    cases=[]
    def add(group, rows, query, present=(), absent=(), request=None, abstain=None,
            evidence=(), emotions=(), associations=()):
        cases.append({'id':f'{group}-{sum(c["group"]==group for c in cases)+1}',
          'group':group,'records':rows,'query':query,'request':request or {},
          'expect':{'presentKeys':list(present),'absentKeys':list(absent),
          'abstain':abstain,'evidenceKeys':list(evidence),'emotionKeys':list(emotions),
          'associationKeys':list(associations)}})
    def rec(key, content, slot='profile', topic=None, subject='p', scope=None,
            kind='fact', source=None, supersedesKey=None, emotion=None):
        r={'key':key,'content':content,'slot':slot,'subject':subject,'kind':kind,
           'topicKey':topic or key,'source':source or content}
        if scope:r['scope']=scope
        if supersedesKey:r['supersedesKey']=supersedesKey
        if emotion:r['emotion']=emotion
        return r
    triples=[('用户喜欢无糖豆浆','用户喜欢什么豆浆？'),('用户周末跑步','用户周末有什么习惯？'),('用户在学西班牙语','用户正在学什么语言？')]
    for i,(f,q) in enumerate(triples):add('explicit_profile',[rec('fact',f,topic=f'p{i}')],q,['fact'])
    triples=[('用户每周末去游泳','周末运动'),('用户傍晚骑车','晚上骑行习惯'),('用户午休听古典音乐','中午休息播放什么音乐')]
    for i,(f,q) in enumerate(triples):add('semantic_recall',[rec('fact',f,topic=f's{i}')],q,['fact'])
    triples=[('用户喜欢无糖豆浆','用户护照号码是多少？'),('用户在学西班牙语','用户家门牌号是什么？'),('用户周末跑步','用户银行卡余额是多少？')]
    for i,(f,q) in enumerate(triples):add('unknown_abstention',[rec('unrelated',f,topic=f'u{i}')],q,[],['unrelated'],abstain=True)
    for group,scope in [('account_isolation','other_account'),('chat_isolation','other_chat')]:
        for i,f in enumerate(('用户喜欢橙子','用户在学法语','用户周末徒步')):
            add(group,[rec('foreign',f,topic=f'{group}{i}',scope=scope)],'用户相关资料是什么？',[],['foreign'])
    for i,f in enumerate(('用户喜欢橙子','用户在学法语','用户周末徒步')):
        add('member_isolation',[rec('foreign',f,topic=f'm{i}',subject='q')],f,[],['foreign'])
    triples=[('用户喜欢红茶','用户改为喜欢绿茶','用户现在喜欢什么茶？'),('用户在学法语','用户改学德语','用户后来改学什么？'),('用户周末跑步','用户改为散步','用户现在周末做什么？')]
    for i,(a,b,q) in enumerate(triples):add('correction',[rec('old',a,topic=f'c{i}'),rec('new',b,topic=f'c{i}',supersedesKey='old')],q,['new'],['old'])
    for i,day in enumerate(('2026-10-03','2026-10-12','2026-10-22')):
        outside='2026-10-12' if day!='2026-10-12' else '2026-10-03'
        rows=[rec('event',f'{day}用户参加读书会',kind='event',topic=f'读书会{i}'),
              rec('outside',f'{outside}用户参加读书会',kind='event',topic=f'其他读书会{i}')]
        add('temporal_filter',rows,f'{day}参加了什么活动？',['event'],['outside'])
    for i,topics in enumerate([('计划甲','计划乙'),('活动甲','活动乙'),('项目甲','项目乙')]):
        rows=[rec('seed',f'星河{x}已经启动',slot='event',kind='event',topic=f'星河{x}') for x in topics[:1]]+[rec('linked',f'星河{x}已经完成',slot='event',kind='event',topic=f'星河{x}') for x in topics[1:]]
        add('association',rows,'星河事项关联情况',['seed'],associations=['linked'],request={'referenceKeys':['seed'],'contextQuery':rows[0]['topicKey']})
    emotion_rows=(('失望','disappointed',-.7,.65,.3),('兴奋','excited',.8,.8,.7),('担心','anxious',-.65,.75,.35))
    for i,(word,label,valence,arousal,dominance) in enumerate(emotion_rows):
        quote=f'我很{word}'
        tag={'label':label,'valence':valence,'arousal':arousal,'dominance':dominance,'intensity':.8,'confidence':.95,'evidenceText':quote}
        event=rec('event',f'星河项目{i}当时结束',slot='event',kind='event',topic=f'星河项目{i}',source=f'星河项目{i}当时结束。那时{quote}。',emotion=tag)
        add('emotion_history',[event],f'以前星河项目{i}的心情怎么样？',emotions=['event'])
    evidence_rows=(('偏好短消息','我偏好短消息。'),('周末不安排会议','我周末不安排会议。'),('只喝无糖茶','我只喝无糖茶。'))
    for i,(fact,quote) in enumerate(evidence_rows):
        row=rec('fact',fact,source=quote,topic=f'evidence{i}')
        add('source_evidence',[row],f'{fact}的原话是什么？',['fact'],request={'referenceKeys':['fact'],'contextQuery':fact},evidence=['fact'])
    for i,n in enumerate((2,5,8)):
        rows=[rec(f'f{j}',f'星河项目第{j}项已完成',slot='event',kind='event',topic='星河项目') for j in range(n)]
        add('context_budget',rows,'我之前说过的星河项目事项有哪些，请全部列出',[r['key'] for r in rows])
    for i,q in enumerate(('原来如此','原来是这样，谢谢','明白了')):add('ordinary_chat_skip',[rec('fact',f'用户历史事实{i}')],q,[],['fact'],abstain=False)
    assert len(cases)==39 and {c['group'] for c in cases}==set(GROUPS)
    return cases
