"""One-shot local SQLite bridge; never starts a service or auto-migrates a DB."""
from __future__ import annotations
import argparse,json,sqlite3,threading,time,sys,hmac,hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from core.memory.GrowthMemory import GrowthMemory,migrate,rollback,has_schema
from core.memory.SourceAssessment import assess_source,style_compatible,has_uncertainty
from core.memory.MemoryStore import MemoryStore

class ExistingStore(MemoryStore):
    def __init__(self,file):
        self.db_path=str(file);self._lock=threading.RLock();self.now=lambda:int(time.time()*1000)
        # Exact fact validation uses the same metadata reader as MemoryStore.
        # Optional derived backends stay disabled; this reader never migrates.
        self.inertia=None;self.gestalt=None
        self._db=sqlite3.connect(Path(file).resolve().as_uri()+'?mode=rw',uri=True,timeout=2)
        self._db.row_factory=sqlite3.Row;self._db.execute('PRAGMA foreign_keys=ON');self._db.execute('PRAGMA busy_timeout=2000')
    _scope=MemoryStore._scope
    def close(self):self._db.close()

def authenticated_body(file, body):
    # Compatibility CLI only. Filesystem/channel discovery belongs to adapter.
    from adapters.legacy_growth import authenticated_body as authenticate
    return authenticate(file, body)


def assess_facts(store,body):
    a,c=store._scope(body);subjects=body.get('subjectIds');ids=body.get('memoryIds');query=body.get('query','')
    if not isinstance(subjects,list) or not 1<=len(subjects)<=32 or not isinstance(ids,list) or len(ids)>12 or not isinstance(query,str):raise ValueError('invalid assessment scope')
    checked=store.revalidate(body)
    if checked.get('stale'):return {**checked,'allowedMemoryIds':[],'assessments':[]}
    allowed=[];assessments=[]
    for fact in checked['items']:
        rows=store._db.execute('SELECT sr.text,mc.claim_text FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id LEFT JOIN memory_claims mc ON mc.memory_id=s.memory_id WHERE s.memory_id=? AND s.account=? AND s.chat=? AND s.subject_id=?',(fact['id'],a,c,fact['subjectId'])).fetchall()
        results=[assess_source(fact['content'],r['text'],r['claim_text']) for r in rows]
        certain=any(x['eligible'] and not x['uncertain'] for x in results)
        legacy=not rows
        # Preserve an already accepted ordinary event when this bounded user-
        # profile assessor cannot classify it. This is not new source authority.
        unresolved=fact.get('kind')=='fact' and bool(rows) and all(x['classification']=='unresolved' and not has_uncertainty(r['text']) for x,r in zip(results,rows))
        compatible=style_compatible(query,fact['content']) if fact.get('slot') in {'reply_style','reply-style','communication_style','communication-style'} else True
        if compatible and (certain or legacy or unresolved):allowed.append(fact['id'])
        assessments.append({'memoryId':fact['id'],'sourceStatus':'explicit_self' if certain else 'legacy_unverified' if legacy else 'unresolved_existing_fact' if unresolved else 'uncertain_or_not_self','styleCompatible':compatible})
    return {'ok':True,'generation':checked['generation'],'allowedMemoryIds':allowed,'assessments':assessments}

def run(file,action,body):
    if action in {'migrate','rollback'}:
        target=Path(file).resolve();allowed=any(target.is_relative_to(ROOT/'runtime'/folder) for folder in ['test-data','test-temp'])
        if body.get('syntheticDatabase') is not True or not allowed:raise ValueError('synthetic development database required')
    if action not in {'migrate','rollback'}:
        target=Path(file).resolve()
        if not target.is_relative_to(ROOT):raise ValueError('local project database required')
    store=ExistingStore(file)
    try:
        if action in {'migrate','rollback'}:
            return (migrate if action=='migrate' else rollback)(store,synthetic=True)
        if action not in {'facts_validate','facts_assess'} and not has_schema(store._db):return {'ok':False,'supported':False,'error':'growth_schema_missing','items':[]}
        body=authenticated_body(file,body)
        if action=='facts_validate':return store.revalidate(body)
        if action=='facts_assess':return assess_facts(store,body)
        growth=GrowthMemory(store)
        methods={'ingest':growth.ingest,'select':growth.select,'revalidate':growth.select,'revoke':growth.revoke,'inherit':growth.inherit}
        if action not in methods:raise ValueError('unsupported action')
        return methods[action](body)
    finally:store.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--database',required=True);parser.add_argument('--action',required=True);args=parser.parse_args()
    # JSON is a UTF-8 pipe protocol, independent of the Windows console locale.
    sys.stdin.reconfigure(encoding='utf-8')
    try:
        raw=sys.stdin.read(64001)
        if len(raw)>64000:raise ValueError('request too large')
        body=json.loads(raw or '{}')
        if not isinstance(body,dict):raise ValueError('request must be object')
        result=run(args.database,args.action,body)
    except (ValueError,KeyError,TypeError):result={'ok':False,'error':'invalid_growth_request','items':[]}
    except sqlite3.Error:result={'ok':False,'error':'growth_storage_unavailable','items':[]}
    sys.stdout.reconfigure(encoding='utf-8');print(json.dumps(result,ensure_ascii=False,separators=(',',':')))
