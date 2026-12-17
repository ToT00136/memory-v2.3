"""One-process, real MemoryService handler fixture; newline JSON over stdio."""
from __future__ import annotations
import json,sys,tempfile,types,uuid,time,copy
from itertools import count
from pathlib import Path
import re
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from services.MemoryService import MemoryApplication,Handler
ACCOUNT='a'*64;OTHER='b'*64;P='c'*64;Q='d'*64
CHATS=('wechat:private:99123401','wechat:private:99123402','wechat:group:99123403')
UUID_NAMESPACE=uuid.UUID('d0d4a3fb-e391-48dd-b692-a8b8fd50d00a')
def deterministic_uuid_patch(seed):
 sequence=count()
 return patch('core.memory.MemoryStore.uuid.uuid4',side_effect=lambda:uuid.uuid5(UUID_NAMESPACE,seed+':'+str(next(sequence))))
class LocalHandler(Handler):
 def body(self):return self.fixture_request
 def send_json(self,status,data):self.fixture_response={'status':status,'body':data}
def main():
 parent=ROOT/'runtime'/'test-data';parent.mkdir(parents=True,exist_ok=True)
 with tempfile.TemporaryDirectory(dir=parent,prefix='working-memory-replay-') as tmp:
  root=Path(tmp);(root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
  cfg=json.loads((ROOT/'platform/config/wechatagent.example.json').read_text(encoding='utf-8-sig'))
  m=cfg['memory'];m.update(enabled=True,embedding={'backend':'lexical','modelDir':'','vendorDir':''},reranker={'enabled':False},organization={'enabled':False},journal={'enabled':False},retrieval={**m.get('retrieval',{}),'enabled':True,'contextLimit':5,'candidateLimit':12})
  cfg['wechat']['whitelist']={'private':[99123401,99123402],'groups':[99123403]}
  (root/'config/wechatagent.json').write_text(json.dumps(cfg),encoding='utf-8');(root/'state/weflow/active-account.json').write_text(json.dumps({'id':ACCOUNT}),encoding='utf-8')
  app=MemoryApplication(root);calls=[];fixed_now_ms=None
  def apply_fixed_now():
   if fixed_now_ms is not None and app.store is not None:app.store.now=lambda:fixed_now_ms
  original_refresh=app._refresh_store
  def refresh_store():original_refresh();apply_fixed_now()
  app._refresh_store=refresh_store
  print(json.dumps({'ready':True,'root':str(root),'account':ACCOUNT,'members':[P,Q],'chats':CHATS},separators=(',',':')),flush=True)
  try:
   for line in sys.stdin:
    try:
     cmd=json.loads(line);op=cmd.get('op')
     if op=='stop':print(json.dumps({'stopped':True}),flush=True);break
     if op=='configure_association':
      enabled=cmd.get('enabled')
      if type(enabled) is not bool:raise ValueError('configure_association requires boolean enabled')
      cfg=json.loads(app.config_file.read_text(encoding='utf-8-sig'));mem=cfg.setdefault('memory',{})
      mem['wormhole']={'enabled':enabled,'limit':2}
      if 'fixedNowMs' in cmd:
       value=cmd['fixedNowMs']
       if value is not None and (type(value) is not int or value<=0):raise ValueError('fixedNowMs must be a positive integer or null')
       fixed_now_ms=value
      app.config_file.write_text(json.dumps(cfg,ensure_ascii=False),encoding='utf-8')
      app.policy(ACCOUNT,CHATS[0]);app._refresh_store()
      print(json.dumps({'ok':True,'enabled':enabled,'limit':2,'fixedNowMs':fixed_now_ms},separators=(',',':')),flush=True);continue
     if op=='scope_state':
      account=cmd.get('account',ACCOUNT);chat=cmd.get('chat',CHATS[0]);app.policy(account,chat)
      result=app.store.context_state({'accountScope':account,'chatKey':chat})
      print(json.dumps({'ok':True,'result':result},ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op=='scope_snapshot':
      account=cmd.get('account',ACCOUNT);chat=cmd.get('chat',CHATS[0]);subjects=cmd.get('subjectIds',[P])
      if not isinstance(account,str) or not re.fullmatch(r'[a-f0-9]{64}',account,re.I):raise ValueError('scope_snapshot requires 64-hex account')
      if not isinstance(chat,str) or not re.fullmatch(r'wechat:(?:private|group):[0-9]+',chat):raise ValueError('scope_snapshot requires chatKey')
      if not isinstance(subjects,list) or not subjects or any(not isinstance(x,str) or not re.fullmatch(r'[a-f0-9]{64}',x,re.I) for x in subjects):raise ValueError('scope_snapshot requires subjectIds')
      app._refresh_store();store=app.store;subject_ids=[x.lower() for x in dict.fromkeys(subjects)];marks=','.join('?' for _ in subject_ids)
      with store._lock:
       generation_row=store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
       memory_rows=store._db.execute('SELECT * FROM memories WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY subject_id,created_at,id',(account,chat,*subject_ids)).fetchall()
       memories=[]
       for row in memory_rows:
        meta=store._memory_metadata(row,account,chat)
        memories.append({**meta,'active':bool(row['active']),'importance':row['importance'],'confidence':row['confidence']})
       source_rows=store._db.execute('SELECT sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start,GROUP_CONCAT(DISTINCT s.memory_id) AS memory_ids FROM source_records sr JOIN sources s ON s.account=sr.account AND s.chat=sr.chat AND s.subject_id=sr.subject_id AND s.source_id=sr.source_id WHERE sr.account=? AND sr.chat=? AND sr.subject_id IN ('+marks+') GROUP BY sr.account,sr.chat,sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start ORDER BY sr.subject_id,sr.source_id',(account,chat,*subject_ids)).fetchall()
       sources=[{'subjectId':x['subject_id'],'sourceId':x['source_id'],'text':x['text'],'observedAt':x['observed_at'],'truncated':bool(x['truncated']),'sourceLength':x['source_length'],'sourceStart':x['source_start'],'memoryIds':sorted(set((x['memory_ids'] or '').split(',')))} for x in source_rows]
       episode_rows=store._db.execute('SELECT e.id,e.subject_id,e.topic_key,e.created_at,e.updated_at,e.generation,GROUP_CONCAT(DISTINCT ef.memory_id) AS memory_ids FROM episodes e LEFT JOIN episode_facts ef ON ef.episode_id=e.id WHERE e.account=? AND e.chat=? AND e.subject_id IN ('+marks+') GROUP BY e.id,e.subject_id,e.topic_key,e.created_at,e.updated_at,e.generation ORDER BY e.subject_id,e.topic_key,e.id',(account,chat,*subject_ids)).fetchall()
       episodes=[{'id':x['id'],'subjectId':x['subject_id'],'topicKey':x['topic_key'],'createdAt':x['created_at'],'updatedAt':x['updated_at'],'generation':x['generation'],'memoryIds':sorted(set((x['memory_ids'] or '').split(','))-{''})} for x in episode_rows]
       tombstones=[dict(x) for x in store._db.execute('SELECT subject_id,memory_id,forgotten_at,generation FROM tombstones WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY forgotten_at,memory_id',(account,chat,*subject_ids)).fetchall()]
       source_tombstones=[dict(x) for x in store._db.execute('SELECT subject_id,source_id,revoked_at,generation FROM source_record_tombstones WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY revoked_at,source_id',(account,chat,*subject_ids)).fetchall()]
      result={'account':account,'chatKey':chat,'subjectIds':subject_ids,'generation':int(generation_row[0]) if generation_row else 0,'memories':memories,'sources':sources,'episodes':episodes,'tombstones':tombstones,'sourceRecordTombstones':source_tombstones}
      print(json.dumps({'ok':True,'simulated':True,'result':result},ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op=='scope_snapshot':
      account=cmd.get('account',ACCOUNT);chat=cmd.get('chat',CHATS[0]);subjects=cmd.get('subjectIds',[P])
      if not isinstance(account,str) or not re.fullmatch(r'[a-f0-9]{64}',account,re.I):raise ValueError('scope_snapshot requires 64-hex account')
      if not isinstance(chat,str) or not re.fullmatch(r'wechat:(?:private|group):[0-9]+',chat):raise ValueError('scope_snapshot requires chatKey')
      if not isinstance(subjects,list) or not subjects or any(not isinstance(x,str) or not re.fullmatch(r'[a-f0-9]{64}',x,re.I) for x in subjects):raise ValueError('scope_snapshot requires subjectIds')
      app._refresh_store();store=app.store;subject_ids=[x.lower() for x in dict.fromkeys(subjects)];marks=','.join('?' for _ in subject_ids)
      with store._lock:
       generation_row=store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
       memory_rows=store._db.execute('SELECT * FROM memories WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY subject_id,created_at,id',(account,chat,*subject_ids)).fetchall()
       memories=[]
       for row in memory_rows:
        meta=store._memory_metadata(row,account,chat)
        memories.append({**meta,'active':bool(row['active']),'importance':row['importance'],'confidence':row['confidence']})
       source_rows=store._db.execute('SELECT sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start,GROUP_CONCAT(DISTINCT s.memory_id) AS memory_ids FROM source_records sr JOIN sources s ON s.account=sr.account AND s.chat=sr.chat AND s.subject_id=sr.subject_id AND s.source_id=sr.source_id WHERE sr.account=? AND sr.chat=? AND sr.subject_id IN ('+marks+') GROUP BY sr.account,sr.chat,sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start ORDER BY sr.subject_id,sr.source_id',(account,chat,*subject_ids)).fetchall()
       sources=[{'subjectId':x['subject_id'],'sourceId':x['source_id'],'text':x['text'],'observedAt':x['observed_at'],'truncated':bool(x['truncated']),'sourceLength':x['source_length'],'sourceStart':x['source_start'],'memoryIds':sorted(set((x['memory_ids'] or '').split(',')))} for x in source_rows]
       episode_rows=store._db.execute('SELECT e.id,e.subject_id,e.topic_key,e.created_at,e.updated_at,e.generation,GROUP_CONCAT(DISTINCT ef.memory_id) AS memory_ids FROM episodes e LEFT JOIN episode_facts ef ON ef.episode_id=e.id WHERE e.account=? AND e.chat=? AND e.subject_id IN ('+marks+') GROUP BY e.id,e.subject_id,e.topic_key,e.created_at,e.updated_at,e.generation ORDER BY e.subject_id,e.topic_key,e.id',(account,chat,*subject_ids)).fetchall()
       episodes=[{'id':x['id'],'subjectId':x['subject_id'],'topicKey':x['topic_key'],'createdAt':x['created_at'],'updatedAt':x['updated_at'],'generation':x['generation'],'memoryIds':sorted(set((x['memory_ids'] or '').split(','))-{''})} for x in episode_rows]
       tombstones=[dict(x) for x in store._db.execute('SELECT subject_id,memory_id,forgotten_at,generation FROM tombstones WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY forgotten_at,memory_id',(account,chat,*subject_ids)).fetchall()]
       source_tombstones=[dict(x) for x in store._db.execute('SELECT subject_id,source_id,revoked_at,generation FROM source_record_tombstones WHERE account=? AND chat=? AND subject_id IN ('+marks+') ORDER BY revoked_at,source_id',(account,chat,*subject_ids)).fetchall()]
      result={'account':account,'chatKey':chat,'subjectIds':subject_ids,'generation':int(generation_row[0]) if generation_row else 0,'memories':memories,'sources':sources,'episodes':episodes,'tombstones':tombstones,'sourceRecordTombstones':source_tombstones}
      print(json.dumps({'ok':True,'simulated':True,'result':result},ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op=='association':
      from core.memory.AssociationRecall import expand_associations,adopt_associations
      body=cmd.get('body')
      if not isinstance(body,dict):raise ValueError('association requires body object')
      account=body.get('accountScope',ACCOUNT);chat=body.get('chatKey',CHATS[0]);app.policy(account,chat)
      fault=cmd.get('faultRevalidation')
      if fault not in (None,'stale','throw','revoke_candidate_source','revoke_candidate_excerpt'):raise ValueError('faultRevalidation must be stale, throw, revoke_candidate_source, or revoke_candidate_excerpt')
      selects=[];validation_calls=[];native_validation_count=0;revoked_memory_ids=[];revoked_excerpt_memory_ids=[];association_fault_active=True;store=app.store;db=store._db;before_revalidate=store.revalidate
      seed_ids=set(body.get('memoryIds',[]))
      def instrumented_revalidate(request):
       nonlocal native_validation_count
       validation_calls.append({'memoryIds':request.get('memoryIds',[]),'expectedGeneration':request.get('expectedGeneration')})
       if association_fault_active and fault=='throw':raise RuntimeError('simulated_revalidation_failure')
       if association_fault_active and fault=='revoke_candidate_source' and not revoked_memory_ids:
        candidates=[mid for mid in request.get('memoryIds',[]) if mid not in seed_ids]
        subject_ids=body.get('subjectIds',[])
        for mid in candidates:
         marks=','.join('?' for _ in subject_ids)
         if not marks:break
         try:
          cursor=db.execute('DELETE FROM sources WHERE account=? AND chat=? AND memory_id=? AND subject_id IN ('+marks+')',(account,chat,mid,*subject_ids))
          if cursor.rowcount:revoked_memory_ids.append(mid)
          db.commit()
         except Exception:db.rollback();raise
         if revoked_memory_ids:break
       if association_fault_active and fault=='revoke_candidate_excerpt' and not revoked_excerpt_memory_ids:
        candidates=[mid for mid in request.get('memoryIds',[]) if mid not in seed_ids]
        subject_ids=body.get('subjectIds',[])
        for mid in candidates:
         marks=','.join('?' for _ in subject_ids)
         if not marks:break
         try:
          cursor=db.execute('DELETE FROM source_records WHERE account=? AND chat=? AND subject_id IN ('+marks+') AND source_id IN (SELECT s.source_id FROM sources s WHERE s.account=? AND s.chat=? AND s.subject_id=source_records.subject_id AND s.memory_id=?)',(account,chat,*subject_ids,account,chat,mid))
          if cursor.rowcount:revoked_excerpt_memory_ids.append(mid)
          db.commit()
         except Exception:db.rollback();raise
         if revoked_excerpt_memory_ids:break
       result=before_revalidate(request);native_validation_count+=1
       if association_fault_active and fault=='stale':return {**result,'stale':True,'generation':int(result.get('generation',0))+1,'items':[]}
       return result
      store.revalidate=instrumented_revalidate
      db.set_trace_callback(lambda sql:selects.append(sql) if re.match(r'^\s*(?:SELECT|WITH)\b',sql,re.I) else None)
      try:
       raw_started=time.perf_counter()
       try:
        try:result=expand_associations(store,body,limit=2)
        except Exception:
         if fault!='throw':raise
         result={'ok':False,'error':'simulated_revalidation_failure','items':[],'links':[]}
       finally:raw_elapsed_ms=(time.perf_counter()-raw_started)*1000
       association_fault_active=False
       adoption_started=time.perf_counter()
       try:adopted=adopt_associations(store,body,result)
       finally:adoption_elapsed_ms=(time.perf_counter()-adoption_started)*1000
      finally:db.set_trace_callback(None);store.revalidate=before_revalidate
      response={'ok':True,'simulated':fault is not None,'faultRevalidation':fault,'validationCalls':len(validation_calls),'nativeRevalidateCount':native_validation_count,'revokedMemoryIds':revoked_memory_ids,'result':result,'adopted':adopted,'selectCount':len(selects),'rowsRead':result.get('rowsRead',0),'queryCount':result.get('queryCount',0),'rawElapsedMs':raw_elapsed_ms,'adoptionElapsedMs':adoption_elapsed_ms,'nativeElapsedMs':raw_elapsed_ms+adoption_elapsed_ms}
      if fault=='revoke_candidate_excerpt':response['revokedExcerptMemoryIds']=revoked_excerpt_memory_ids
      print(json.dumps(response,ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op=='revoke_source':
      account=cmd.get('account',ACCOUNT);chat=cmd.get('chat',CHATS[0]);subject=cmd.get('subjectId');source=cmd.get('sourceId')
      app.policy(account,chat)
      if not isinstance(subject,str) or not re.fullmatch(r'[a-f0-9]{64}',subject,re.I):raise ValueError('revoke_source requires 64-hex subjectId')
      if not isinstance(source,str) or not re.fullmatch(r'[a-f0-9]{64}',source,re.I):raise ValueError('revoke_source requires 64-hex sourceId')
      db=app.store._db
      scope=(account,chat,subject.lower(),source.lower())
      # Removing one interpretation no longer revokes a shared immutable source.
      # Exercise the explicit raw-message revocation path, including its fence.
      deleted=db.execute('SELECT count(*) FROM sources WHERE account=? AND chat=? AND subject_id=? AND source_id=?',scope).fetchone()[0]
      generation=app.store.stats({'accountScope':account,'chatKey':chat})['generation']
      result=app.store.revoke_source({'accountScope':account,'chatKey':chat,'subjectId':subject,'sourceId':source,'expectedGeneration':generation})
      if result.get('sourceRevoked') is not True:raise RuntimeError('fixture source revocation rejected')
      tombstones=db.execute('SELECT count(*) FROM source_record_tombstones WHERE account=? AND chat=? AND subject_id=? AND source_id=?',scope).fetchone()[0]
      remaining=db.execute('SELECT count(*) FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?',scope).fetchone()[0]
      print(json.dumps({**result,'simulated':True,'mechanism':'synthetic_host_explicit_raw_source_revocation','deletedLinks':deleted,'sourceRecordTombstones':tombstones,'remainingSourceRecords':remaining},separators=(',',':')),flush=True);continue
     if op=='validate':
      body=cmd['request'];account=body.get('accountScope',ACCOUNT);chat=body.get('chatKey',CHATS[0]);subject_ids=body.get('subjectIds',[]);ids=body.get('memoryIds',[]);generation=body.get('expectedGeneration',0)
      app.policy(account,chat)
      result=app.store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':subject_ids,'memoryIds':ids,'expectedGeneration':generation})
      print(json.dumps({'status':200,'body':result},ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op=='remember_native':
      body=cmd.get('request');seed=cmd.get('deterministicSeed')
      if not isinstance(body,dict):raise ValueError('remember_native requires request object')
      if not isinstance(seed,str) or not seed or len(seed)>160:raise ValueError('remember_native requires bounded deterministicSeed')
      app._refresh_store()
      with deterministic_uuid_patch(seed):result=app.store.remember(body)
      print(json.dumps({'ok':True,'result':result,'deterministicSeed':seed},ensure_ascii=False,separators=(',',':')),flush=True);continue
     if op!='http':raise ValueError('unsupported fixture command')
     body=cmd['request'];route=cmd['route'];handler=object.__new__(LocalHandler);handler.fixture_request=body;handler.fixture_response=None
     handler.headers={'Authorization':'Bearer '+app.token,'Content-Type':'application/json'};handler.command='POST';handler.path=route;handler.client_address=('127.0.0.1',0);handler.server=types.SimpleNamespace(app=app)
     app._refresh_store()
     before=app.store.recall;before_revalidate=app.store.revalidate;store_calls=[];revalidate_calls=[];native_revalidate_count=0;simulated_revalidate_count=0;fault=cmd.get('faultRevalidation');association_fault=cmd.get('faultAssociationRevalidation');fail_independent=cmd.get('failIndependentValidation',False);seed=cmd.get('deterministicSeed')
     if fault not in (None,'stale','throw'):raise ValueError('faultRevalidation must be stale or throw')
     if association_fault not in (None,'stale','throw'):raise ValueError('faultAssociationRevalidation must be stale or throw')
     if type(fail_independent) is not bool:raise ValueError('failIndependentValidation must be boolean')
     if fault is not None and association_fault is not None:raise ValueError('faultRevalidation and faultAssociationRevalidation cannot be combined')
     if fail_independent and association_fault is None:raise ValueError('failIndependentValidation requires faultAssociationRevalidation')
     capture_association=cmd.get('captureAssociation',False)
     if type(capture_association) is not bool:raise ValueError('captureAssociation must be boolean')
     if seed is not None and (not isinstance(seed,str) or not seed or len(seed)>160):raise ValueError('deterministicSeed must be bounded non-empty text')
     if seed is not None and route not in ('/remember','/v1/remember'):raise ValueError('deterministicSeed is only supported for /remember')
     association_fault_triggered=False;association_validation_attempts=0;independent_validation_faulted=False;association_in_call=False;revalidate_phase='service'
     def instrumented_revalidate(request):
      nonlocal native_revalidate_count,simulated_revalidate_count
      phase='association' if association_in_call else revalidate_phase
      revalidate_calls.append({'memoryIds':request.get('memoryIds',[]),'expectedGeneration':request.get('expectedGeneration'),'phase':phase})
      if fault=='throw':simulated_revalidate_count+=1;raise RuntimeError('simulated_revalidation_failure')
      result=before_revalidate(request);native_revalidate_count+=1
      if fault=='stale':simulated_revalidate_count+=1;return {**result,'stale':True,'generation':int(result.get('generation',0))+1,'items':[]}
      return result
     app.store.revalidate=instrumented_revalidate
     association_module=None;before_expand=None;observed_association_raw=[]
     if association_fault is not None or capture_association:
      import core.memory.AssociationRecall as association_module
      before_expand=association_module.expand_associations
      def observed_expand(store,association_body,limit=2):
       raw_started=time.perf_counter()
       try:result=before_expand(store,association_body,limit=limit)
       except Exception as exc:
        observed_association_raw.append({'result':{'ok':False,'items':[],'links':[],'error':type(exc).__name__},'rawElapsedMs':(time.perf_counter()-raw_started)*1000,'error':type(exc).__name__})
        raise
       observed_association_raw.append({'result':copy.deepcopy(result),'rawElapsedMs':(time.perf_counter()-raw_started)*1000})
       return result
      association_target=observed_expand if capture_association else before_expand
     if association_fault is not None:
      def wrapped_expand(store,association_body,limit=2):
       nonlocal association_fault_triggered,association_validation_attempts,independent_validation_faulted,association_in_call,simulated_revalidate_count,revalidate_phase
       before_association_revalidate=store.revalidate
       association_in_call=True
       def association_revalidate(request):
        nonlocal association_fault_triggered,association_validation_attempts,simulated_revalidate_count
        association_fault_triggered=True;association_validation_attempts+=1
        if association_fault=='throw':
         simulated_revalidate_count+=1
         revalidate_calls.append({'memoryIds':request.get('memoryIds',[]),'expectedGeneration':request.get('expectedGeneration'),'phase':'association'})
         raise RuntimeError('simulated_association_revalidation_failure')
        result=before_association_revalidate(request)
        if association_fault=='stale':simulated_revalidate_count+=1;return {**result,'stale':True,'generation':int(result.get('generation',0))+1,'items':[]}
        return result
       store.revalidate=association_revalidate
       try:return association_target(store,association_body,limit=limit)
       finally:
        store.revalidate=before_association_revalidate;association_in_call=False
        if fail_independent and association_fault_triggered:
         def independent_revalidate(request):
          nonlocal simulated_revalidate_count,independent_validation_faulted,revalidate_phase
          independent_validation_faulted=True
          if association_fault=='throw':
           simulated_revalidate_count+=1
           revalidate_calls.append({'memoryIds':request.get('memoryIds',[]),'expectedGeneration':request.get('expectedGeneration'),'phase':'independent'})
           raise RuntimeError('simulated_independent_revalidation_failure')
          previous_phase=revalidate_phase;revalidate_phase='independent'
          try:result=before_association_revalidate(request)
          finally:revalidate_phase=previous_phase
          simulated_revalidate_count+=1
          return {**result,'stale':True,'generation':int(result.get('generation',0))+1,'items':[]}
         store.revalidate=independent_revalidate
      association_module.expand_associations=wrapped_expand
     elif capture_association:
      association_module.expand_associations=observed_expand
     def counted(request):
      result=before(request);store_calls.append({'query':request.get('query'),'expectedGeneration':request.get('expectedGeneration'),'returnedIds':[x['id'] for x in result.get('items',[])],'candidateCount':result.get('retrieval',{}).get('diagnostics',{}).get('candidateCount')});return result
     app.store.recall=counted
     handler_started=time.perf_counter()
     try:
      if seed is None:handler.dispatch_request()
      else:
       with deterministic_uuid_patch(seed):handler.dispatch_request()
     finally:
      handler_elapsed_ms=(time.perf_counter()-handler_started)*1000
      app.store.recall=before;app.store.revalidate=before_revalidate
      if association_module is not None:association_module.expand_associations=before_expand
     response=handler.fixture_response or {'status':500,'body':{'ok':False,'error':'no_response'}}
     calls.append({'route':route,'storeRecallCalls':store_calls})
     response['storeRecallCalls']=store_calls
     response['revalidateCalls']=revalidate_calls
     response['nativeRevalidateCount']=native_revalidate_count
     response['simulatedRevalidationCount']=simulated_revalidate_count
     response['handlerElapsedMs']=handler_elapsed_ms
     response['associationFaultTriggered']=association_fault_triggered
     response['associationValidationAttempts']=association_validation_attempts
     response['independentValidationFaulted']=independent_validation_faulted
     if fault:response['faultRevalidation']={'mode':fault,'simulated':True}
     if seed is not None:response['deterministicSeed']=seed
     if capture_association:response['observedAssociationRaw']=observed_association_raw
     print(json.dumps(response,ensure_ascii=False,separators=(',',':')),flush=True)
    except Exception as exc:print(json.dumps({'fixtureError':type(exc).__name__+': '+str(exc)},ensure_ascii=False),flush=True)
  finally:app.close()
if __name__=='__main__':main()
