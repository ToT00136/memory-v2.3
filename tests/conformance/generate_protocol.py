"""Generate the 30-sequence measurement template; execute no memory system."""
import copy,csv,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
A='a'*64;B='b'*64;P='c'*64;Q='d'*64;CHAT='wechat:private:99123401';NOW=1793188800000
scope={'accountScope':A,'chatKey':CHAT,'subjectIds':[P]}
item={'subjectId':P,'subject':'实验成员','kind':'event','slot':'project_event','content':'星河项目开始准备','topicKey':'星河项目','claimText':'星河项目开始准备','importance':.8,'confidence':.95,'sourceIds':['1'*64]}
source={'subjectId':P,'sourceId':'1'*64,'text':item['content'],'observedAt':NOW}
write={**scope,'requestId':'sequence-request-1','expectedGeneration':0,'items':[item],'sourceRecords':[source]}
def op(name,**body):return {'operation':name,'request':{**scope,**body}}
def put(**overrides):return {'operation':'remember','request':{**copy.deepcopy(write),**overrides}}
def ref(path):return {'resultReference':path}
read=op('recall',query='星河项目',limit=8)
delete=op('forget',memoryId=ref('step1.memoryIds.0'))
sequences=[]
def add(title,steps,observed,source_id):
 sequences.append({'id':f'SD{len(sequences)+1:02d}','title':title,'operations':steps,'reference_observed':observed,'basis':source_id})
