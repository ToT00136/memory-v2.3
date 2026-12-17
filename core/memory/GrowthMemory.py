"""Versioned, source-dependent understandings. No model calls or copied source text.

These rows are derived indexes, never authority for facts, identity or permissions.
Schema creation is an explicit synthetic-database operation, not a Store startup hook.
"""
from __future__ import annotations
import hashlib
import json
import math
import re
import sqlite3
import time
from core.memory.ToolExecutionEvidence import validate_execution
from core.memory.SourceAssessment import assess_source,style_compatible,has_uncertainty

HEX=re.compile(r'^[a-f0-9]{64}$')
CODE=re.compile(r'^[a-z][a-z0-9_.:-]{0,79}$')
STYLE={'reply_style','reply-style','communication_style','communication-style'}
RESERVED={'owner','permissions','permission','acl','credential','system_identity','core_identity','system_prompt','role_card'}
CAPABILITIES={'web_page_text','file_receive'}
STATES={'hypothesis','context_supported','adopted','disputed','withdrawn'}
TABLES=('growth_edges','growth_refs','growth_versions','growth_events','growth_counters','growth_schema')
J=lambda x:json.dumps(x,ensure_ascii=False,separators=(',',':'),sort_keys=True)
H=lambda x:hashlib.sha256(str(x).encode('utf-8')).hexdigest()

def schema_version_supported(db):
    try:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_schema'").fetchone()) and [r[0] for r in db.execute('SELECT version FROM growth_schema')]==[1]
    except sqlite3.DatabaseError:return False

def has_schema(db):
    if not schema_version_supported(db):return False
    required={'growth_counters':{'account','chat','subject_id','revision'},'growth_events':{'event_id','account','chat','subject_id','family','event_kind','predicate','value_key','context_key','logical_id','model_key','execution_id','independence_key','observed_at','metadata','revoked'},'growth_refs':{'event_id','memory_id','source_id','fingerprint','origin_claim','origin_version'},'growth_versions':{'claim_id','version','account','chat','subject_id','family','predicate','value_key','context_key','logical_id','state','score','evidence_digest','metadata','updated_at'},'growth_edges':{'claim_id','version','event_id','stance'}}
    try:return all(columns.issubset({r[1] for r in db.execute('PRAGMA table_info('+name+')')}) for name,columns in required.items())
    except sqlite3.DatabaseError:return False

def subject_fence(db,a,c,sid):
    # Existing canonical audit table survives missing/rebuilt optional indexes.
    rows=db.execute("SELECT at,details FROM audit_events WHERE account=? AND chat=? AND event='subject_forgotten' AND memory_id IS NULL ORDER BY id DESC",(a,c)).fetchall()
    for row in rows:
        try:
            data=json.loads(row['details'])
            if data.get('perspective','self')=='self' and data.get('subjectId')==sid and type(data.get('generation')) is int:return {'generation':data['generation'],'at':row['at']}
        except (ValueError,TypeError):continue
    return None

def synthetic_target(store,synthetic):
    from pathlib import Path
    if synthetic is True and store.db_path==':memory:' and all(not row[2] for row in store._db.execute('PRAGMA database_list')):return
    root=Path(__file__).resolve().parents[2];target=Path(store.db_path).resolve()
    if synthetic is not True or not any(target.is_relative_to(root/'runtime'/folder) for folder in ['test-data','test-temp']):raise ValueError('explicit synthetic development database required')

def migrate(store, *, synthetic=False):
    synthetic_target(store,synthetic)
    with store._lock:
        if store._db.in_transaction:raise ValueError('migration requires an idle synthetic connection')
        if store._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_schema'").fetchone() and not schema_version_supported(store._db):raise ValueError('unsupported growth schema')
        store._db.executescript("""
        CREATE TABLE IF NOT EXISTS growth_schema(version INTEGER PRIMARY KEY CHECK(version=1));
        INSERT OR IGNORE INTO growth_schema VALUES(1);
        CREATE TABLE IF NOT EXISTS growth_counters(account TEXT,chat TEXT,subject_id TEXT,revision INTEGER NOT NULL,
          PRIMARY KEY(account,chat,subject_id));
        CREATE TABLE IF NOT EXISTS growth_events(event_id TEXT PRIMARY KEY,account TEXT NOT NULL,chat TEXT NOT NULL,
          subject_id TEXT NOT NULL,family TEXT NOT NULL,event_kind TEXT NOT NULL,predicate TEXT NOT NULL,value_key TEXT NOT NULL,
          context_key TEXT NOT NULL,logical_id TEXT NOT NULL,model_key TEXT NOT NULL,execution_id TEXT NOT NULL,
          independence_key TEXT NOT NULL,observed_at INTEGER NOT NULL,metadata TEXT NOT NULL,revoked INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS growth_events_scope ON growth_events(account,chat,subject_id,event_kind);
        CREATE TABLE IF NOT EXISTS growth_refs(event_id TEXT NOT NULL REFERENCES growth_events(event_id) ON DELETE CASCADE,
          memory_id TEXT NOT NULL DEFAULT '',source_id TEXT NOT NULL DEFAULT '',fingerprint TEXT NOT NULL DEFAULT '',
          origin_claim TEXT NOT NULL DEFAULT '',origin_version INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(event_id,memory_id,source_id,origin_claim));
        CREATE TABLE IF NOT EXISTS growth_versions(claim_id TEXT NOT NULL,version INTEGER NOT NULL,account TEXT NOT NULL,
          chat TEXT NOT NULL,subject_id TEXT NOT NULL,family TEXT NOT NULL,predicate TEXT NOT NULL,value_key TEXT NOT NULL,
          context_key TEXT NOT NULL,logical_id TEXT NOT NULL,state TEXT NOT NULL,score REAL NOT NULL,
          evidence_digest TEXT NOT NULL,metadata TEXT NOT NULL,updated_at INTEGER NOT NULL,PRIMARY KEY(claim_id,version));
        CREATE INDEX IF NOT EXISTS growth_versions_scope ON growth_versions(account,chat,subject_id,logical_id);
        CREATE TABLE IF NOT EXISTS growth_edges(claim_id TEXT NOT NULL,version INTEGER NOT NULL,event_id TEXT NOT NULL,
          stance TEXT NOT NULL,PRIMARY KEY(claim_id,version,event_id),
          FOREIGN KEY(claim_id,version) REFERENCES growth_versions(claim_id,version) ON DELETE CASCADE,
          FOREIGN KEY(event_id) REFERENCES growth_events(event_id) ON DELETE CASCADE);
        """)
        if not has_schema(store._db):raise ValueError('incompatible partial growth schema')
        store._db.commit()
    return {'ok':True,'schemaVersion':1,'synthetic':True}

