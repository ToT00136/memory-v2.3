"""Local-only paired BGE ablations. All facts/queries are invented, no API/data imports."""
import json
from pathlib import Path
import statistics

from core.memory.DenseRecall import OnnxEmbedder
from core.memory.StoreFactory import create_embedder, embedding_paths
from tests.experiments.memory_statistics import analyze

ROOT=Path(__file__).resolve().parents[2]
PREFIX='为这个句子生成表示以用于检索相关文章：'
FACTS=['我对花生过敏','我不喜欢冗长的回复','周五前交论文初稿','我住在伦敦',
       '我正在学习 Python 编程','我不喝咖啡','我的生日是五月一日','合成项目使用 SQLite 数据库']
QUERIES=[
 ('坚果类食物我有什么禁忌',0),('我吃花生需要注意什么',0),('我的食物过敏情况',0),
 ('回复长度有什么要求',1),('回答应该简短还是详细',1),('我偏好的答复风格',1),
 ('什么时候交论文',2),('论文初稿截止哪天',2),('本周五之前要完成什么',2),
 ('我的居住城市是哪',3),('我在英国哪里生活',3),('我的住址所在城市',3),
 ('我学的编程语言是什么',4),('我最近在学习哪种代码语言',4),('我的学习计划包含什么语言',4),
 ('我能不能喝咖啡',5),('我平时避免什么饮料',5),('我对咖啡的偏好',5),
 ('我的生日是哪天',6),('五月有什么纪念日',6),('我在几月几号出生',6),
 ('项目采用什么数据库',7),('合成项目的数据存在哪里',7),('项目用的是哪种数据库引擎',7),
 *[(q,None) for q in ['明天会下雨吗','火星到木星多远','如何修理自行车','推荐一首摇滚歌曲',
 '猫为什么会打呼噜','量子纠缠是什么','我的银行卡余额','我有没有买火车票','我的鞋码是多少',
 '谁是合成公司的总经理','我周末预订了哪家酒店','我的护照什么时候过期']]]


def run():
    cls,status=create_embedder(ROOT,{})
    if cls is None: raise RuntimeError('local BGE assets required: '+status['reason'])
    _,model,vendor=embedding_paths(ROOT,{})
    mean=OnnxEmbedder(model,vendor,pooling='mean')
    corpus={'cls':cls.encode(FACTS),'mean':mean.encode(FACTS)}
    queries=[q for q,_ in QUERIES]
    vectors={'raw':cls.encode(queries),'prefix':cls.encode_queries(queries),'mean':mean.encode(queries)}
    arms={}
    for name,method,pool,relative in [('A0','raw','cls',False),('A1-prefix','prefix','cls',False),
                                      ('A2-mean','mean','mean',False),('A3-relative','raw','cls',True)]:
        rows=[]
        for i,((query,expected),qvec) in enumerate(zip(QUERIES,vectors[method])):
            scores=[sum(a*b for a,b in zip(qvec,p)) for p in corpus[pool]]
            best=max(range(len(scores)),key=scores.__getitem__)
            threshold=max(.35,min(.85,statistics.median(scores)+statistics.pstdev(scores))) if relative else .55
            selected=best if scores[best]>=threshold else None
            rows.append({'id':str(i),'query':query,'expected':expected,'selected':selected,'passed':selected==expected,
                         'bestScore':scores[best],'expectedScore':scores[expected] if expected is not None else None,
                         'threshold':threshold})
        arms[name]=rows
    return {'syntheticOnly':True,'cases':len(QUERIES),'facts':len(FACTS),
            'relativeRule':'clip(median(candidate_scores)+population_stddev, .35, .85)',
            'summary':{name:{'passed':sum(r['passed'] for r in rows),
                'positivePassed':sum(r['passed'] for r in rows if r['expected'] is not None),
                'falsePositive':sum(r['selected'] is not None for r in rows if r['expected'] is None),
                'peanutScore':rows[0]['expectedScore']} for name,rows in arms.items()},
            'pairedHolm':analyze(arms,baseline='A0',family_size=3),'arms':arms,
            'limitation':'small hand-authored synthetic set; not a production calibration or general accuracy estimate'}


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    result=run();file=ROOT/'runtime/test-data/semantic-ab.json';file.parent.mkdir(parents=True,exist_ok=True)
    tmp=file.with_suffix('.tmp');tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(file)
    print(json.dumps({k:result[k] for k in ('summary','pairedHolm','limitation')},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