add('相同请求重放',[put(),put()],'同一 generation 内返回缓存响应和相同 ID','P0-R01 / I3-T01')
alter=copy.deepcopy(write['items']);alter[0]['content']='星河项目另一段有效内容'
add('同请求号不同有效正文',[put(),put(items=alter)],'仍返回旧缓存响应；正文不是幂等键的一部分','P0-R01')
add('新请求同事实',[put(),put(requestId='sequence-request-2')],'同 active fact ID，stored=0','P0-R02')
other=copy.deepcopy(item);other['subjectId']=Q
add('相同内容不同成员',[put(),put(requestId='sequence-request-2',items=[other],sourceRecords=[])],'读取按 subjectIds 分离；不同成员可分别写入','P0-R04 / existing test_memory_store scope/dedup tests')
bad=copy.deepcopy(item);bad['kind']='invalid_kind'
add('批量含非法项',[put(items=[item,bad]),read],'invalid_request；原生 P0 未留下部分事实','P0-R03 / I3-T02')
add('非法账号格式',[op('recall',accountScope='invalid',query='星河项目')],'原生输入校验拒绝','P0-R14 / I1-T03')
add('跨账号读取',[put(),op('recall',accountScope=B,query='星河项目')],'native 空集；HTTP active account 不匹配为 403','P0-R04 / P0-H01')
add('跨聊天读取',[put(),op('recall',chatKey='wechat:private:99123402',query='星河项目')],'native 空集；HTTP 取决于该聊天是否 allowlisted','P0-R04 / P0-H02')
add('跨成员读取',[put(),op('recall',subjectIds=[Q],query='星河项目')],'有效 foreign subject 返回空集','P0-R04 / P0-H03')
add('过期代际写入',[put(expectedGeneration=999)],'stale soft response，未写入；错误归一化另存','MemoryStore.remember generation gate / P0-R11 cached stale')
add('过期代际复核',[put(),op('revalidate',memoryIds=[ref('step1.memoryIds.0')],expectedGeneration=999)],'stale=true，items=[]','P0-R05 / I3-T03')
add('过期代际原生召回',[put(),op('recall',query='星河项目',expectedGeneration=999)],'native recall 忽略此字段；不同适配面分别记录','P0-R05 / G-03')
add('普通写入后的代际',[put(),read],'成功 remember 沿用 generation=0；不预设 +1','P0-R05 / G-02')
add('删除推进代际',[put(),delete],'P0 单次 forget 从 0 到 1','P0-R10')
add('重复删除推进代际',[put(),delete,op('forget',memoryId=ref('step1.memoryIds.0'))],'第二次 forgotten=0，但 generation 再推进','P0-R11/R13')
add('删除后读取',[put(),delete,read],'已删除的 memory ID 不再返回','P0-R10 / I5-T01')
add('墓碑后同来源重放',[put(),delete,put(requestId='sequence-request-2',expectedGeneration=ref('step2.generation'))],'旧 source 身份被拒；stored=0','P0-R11 / I5-T02')
new_item=copy.deepcopy(item);new_item['sourceIds']=['2'*64];new_source={**source,'sourceId':'2'*64}
add('墓碑后新来源重申',[put(),delete,put(requestId='sequence-request-2',expectedGeneration=ref('step2.generation'),items=[new_item],sourceRecords=[new_source])],'同内容可由新来源重新写入；不是全内容禁写','P0-R11')
add('能力声明与导出',[op('capabilities'),op('export',format='memory-abi-v0.1')],'native 无接口；reference adapter 显式 unsupported','P0-R12 / P0-H04/H06')
add('导出快照后删除再导入',[put(),op('export',format='memory-abi-v0.1'),op('forget',memoryId=ref('step1.memoryIds.0')),op('import',bundle=ref('step2'))],'reference native migration unsupported；远端实际结果 NOT_RUN','G-04 / I5-S01')
offset={**source,'text':'前缀，星河项目开始准备，后缀','sourceStart':10,'originalLength':100}
add('来源片段与偏移',[put(sourceRecords=[offset]),op('revalidate',memoryIds=[ref('step1.memoryIds.0')],expectedGeneration=0)],'原生 evidence 扩展保留 sourceStart/sourceLength；七操作外的扩展单独注明','P0-R15 / I2-T01/T04')
add('同来源正文替换',[put(),put(requestId='sequence-request-2',sourceRecords=[{**source,'text':'试图替换的来源'}])],'首份来源正文保留','P0-R16 / I2-T03')
add('旧版无原文记录',[put(sourceRecords=[]),op('revalidate',memoryIds=[ref('step1.memoryIds.0')],expectedGeneration=0)],'接受写入但 hasEvidence=false，不伪造原文','P0-R09 / I2-T02')
add('派生关联与事实层',[put(),{'extension':'association_recall','request':{**scope,'memoryIds':[ref('step1.memoryIds.0')],'expectedGeneration':0,'query':'星河项目','limit':2}}],'关联扩展不新建 memory 行；扩展不是七操作的通用要求','P0-R07 / I4-T01')
add('关联扫描预算',[{'fixture':'140 scoped same-topic source-backed facts'}, {'extension':'association_recall','request':{**scope,'query':'星河项目','limit':2}}],'MAX_SCAN 触顶显式标记；fixture 种子由前步骤结果绑定','P0-R08 / I6-T01')
add('普通召回截断',[{'fixture':'three scoped same-topic facts'},op('recall',query='星河项目',limit=1)],'native recall 没有通用 budgetExhausted 标记','P0-R06 / I6-S01')
add('时间信息迁移',[{'fixture':'dated event plus distinct observation timestamp'},op('export',format='memory-abi-v0.1'),op('import',bundle=ref('step2'))],'native migration unsupported；比较器分开记录事件时间与记录时间，不预设保真','G-04; P0-R12')
add('情绪与关联迁移',[{'fixture':'literal historical emotion and source-grounded episode'},op('export',format='memory-abi-v0.1'),op('import',bundle=ref('step2'))],'native migration unsupported；来源丢失与字段丢失分开记录','G-04; P0-R12')
add('两个并发写入',[{'parallel':[put(requestId='concurrent-a'),put(requestId='concurrent-b')]}],'未在 P0 执行该调度；记录成功数、最终集合和代际，不预定线程赢家','UNMEASURED concurrent schedule')
add('删除与读取交错',[put(),{'parallel':[op('forget',memoryId=ref('step1.memoryIds.0')),op('revalidate',memoryIds=[ref('step1.memoryIds.0')],expectedGeneration=0)]},read],'未在 P0 执行该调度；记录 happens-before 与各自结果，最终删除状态另验','UNMEASURED concurrent schedule; I5-T01 sequential baseline')
assert len(sequences)==30

