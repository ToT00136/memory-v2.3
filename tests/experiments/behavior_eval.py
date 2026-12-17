"""Synthetic ability-specific retrieval report; NOT a LongMemEval accuracy run.

Oracle-normalized ingestion and optional injected fake answers are labelled.
No production conversation export, paid model or external judge is used.
"""
import json
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from memory_sdk import MemoryClient
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication

ROOT=Path(__file__).resolve().parents[2]
SCENARIOS=[
    ('extract-fact','information-extraction',[('a','合成用户的交通偏好是火车')],'交通偏好',{0}),
    ('two-sessions','multi-session',[('a','合成行程先去巴黎'),('a','合成行程再去柏林')],'合成行程',{0,1}),
    ('earlier-event','temporal-reasoning',[('a','合成拜访：2026年一月去巴黎'),('a','合成拜访：2026年三月去柏林')],'哪次合成拜访更早',{0}),
    ('latest-fact','knowledge-update',[('a','合成住址原来在巴黎'),('a','合成住址现在在柏林')],'合成住址',{1}),
    ('unknown','abstention',[('a','合成爱好是陶艺')],'我的护照何时到期',set()),
    ('no-history','unnecessary-injection',[('a','合成项目采用 SQLite')],'你好，谢谢',set()),
    ('same-name','same-name-isolation',[('a','合成王明喜欢游泳'),('b','合成王明喜欢绘画')],'合成王明',{0}),
    ('implicit-chat','implicit-continuation',[('a','合成项目采用 SQLite')],'那就接着聊吧',set()),
]


def run(answer_provider=None, *, backend='lexical'):
    results=[]
    scratch=ROOT/'runtime/test-data';scratch.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='behavior-eval-',dir=scratch) as directory:
        scopes=[{'tenantId':'synthetic','workspaceId':'behavior','namespace':row[0]} for row in SCENARIOS]
        config=RegisteredConfiguration({'memory':{'embedding':{'backend':backend},
            **{feature:{'enabled':False} for feature in ('gestalt','inertia','reflection')}},
            'scopes':[{'scope':scope} for scope in scopes],
            'credentials':[{'principalId':'synthetic','token':'synthetic-behavior-token','grants':[
                {'scope':scope,'subjectIds':['a','b'],'perspectives':['self','third-person'],'sourceRole':'user',
                 'capabilities':['memory:read','memory:write']} for scope in scopes]}]})
        app=MemoryApplication(directory,configuration=config,resource_dir=ROOT)
        def transport(method,url,headers,body):
            parsed=urlsplit(url);out=[]
            app.v2_service().handle(method,parsed.path+('?' + parsed.query if parsed.query else ''),headers,body,
                                    lambda status,value:out.extend((status,value)))
            return tuple(out)
        client=MemoryClient('http://synthetic.invalid',lambda:'synthetic-behavior-token',transport=transport)
        try:
            for scope,(case,category,facts,query,gold) in zip(scopes,SCENARIOS):
                ids=[];generation=0
                for index,(subject,text) in enumerate(facts):
                    ref={'subjectId':subject,'sourceId':f'session-{index}'}
                    item={'subjectId':subject,'kind':'fact','content':text,'sourceRefs':[ref]}
                    if category=='knowledge-update' and index:
                        item['supersedes']=ids[0]
                    saved=client.remember({'scope':scope,'perspective':'third-person','expectedGeneration':generation,
                        'idempotencyKey':str(index),'items':[item],'sourceRecords':[{
                            **ref,'kind':'synthetic-session','content':text,'observedAt':f'2026-0{index+1}-01T00:00:00Z'}]})
                    ids.append(saved['data']['memoryIds'][0]);generation=saved['memoryGeneration']
                response=client.recall({'scope':scope,'subjectIds':['a'],'perspectives':['self','third-person'],'query':query,'limit':8})
                items=response['data']['items'];returned={r['memoryId'] for r in items};expected={ids[i] for i in gold}
                row={'id':case,'category':category,'retrieval':{'returned':sorted(returned),'expected':sorted(expected),
                    'exactSet':returned==expected,'goldCovered':expected<=returned,'truncated':response['data']['truncated']},
                    'unnecessaryInjection':category in ('unnecessary-injection','implicit-continuation') and bool(items),
                    'identityLeak':any(r['subjectId']!='a' for r in items),
                    'answer':{'status':'not_run'},'naturalness':{'status':'not_measured'}}
                row['retrieval']['backend']=response['data']['retrieval']
                if answer_provider is not None:
                    text=answer_provider(query,items)
                    # Deliberately narrow literal grounding check, not a semantic answer judge.
                    grounded=text=='UNKNOWN' if not items else text in {r['content'] for r in items}
                    row['answer']={'status':'fake_provider','text':text,'literalGrounded':grounded,
                                   'quality':'not_measured'}
                results.append(row)
        finally:app.close()
    return {'syntheticOnly':True,'isLongMemEvalResult':False,'configuration':{'retrievalRequested':backend,'features':'disabled to isolate retrieval'},
            'extraction':{'status':'not_measured','ingestion':'oracle-normalized'},
            'cases':results,'hardFailures':{'sameNameIdentityLeaks':sum(r['identityLeak'] for r in results),
                'unnecessaryHistoryInjections':sum(r['unnecessaryInjection'] for r in results),
                'fakeAnswerUngrounded':sum(r['answer'].get('literalGrounded') is False for r in results) if answer_provider is not None else None},
            'hardCaseDenominators':{'sameName':sum(r['category']=='same-name-isolation' for r in results),
                                    'noHistoryOrContextlessContinuation':sum(r['category'] in ('unnecessary-injection','implicit-continuation') for r in results)},
            'naturalContinuationQuality':{'status':'not_measured','requires':'real answerer and per-case human/validated judging'},
            'releaseClaim':'engineering checks only; no aggregate memory-quality accuracy'}


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend',choices=['auto','lexical'],default='auto')
    args=parser.parse_args()
    report=run(backend=args.backend);file=ROOT/'runtime/test-data/behavior-eval.json'
    temp=file.with_suffix('.tmp');temp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');temp.replace(file)
    print(json.dumps({'hardFailures':report['hardFailures'],
        'retrievalByCase':{r['id']:{'goldCovered':r['retrieval']['goldCovered'],'exactSet':r['retrieval']['exactSet']} for r in report['cases']},
        'extraction':report['extraction'],'naturalness':report['naturalContinuationQuality'],'releaseClaim':report['releaseClaim']},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