def rollback(store, *, synthetic=False):
    synthetic_target(store,synthetic)
    with store._lock:
        if store._db.in_transaction:raise ValueError('rollback requires an idle synthetic connection')
        for name in TABLES:store._db.execute('DROP TABLE IF EXISTS '+name)
        store._db.commit()
    return {'ok':True,'synthetic':True,'derivedTablesRemoved':True}

def fingerprint(row):
    return H(J([row['id'],row['kind'],row['slot'],row['norm_content'],row['value_norm']]))

def sync_in_transaction(store,account,chat,subjects=None,forget_subjects=None):
    db=store._db
    db.execute('SAVEPOINT growth_reconcile')
    try:
        if not has_schema(db):
            db.execute('RELEASE growth_reconcile');store.growth_last_error='growth_schema_unavailable';return {'supported':False,'degraded':True}

        # Explicit subject forgetting also fences typed source IDs that never needed
        # a copied excerpt. These are IDs only and use the existing deletion fence.
        for sid in forget_subjects or []:
            refs=db.execute('SELECT DISTINCT r.source_id FROM growth_refs r JOIN growth_events e ON e.event_id=r.event_id WHERE e.account=? AND e.chat=? AND e.subject_id=? AND r.source_id!=?',(account,chat,sid,'')).fetchall()
            generation=(db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone() or [0])[0]
            for ref in refs:
                if HEX.fullmatch(ref[0]):db.execute('INSERT OR IGNORE INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(account,chat,sid,ref[0],store.now(),generation))
            db.execute('UPDATE growth_events SET revoked=1 WHERE account=? AND chat=? AND subject_id=?',(account,chat,sid))
        file=__import__('pathlib').Path(store.db_path).resolve() if store.db_path!=':memory:' else None;learn=True
        if file is not None and file.parent.name=='memory' and file.parent.parent.name=='state':
            try:
                cfg=json.loads((file.parents[2]/'config/wechatagent.json').read_text(encoding='utf-8-sig'));learn=cfg.get('memory',{}).get('growth',{}).get('enabled') is True
            except (OSError,ValueError,TypeError):learn=False
        result=GrowthMemory(store).refresh(account,chat,subjects,learn=learn)
        db.execute('RELEASE growth_reconcile');store.growth_last_error=None;return result
    except (ValueError,KeyError,TypeError,sqlite3.DatabaseError):
        db.execute('ROLLBACK TO growth_reconcile');db.execute('RELEASE growth_reconcile');store.growth_last_error='derived_reconcile_failed'
        return {'supported':True,'degraded':True}

class GrowthMemory:
    def __init__(self,store):
        self.store,self.db=store,store._db
        if not has_schema(self.db):raise ValueError('growth_schema_missing')
    def scope(self,body):
        if self.store._perspective(body) != "self":raise ValueError("growth supports only self perspective")
        a,c=self.store._scope(body);ss=body.get('subjectIds')
        if not isinstance(ss,list) or not 1<=len(ss)<=32 or any(not isinstance(s,str) or not HEX.fullmatch(s.lower()) for s in ss):raise ValueError('subjectIds required')
        return a,c,list(dict.fromkeys(s.lower() for s in ss))
    def _self_clause(self, alias):
        return alias+".perspective='self' AND " if 'perspective' in {r[1] for r in self.db.execute('PRAGMA table_info(memories)')} else ''
    def generation(self,a,c):
        row=self.db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(a,c)).fetchone()
        return row[0] if row else 0
    def revision(self,a,c,subjects):
        from core.memory.IdentityConstitution import dependency_revision
        return H(J([dependency_revision(self.store,a,c),[[s,(self.db.execute('SELECT revision FROM growth_counters WHERE account=? AND chat=? AND subject_id=?',(a,c,s)).fetchone() or [0])[0]] for s in sorted(subjects)]]))
    def event(self,*,a,c,s,family,kind,predicate,value,context,logical='',model='',execution='',independence,at,meta,refs=(),key=None):
        eid=key or H(J([a,c,s,family,kind,predicate,value,context,logical,independence]))
        existing=self.db.execute('SELECT * FROM growth_events WHERE event_id=?',(eid,)).fetchone()
        values=(eid,a,c,s,family,kind,predicate,value,context,logical,model,execution,independence,at,J(meta),0)
        if existing:
            if kind in {'user_fact','style_reference'}:
                prior=json.loads(existing['metadata']);updated={**prior,**meta}
                if updated!=prior:self.db.execute('UPDATE growth_events SET metadata=? WHERE event_id=?',(J(updated),eid))
                # Scores and claim fingerprints are source-dependent too. A
                # survivor must not retain confidence supplied by a revoked peer.
                self.db.execute('DELETE FROM growth_refs WHERE event_id=?',(eid,))
                for mid,source,fp,origin,version in refs:self.db.execute('INSERT INTO growth_refs VALUES(?,?,?,?,?,?)',(eid,mid,source,fp,origin,version))
                return eid
            if tuple(existing)[1:13]!=values[1:13] or existing['metadata']!=values[14]:raise ValueError('event identity conflict')
            return eid
        self.db.execute('INSERT INTO growth_events VALUES('+','.join('?' for _ in values)+')',values)
        for mid,source,fp,origin,version in refs:self.db.execute('INSERT INTO growth_refs VALUES(?,?,?,?,?,?)',(eid,mid,source,fp,origin,version))
        return eid
    def _fact_events(self,a,c,subjects):
        marks=','.join('?' for _ in subjects)
        rows=self.db.execute("SELECT m.*,s.source_id,sr.role AS source_role,sr.text AS source_text,sr.observed_at AS source_at,COALESCE(mc.claim_state,'current') AS claim_state,mc.claim_text AS source_claim,(SELECT e.topic_key FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id WHERE ef.memory_id=m.id LIMIT 1) AS topic FROM memories m JOIN sources s ON s.memory_id=m.id AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id LEFT JOIN memory_claims mc ON mc.memory_id=m.id WHERE m.account=? AND m.chat=? AND "+self._self_clause("m")+"m.subject_id IN ("+marks+") ORDER BY m.id,s.source_id LIMIT 513",(a,c,*subjects)).fetchall()
        if len(rows)>512:return True
        for r in rows:
            # Mixed provenance stays canonical; only explicit user sources can
            # become independent support for user facts or style adaptation.
            if r['source_role']!='user':continue
            slot=(r['slot'] or r['kind']).lower()
            if not CODE.fullmatch(slot) or slot in RESERVED or r['kind']=='relation':continue
            assessment=assess_source(r['content'],r['source_text'],r['source_claim'])
            if not assessment['eligible']:continue
            transient=assessment['transient'] or bool(re.search(r'本次|这次|这一轮|这回|今天先|暂时|仅此一次',r['source_text'])) or slot in {'mood','emotion','affect','current_emotion','current_mood'}
            durable=assessment['durable']
            context=('single:'+r['source_id']) if transient else ('profile' if r['kind'] in {'preference','fact'} else 'topic:'+H(r['topic'] or r['slot'] or r['id']))
            meta={'authorRole':r['source_role'],'observer':'canonical-store','truthBasis':'explicit_user_statement','memoryId':r['id'],'sourceAssessment':assessment,'sourceGeneration':r['generation'],'uncertain':assessment['uncertain'] or has_uncertainty(r['content']),'durable':durable,'transient':transient,'kind':r['kind'],'slot':slot,'quality':max(0,min(1,float(r['confidence']))),'topicKey':H(r['topic']) if r['topic'] else '', 'logicalOrigin':__import__('core.memory.IdentityConstitution',fromlist=['logical_for']).logical_for(self.store,a,c)}
            refs=[(r['id'],r['source_id'],fingerprint(r),'',0)]
            self.event(a=a,c=c,s=r['subject_id'],family='user',kind='user_fact',predicate='user.'+slot,value=H(r['value_norm']),context=context,independence=r['source_id'],at=r['source_at'],meta=meta,refs=refs)
            if slot in STYLE and not transient:
                self.event(a=a,c=c,s=r['subject_id'],family='self',kind='style_reference',predicate='style.adaptation',value=H(r['value_norm']),context='user_style',logical=__import__('core.memory.IdentityConstitution',fromlist=['logical_for']).logical_for(self.store,a,c),independence=r['source_id'],at=r['source_at'],meta=meta,refs=refs)
        return False
    def _trusted_source(self,a,c,sid,source):
        from core.memory.SourceRevocation import source_is_revoked
        if source_is_revoked(self.store,a,c,sid,source):return False
        if self.db.execute("SELECT 1 FROM growth_events WHERE account=? AND chat=? AND subject_id=? AND event_kind='user_turn' AND independence_key=? AND revoked=1",(a,c,sid,source)).fetchone():return False
        fence=subject_fence(self.db,a,c,sid)
        links=self.db.execute('SELECT 1 FROM sources WHERE account=? AND chat=? AND subject_id=? AND source_id=?',(a,c,sid,source)).fetchone()
        if links:
            return bool(self.db.execute('SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id JOIN memories m ON m.id=s.memory_id WHERE '+self._self_clause('m')+'s.account=? AND s.chat=? AND s.subject_id=? AND s.source_id=? AND m.active=1 AND m.generation>=? AND NOT EXISTS(SELECT 1 FROM memory_archives ar WHERE ar.memory_id=m.id)',(a,c,sid,source,fence['generation'] if fence else 0)).fetchone())
        if self.store.db_path==':memory:':return False
        file=__import__('pathlib').Path(self.store.db_path).resolve()
        root=file.parents[2] if file.parent.name=='memory' and file.parent.parent.name=='state' else file.parent
        try:
            for folder in [root,root/'state']:
                if folder.is_symlink():return False
            f=root/'state/social-messages.json'
            if f.is_symlink() or f.stat().st_size>16*1024*1024:return False
            data=json.loads(f.read_text(encoding='utf-8-sig'));rows=data.get('chats',{}).get(c,[])
            if data.get('version')!=1 or not isinstance(rows,list) or len(rows)>1000:return False
            group=c.startswith('wechat:group:');cid=c.split(':')[-1]
            for row in rows:
                if not isinstance(row,dict) or row.get('outgoing') is not False or row.get('platform')!='wechat' or row.get('kind')!=('group' if group else 'private') or str(row.get('conversation_id'))!=cid:continue
                if any(row.get(k) for k in ['self','is_self','forwardedRecord','forwarded_record','quoteReply','is_quote','is_reply','quoted','reply_to']) or row.get('interaction') in {'pat','quote','reply'}:continue
                sender=str(row.get('sender_id',''));raw=row.get('text','');at=row.get('timestamp')
                if not sender or sender==str(row.get('self_id','')) or not isinstance(raw,str) or not raw.strip() or type(at) not in {int,float} or not math.isfinite(at) or at<=0 or (at*1000 if at<100000000000 else at)>self.store.now()+60000:continue
                subject=str(row.get('sender_key','')).lower() if group else H('private\0'+c+'\0'+sender)
                if not group and sender!=cid:continue
                mid=str(row.get('message_id',row.get('id','')))
                if re.fullmatch(r'\[?(?:图片|表情|语音|视频|文件|拍一拍|pat|image|audio|video|file)\]?',raw.strip(),re.I):continue
                if fence and (at*1000 if at<100000000000 else at)<=fence['at']:continue
                if subject==sid and mid and H(c+'\0'+subject+'\0'+mid)==source:return True
        except (OSError,ValueError,TypeError):pass
        return False
    def _valid(self,e,seen=None):
        if e['revoked']:return False
        try:metadata=json.loads(e['metadata'])
        except (ValueError,TypeError):return False
        if not isinstance(metadata,dict):return False
        fence=subject_fence(self.db,e['account'],e['chat'],e['subject_id'])
        if fence and (type(metadata.get('sourceGeneration')) is not int or metadata['sourceGeneration']<fence['generation']):return False
        refs=self.db.execute('SELECT * FROM growth_refs WHERE event_id=?',(e['event_id'],)).fetchall()
        if not refs:return False
        if e['event_kind']=='execution':
            from core.memory.ExecutionAuthority import execution_is_live
            if not execution_is_live(self.store,e,metadata,refs):return False
        if e['event_kind'] in {'user_fact','style_reference'} and not any(r['memory_id'] and r['source_id'] and r['fingerprint'] for r in refs):return False
        if e['event_kind']=='user_turn' and (len(refs)!=1 or refs[0]['source_id']!=e['independence_key'] or refs[0]['memory_id']):return False
        if e['event_kind']=='execution' and {r['source_id'] for r in refs}!={x for x in metadata.get('sourceIds',[])}:return False
        if e['event_kind']=='inheritance' and not any(r['origin_claim'] for r in refs):return False
        for ref in refs:
            if ref['source_id'] and __import__('core.memory.SourceRevocation',fromlist=['source_is_revoked']).source_is_revoked(self.store,e['account'],e['chat'],e['subject_id'],ref['source_id']):return False
            if ref['source_id'] and not ref['memory_id'] and e['event_kind']=='user_turn' and json.loads(e['metadata']).get('evidenceClass')!='verified_participation_v1':return False
            if ref['memory_id']:
                r=self.db.execute("SELECT m.*,sr.role AS source_role,sr.text AS source_text,(SELECT claim_text FROM memory_claims WHERE memory_id=m.id) AS source_claim FROM memories m JOIN sources s ON s.memory_id=m.id AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id WHERE "+self._self_clause("m")+"m.id=? AND m.account=? AND m.chat=? AND m.subject_id=? AND s.source_id=? AND m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives ar WHERE ar.memory_id=m.id)",(ref['memory_id'],e['account'],e['chat'],e['subject_id'],ref['source_id'])).fetchone()
                if not r or fingerprint(r)!=ref['fingerprint']:return False
                # Previously derived rows may have mislabeled non-user sources.
                if e['event_kind'] in {'user_fact','style_reference'} and r['source_role']!='user':return False
                if not assess_source(r['content'],r['source_text'],r['source_claim'])['eligible']:return False
            if ref['origin_claim']:
                if ref['origin_claim'] in (seen or set()):return False
                origin=self.db.execute('SELECT * FROM growth_versions WHERE claim_id=? AND account=? AND chat=? AND subject_id=? ORDER BY version DESC LIMIT 1',(ref['origin_claim'],e['account'],e['chat'],e['subject_id'])).fetchone()
                if not origin or origin['version']!=ref['origin_version'] or origin['state'] not in {'context_supported','adopted'}:return False
                origins=self.db.execute('SELECT ge.* FROM growth_edges ed JOIN growth_events ge ON ge.event_id=ed.event_id WHERE ed.claim_id=? AND ed.version=?',(origin['claim_id'],origin['version'])).fetchall()
                if not any(self._valid(x,(seen or set())|{ref['origin_claim']}) for x in origins):return False
        if e['event_kind']=='execution':
            m=json.loads(e['metadata']);sources=m.get('sourceIds',[])
            for source in sources:
                user=self.db.execute("SELECT * FROM growth_events WHERE account=? AND chat=? AND subject_id=? AND event_kind='user_turn' AND independence_key=? AND context_key=? AND revoked=0",(e['account'],e['chat'],e['subject_id'],source,'task:'+m['batchId'])).fetchone()
                if not user or not self._valid(user,seen):return False
        return True
    def _heads(self,a,c,subjects):
        return self.db.execute('SELECT v.* FROM growth_versions v WHERE account=? AND chat=? AND subject_id IN ('+','.join('?' for _ in subjects)+') AND version=(SELECT MAX(n.version) FROM growth_versions n WHERE n.claim_id=v.claim_id)',(a,c,*subjects)).fetchall()
    def refresh(self,a,c,subjects=None,_depth=0,learn=True):
        from core.memory.IdentityConstitution import may_learn
        learn = learn and may_learn(self.store,a,c)
        if subjects is None:
            subjects=[r[0] for r in self.db.execute('SELECT DISTINCT subject_id FROM memories WHERE account=? AND chat=? UNION SELECT DISTINCT subject_id FROM growth_events WHERE account=? AND chat=?',(a,c,a,c))]
        if not subjects:return {'budgetExhausted':False}
        if learn and self._fact_events(a,c,subjects):return {'budgetExhausted':True}
        events=self.db.execute('SELECT * FROM growth_events WHERE account=? AND chat=? AND subject_id IN ('+','.join('?' for _ in subjects)+') ORDER BY event_id LIMIT 1025',(a,c,*subjects)).fetchall()
        if len(events)>1024:return {'budgetExhausted':True}
        valid=[e for e in events if self._valid(e)]
        groups={}
        for e in valid:
            if e['family'] not in {'self','user','shared'} or e['event_kind']=='user_turn':continue
            meta=json.loads(e['metadata'])
            if e['event_kind']=='execution' and (meta.get('outcome') not in {'success','failure'} or (meta.get('influencedBy') or meta.get('independent') is False) and meta.get('outcome')!='failure'):continue
            key=(e['subject_id'],e['family'],e['predicate'],e['value_key'],e['context_key'],e['logical_id'])
            groups.setdefault(key,[]).append(e)
            if e['event_kind']=='execution' and meta.get('outcome') in {'success','failure'}:
                shared=(e['subject_id'],'shared','shared.'+meta['capability'],H(e['independence_key']),'task:'+meta['batchId'],e['logical_id'])
                groups.setdefault(shared,[]).append(e)
        heads={r['claim_id']:r for r in self._heads(a,c,subjects)}
        touched=set()
        for key,support in groups.items():
            sid,family,predicate,value,context,logical=key;uid=H(J([a,c,*key]));touched.add(uid)
            # Source retries, multiple tool calls and multiple facts from one
            # source are one experience. New count alone never establishes truth.
            independent={}
            for e in support:
                # Repeated successes from one task do not add weight; a real
                # counterexample from that task is retained, not arbitrarily lost.
                category='failure' if json.loads(e['metadata']).get('outcome')=='failure' else 'support'
                marker=(e['independence_key'],category)
                if marker not in independent:independent[marker]=e
            support=list(independent.values());counters=[];disputed=False
            if family in {'user','self'} and not predicate.startswith('capability.'):
                counters=[]
                for e in support:
                    mid=json.loads(e['metadata']).get('memoryId')
                    if mid and self.db.execute("SELECT 1 FROM memory_claims WHERE memory_id=? AND claim_state='disputed'",(mid,)).fetchone():disputed=True
            positive=[];negative=[];quality=0
            for e in support:
                meta=json.loads(e['metadata']);failed=meta.get('outcome')=='failure'
                (negative if failed else positive).append(e)
                quality+=0 if failed or meta.get('uncertain') else min(1,meta.get('quality',.7))+(0.45 if meta.get('durable') else 0)+(0.35 if meta.get('capability')=='file_receive' and meta.get('outcome')=='success' else 0)
            certain=[e for e in positive if not json.loads(e['metadata']).get('uncertain')]
            diversity=len({int(e['observed_at'])//86400000 for e in certain})
            quality=min(3,quality)+min(.5,math.log1p(max(0,diversity-1))*.3)-len(negative)*.8-len(counters)*.8
            transient=any(json.loads(e['metadata']).get('transient') for e in support)
            weak=bool(positive) and (max((json.loads(e['metadata']).get('quality',.7) for e in certain),default=0)<.6 or all(json.loads(e['metadata']).get('uncertain') for e in positive))
            state='disputed' if disputed or counters else 'hypothesis' if transient or weak else 'context_supported'
            if not transient and not weak and not disputed and not counters and quality>=1.2 and (family!='self' or predicate=='style.adaptation' or diversity>1 or any(json.loads(e['metadata']).get('capability')=='file_receive' for e in positive)):state='adopted'
            if predicate.startswith('capability.') and negative:state='context_supported'
            meta={'supportCount':len(certain),'uncertainCount':len(positive)-len(certain),'counterCount':len(negative)+len(counters),'independentDays':diversity,'transient':transient,'executorIds':sorted({json.loads(e['metadata']).get('executorId','') for e in support if json.loads(e['metadata']).get('executorId')}),'modelKeys':sorted({e['model_key'] for e in support if e['model_key']}),'originKinds':sorted({e['event_kind'] for e in support})}
            evidence=[(e['event_id'],'counter' if json.loads(e['metadata']).get('outcome')=='failure' else 'support') for e in support]+[(e['event_id'],'counter') for e in counters]
            self._version(uid,key,a,c,state,quality,meta,evidence,heads.get(uid))
        for uid,head in heads.items():
            if uid not in touched and head['state']!='withdrawn':
                key=(head['subject_id'],head['family'],head['predicate'],head['value_key'],head['context_key'],head['logical_id'])
                self._version(uid,key,a,c,'withdrawn',0,{'reason':'no_live_dependency'},[],head)
        if _depth<2 and any(e['event_kind']=='inheritance' for e in events):return self.refresh(a,c,subjects,_depth+1,learn=learn)
        return {'budgetExhausted':False}
    def _version(self,uid,key,a,c,state,score,meta,edges,old):
        digest=H(J([state,meta,sorted(edges)]))
        if old and old['evidence_digest']==digest and old['state']==state and old['metadata']==J(meta) and old['score']==score:return
        sid,family,predicate,value,context,logical=key;version=old['version']+1 if old else 1
        self.db.execute('INSERT INTO growth_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(uid,version,a,c,sid,family,predicate,value,context,logical,state,score,digest,J(meta),self.store.now()))
        for eid,stance in set(edges):self.db.execute('INSERT INTO growth_edges VALUES(?,?,?,?)',(uid,version,eid,stance))
        self.db.execute('INSERT INTO growth_counters VALUES(?,?,?,1) ON CONFLICT(account,chat,subject_id) DO UPDATE SET revision=revision+1',(a,c,sid))
    def ingest(self,body):
        producer_body=body
        from core.memory.IdentityConstitution import bind_body, guard
        body=bind_body(self.store,body)
        a,c,subjects=self.scope(body);kind=body.get('type');expected=body.get('expectedGeneration');logical=body.get('logicalId',__import__('core.memory.IdentityConstitution',fromlist=['logical_for']).logical_for(self.store,a,c))
        if not HEX.fullmatch(logical) or type(expected) is not int:raise ValueError('logicalId and generation required')
        if len(subjects)!=1:raise ValueError('typed events require one attributed subject')
        if kind not in {'user_turn','execution'}:raise ValueError('unsupported event type')
        with self.store._lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                guard(self.store,a,c,'ingest',body)
                if kind=='execution':guard(self.store,a,c,'execution',body)
                gen=self.generation(a,c)
                if expected!=gen:self.db.rollback();return {'ok':True,'stale':True,'generation':gen,'items':[]}
                at=body.get('observedAt');batch=body.get('batchId');sources=body.get('sourceIds')
                if type(at) is not int or at<=0 or at>self.store.now()+60000 or not isinstance(batch,str) or not HEX.fullmatch(batch) or not isinstance(sources,list) or not 1<=len(sources)<=20 or any(not HEX.fullmatch(x) for x in sources):raise ValueError('invalid event envelope')
                for sid in subjects:
                    for source in sources:
                        prior=self.db.execute("SELECT * FROM growth_events WHERE account=? AND chat=? AND subject_id=? AND event_kind='user_turn' AND independence_key=? AND context_key=? AND revoked=0",(a,c,sid,source,'task:'+batch)).fetchone()
                        captured=prior is not None and self._valid(prior)
                        if kind=='execution' and not captured:raise ValueError('execution needs captured user participation')
                        if kind=='user_turn' and not captured and not self._trusted_source(a,c,sid,source):raise ValueError('unverified user source')
                proof=None
                if kind=='execution':
                    from core.memory.ExecutionAuthority import require_execution
                    from core.memory.IdentityConstitution import physical_account
                    proof=require_execution(self.store,producer_body,account=physical_account(self.store,a,c),chat=c,logical=logical,subject=subjects[0])
                eid=None
                for sid in subjects:
                    if kind=='user_turn':
                        for source in sources:eid=self.event(a=a,c=c,s=sid,family='user',kind=kind,predicate='participation',value='',context='task:'+batch,logical=logical,independence=source,at=at,meta={'batchId':batch,'evidenceClass':'verified_participation_v1','sourceGeneration':gen},refs=[('',source,'','',0)])
                    else:
                        data=proof['binding']['execution']
                        for field in ['executorId','executionId','modelKey','toolId']:
                            if not isinstance(data[field],str) or not HEX.fullmatch(data[field]):raise ValueError('invalid execution identity')
                        if any(not HEX.fullmatch(x) for x in data['influencedBy']):raise ValueError('invalid influence ref')
                        meta={**data,'sourceGeneration':gen,'authorRole':'runtime','observerExecutorId':data['executorId'],'truthBasis':'attested_host_execution_v2','executionProof':proof,'batchId':batch,'sourceIds':sources,'quality':1 if data['capability']=='file_receive' else .7}
                        eid=self.event(a=a,c=c,s=sid,family='self',kind='execution',predicate='capability.'+data['capability'],value=H('result_observed'),context='condition:'+data['modelKey']+':'+data['toolId'],logical=logical,model=data['modelKey'],execution=data['executionId'],independence=H(J([sid,sorted(sources)])),at=at,meta=meta,refs=[('',x,'','',0) for x in sources],key=H(J([a,c,sid,data['executionId']])))
                diag=self.refresh(a,c,subjects);self.db.commit();return {'ok':True,'generation':gen,'eventId':eid,'revision':self.revision(a,c,subjects),**diag}
            except Exception:self.db.rollback();raise
    def _view(self,r):
        edges=self.db.execute('SELECT e.* FROM growth_edges g JOIN growth_events e ON e.event_id=g.event_id WHERE g.claim_id=? AND g.version=?',(r['claim_id'],r['version'])).fetchall()
        if not edges or not all(self._valid(e) for e in edges):return None
        meta=json.loads(r['metadata']);refs=[];content='';topic=''
        for e in edges:
            for ref in self.db.execute('SELECT * FROM growth_refs WHERE event_id=?',(e['event_id'],)):
                if ref['memory_id']:
                    fact=self.db.execute('SELECT content,slot FROM memories WHERE id=? AND account=? AND chat=? AND subject_id=?',(ref['memory_id'],r['account'],r['chat'],r['subject_id'])).fetchone()
                    if fact:
                        content=fact['content'];topic=fact['slot'] or ''
                        if json.loads(e['metadata']).get('kind') in {'event','commitment'}:content='当时的事件背景（不代表现在仍然成立）：'+content
                if ref['origin_claim']:
                    origin=self.db.execute('SELECT * FROM growth_versions WHERE claim_id=? AND version=?',(ref['origin_claim'],ref['origin_version'])).fetchone()
                    inherited=self._view(origin) if origin else None
                    if inherited:content=inherited['content'];topic=inherited['topic'];meta['executorIds']=sorted(set(meta.get('executorIds',[])+inherited['executorIds']))
                refs.append({'eventId':e['event_id'],'memoryId':ref['memory_id'] or None,'sourceId':ref['source_id'] or None})
        capability=r['predicate'].split('.')[-1]
        if r['predicate'].startswith('capability.'):
            content=('网页正文读取' if capability=='web_page_text' else '文件接收')+'：'+('这些执行条件下出现过失败，新的任务仍需实际验证。' if meta.get('counterCount') else '在这些执行条件下有过已核验结果；不代表任意新任务都能完成。')
        elif r['family']=='shared':content='这段对话曾共同尝试过'+('网页正文读取' if capability=='web_page_text' else '文件接收')+('；有过未完成的执行，不能当成成功承诺。' if meta.get('counterCount') else '；这是过去已核验的执行经历，不是当前任务已完成。')
        if not content:return None
        if any(e['event_kind']=='inheritance' for e in edges):content='先前执行实例的经验参考，并非本实例亲历：'+content
        return {'id':r['claim_id'],'version':r['version'],'family':r['family'],'subjectId':r['subject_id'],'predicate':r['predicate'],'contextKey':r['context_key'],'logicalId':r['logical_id'],'state':r['state'],'content':content,'topic':topic,'evidence':refs[:12],'executorIds':meta.get('executorIds',[]),'modelKeys':meta.get('modelKeys',[])}
    def select(self,body):
        from core.memory.IdentityConstitution import bind_body, guard
        body=bind_body(self.store,body)
        a,c,subjects=self.scope(body);query=body.get('query','');logical=body.get('logicalId',__import__('core.memory.IdentityConstitution',fromlist=['logical_for']).logical_for(self.store,a,c));model=body.get('modelKey','');limit=body.get('limit',3)
        if not isinstance(query,str) or len(query)>4000 or type(limit) is not int or not 0<=limit<=3 or not HEX.fullmatch(logical):raise ValueError('invalid selection')
        with self.store._lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                guard(self.store,a,c,'read',body)
                gen=self.generation(a,c)
                if body.get('expectedGeneration')!=gen:self.db.rollback();return {'ok':True,'stale':True,'generation':gen,'items':[]}
                diag=self.refresh(a,c,subjects);revision=self.revision(a,c,subjects)
                if body.get('references') is None and body.get('expectedRevision') is not None and body['expectedRevision']!=revision:self.db.commit();return {'ok':True,'stale':True,'generation':gen,'revision':revision,'items':[]}
                if diag['budgetExhausted']:self.db.commit();return {'ok':True,'generation':gen,'revision':revision,'items':[],**diag}
                heads=self._heads(a,c,subjects);views=[]
                requested=body.get('references')
                if requested is not None and (not isinstance(requested,list) or len(requested)>3):raise ValueError('invalid references')
                for r in heads:
                    if r['state'] not in {'context_supported','adopted'} or r['logical_id'] not in {'',logical}:continue
                    if r['predicate'].startswith('capability.') and (r['context_key'].split(':')[1]!=model or r['context_key'].split(':')[2] not in body.get('toolIds',[])):continue
                    if requested is not None and not any(x.get('id')==r['claim_id'] and x.get('version')==r['version'] for x in requested):continue
                    v=self._view(r)
                    if not v:continue
                    text=v['content']+' '+v['predicate']+' '+v['topic']
                    q=set(re.findall(r'[\u3400-\u9fff]{2}|[a-zA-Z_]{2,}',query.lower()));terms=set(re.findall(r'[\u3400-\u9fff]{2}|[a-zA-Z_]{2,}',text.lower()))
                    relevance=len(q&terms)
                    style=r['predicate']=='style.adaptation'
                    if (style or r['predicate'].removeprefix('user.') in STYLE) and not style_compatible(query,v['content']):continue
                    family_ask=(r['family']=='self' and bool(re.search(r'你.{0,5}(?:能|会|能力|经验|局限)|工具',query))) or (r['family']=='user' and bool(re.search(r'我的|了解我|关于我|我喜欢|我的习惯',query))) or (r['family']=='shared' and bool(re.search(r'我们|上次|之前一起|共同',query)))
                    if not(style or relevance or family_ask or requested is not None):continue
                    v['rank']=relevance+(2 if family_ask else 0)+(1 if r['state']=='adopted' else 0);views.append(v)
                from core.memory.IdentityConstitution import inherited_views
                for view in inherited_views(self,a,c,subjects,logical):
                    if view['predicate'].startswith('capability.') and (view['contextKey'].split(':')[1]!=model or view['contextKey'].split(':')[2] not in body.get('toolIds',[])):continue
                    if requested is not None and not any(x.get('id')==view['id'] and x.get('version')==view['version'] for x in requested):continue
                    if not style_compatible(query,view['content']):continue
                    view['rank']=0;views.append(view)
                revision=self.revision(a,c,subjects)
                views.sort(key=lambda x:(-x['rank'],x['id']));self.db.commit()
                if requested is not None and any(not any(v['id']==r.get('id') and v['version']==r.get('version') for v in views) for r in requested):return {'ok':True,'stale':True,'generation':gen,'revision':revision,'items':[]}
                return {'ok':True,'generation':gen,'revision':revision,'items':views[:limit],'budgetExhausted':len(views)>limit}
            except Exception:self.db.rollback();raise
    def revoke(self,body):
        from core.memory.IdentityConstitution import bind_body, guard
        body=bind_body(self.store,body)
        a,c,subjects=self.scope(body);ids=body.get('eventIds');claim_ids=body.get('claimIds',[])
        if ids is None:ids=[]
        if not isinstance(ids,list) or not isinstance(claim_ids,list) or not 1<=len(ids)+len(claim_ids)<=24 or any(not HEX.fullmatch(x) for x in ids+claim_ids):raise ValueError('invalid revocation')
        with self.store._lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                guard(self.store,a,c,'revoke',body)
                for uid in claim_ids:
                    for r in self.db.execute('SELECT ge.event_id FROM growth_edges e JOIN growth_events ge ON ge.event_id=e.event_id WHERE e.claim_id=? AND ge.account=? AND ge.chat=? AND ge.subject_id IN ('+','.join('?' for _ in subjects)+')',(uid,a,c,*subjects)):ids.append(r[0])
                for eid in set(ids):
                    event=self.db.execute('SELECT * FROM growth_events WHERE event_id=? AND account=? AND chat=? AND subject_id IN ('+','.join('?' for _ in subjects)+')',(eid,a,c,*subjects)).fetchone()
                    if event and event['event_kind']=='execution':
                        for ref in self.db.execute('SELECT source_id FROM growth_refs WHERE event_id=? AND source_id!=?',(eid,'')):
                            self.db.execute("UPDATE growth_events SET revoked=1 WHERE account=? AND chat=? AND subject_id=? AND event_kind='user_turn' AND independence_key=?",(a,c,event['subject_id'],ref[0]))
                    self.db.execute('UPDATE growth_events SET revoked=1 WHERE event_id=? AND account=? AND chat=? AND subject_id IN ('+','.join('?' for _ in subjects)+')',(eid,a,c,*subjects))
                self.refresh(a,c,subjects);self.db.commit();return {'ok':True,'revision':self.revision(a,c,subjects)}
            except Exception:self.db.rollback();raise
    def inherit(self,body):
        from core.memory.IdentityConstitution import IdentityDenied
        raise IdentityDenied("host_identity_grant_required")