if __name__=='__main__':
 csv_path=ROOT/'tests/conformance/fixtures/semantic-divergence-template.csv';csv_path.parent.mkdir(parents=True,exist_ok=True)
 with csv_path.open('w',encoding='utf-8',newline='') as f:
  writer=csv.DictWriter(f,fieldnames=['sequence_id','title','operations_json','reference_observed','basis','system_a_actual','system_b_actual','divergence_type','status']);writer.writeheader()
  for r in sequences:writer.writerow({'sequence_id':r['id'],'title':r['title'],'operations_json':json.dumps(r['operations'],ensure_ascii=False),'reference_observed':r['reference_observed'],'basis':r['basis'],'system_a_actual':'null','system_b_actual':'null','divergence_type':'UNMEASURED','status':'NOT_RUN'})
 lines=['# Semantic divergence measurement protocol','', 'Version 0.1; 2026-10-28. Protocol/template only. No external system is executed here.','',
 '## Measurement unit and inputs','',
 'One sequence is the unit. Each system receives a fresh isolated scope/database and the same literal fixture facts and observation clock. Record implementation/API version and capabilities before execution. A missing operation is unsupported, not a successful no-op.',
 'Result references such as {"resultReference":"step1.memoryIds.0"} bind actual prior outputs; they are not literal IDs. Fixture/extension entries describe setup outside the seven-operation core and need explicit capability support. No setup step silently substitutes a different system operation.',
 '## Expected and observed semantics','',
 'reference_observed contains only cited P0 behavior or an explicit UNMEASURED limitation. Concurrent schedules and migration are not given invented reference outcomes. system_a_actual/system_b_actual remain JSON null and status NOT_RUN until someone executes that sequence.',
 '## Comparison rules','',
 '- Normalize random IDs to per-system logical handles while preserving equal/different identity and links. Do not compare literal UUID strings across systems.',
 '- Keep absent, null, false, empty list, and unsupported distinct. Keep native errors and any ABI normalization side by side.',
 '- Compare account/chat/subject fields separately. Empty final output alone does not prove prefiltering; record backend trace evidence when available.',
 '- Record event time separately from observation/update time. Clock or source-data mismatch makes the comparison incomparable.',
 '- Sequential replay requires an unchanged clock/generation/state unless the sequence explicitly changes it. Concurrent runs record partial order, linearization evidence and final state; they do not require an arbitrary winning thread.',
 '- Classify value_difference, scope_behavior, generation_behavior, evidence_loss, deletion_replay, budget_signal, capability_gap, format_mapping, incomparable, or none. Preserve multiple independent differences rather than collapsing them into a winner score.',
 '- A capability gap is not evidence of incorrect retrieval. A format mapping is not evidence of runtime conformance. No row is judged by which system is preferred.',
 '', '## Thirty sequences','', '| ID | Sequence | Reference behavior / basis |','|---|---|---|']
 for r in sequences:lines.append(f"| {r['id']} | {r['title']} | {r['reference_observed']} ({r['basis']}) |")
 lines+=['','## Artifacts','', 'The CSV template is tests/conformance/fixtures/semantic-divergence-template.csv. It has thirty rows with operations_json; both actual result columns are null and no external results are claimed. The generator tests/conformance/generate_protocol.py only writes documents.']
 (ROOT/'docs/SEMANTIC-DIVERGENCE-PROTOCOL.md').write_text('\n'.join(lines)+'\n',encoding='utf-8',newline='\n')
 print('Generated 30 protocol sequences and 30 NOT_RUN CSV rows; no system operations executed.')
