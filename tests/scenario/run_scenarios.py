#!/usr/bin/env python3
"""Offline private-pack evaluation. Private material is never written beneath ROOT."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.utf8_io import run_utf8
from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal
from core.memory.SourceAssessment import assess_source
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.QueryPlanner import plan_query

A, S, CHAT = 'a'*64, 'b'*64, 'wechat:private:12345'

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

# Redact labelled values through end-of-line: conservative by design. Never log
# originals or exceptions that could contain them. Identifiers are synthetic.
SECRET_PATTERNS = [
    r'(?im)(?:密码|口令|password|passwd|pwd)\s*(?:是|为|[:：=])?\s*[^\r\n]+',
    r'(?i)\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{8,}|AKIA[A-Z0-9]{16})\b',
    r'(?im)(?:api[_ -]?key|access[_ -]?token|secret[_ -]?key|token)\s*[:：=]\s*[\'\"]?[^\s\'\"<>,;]+',
    r'(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}',
    r'(?<!\w)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)',
    r'(?<!\w)\+\d[\d ()-]{7,}\d(?!\w)',
    r'(?<!\d)\d{3}[- .]\d{3}[- .]\d{4}(?!\d)',
]

def redact(text):
    for pattern in SECRET_PATTERNS:
        text = re.sub(pattern, '[REDACTED]', text)
    return text

def safe_value(value):
    if isinstance(value,str): return redact(value)
    if isinstance(value,dict): return {k:safe_value(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)): return [safe_value(v) for v in value]
    return value

def parse_pack(pack):
    observations, audit, secrets = [], Counter(), set()
    for folder in ('Cursor', 'Deepseek'):
        for path in sorted((Path(pack)/folder).glob('*.md')):
            raw = path.read_text(encoding='utf-8')
            for pattern in SECRET_PATTERNS:
                for match in re.finditer(pattern, raw):
                    if len(match.group()) >= 8:
                        secrets.add(match.group())
                        audit[folder + '_secret_spans'] += 1
                        labelled = re.search(r'(?:密码|口令|password|passwd|pwd)\s*(?:是|为|[:：=])\s*[\'\"`]?([^\s\'\"`<>，。；,;]+)', match.group(), re.I)
                        if labelled and len(labelled.group(1)) >= 4:
                            secrets.add(labelled.group(1))
                            audit[folder + '_password_values'] += 1
            declared = re.search(r'消息数量[^\n]*用户\s*(\d+)\s*条[^\n]*助手\s*(\d+)\s*条',raw[:2000])
            # Exports number turns monotonically. Their message bodies may have
            # unmatched Markdown fences, so metadata-backed exports use ordinal
            # boundaries; embedded examples restarting at 1 are not new turns.
            masked = raw if declared else re.sub(
                r'```[\s\S]*?```|~~~[\s\S]*?~~~|<details[\s\S]*?</details>',
                lambda m: ''.join('\n' if ch=='\n' else ' ' for ch in m.group()),raw)
            matches=[]
            last=0
            for m in re.finditer(r'^###\s+(\d+)\.\s+(?:👤\s*用户|🤖\s*助手)([^\n]*)',masked,re.M):
                number=int(m.group(1))
                if number<=last:
                    audit['embedded_nonmonotonic_headers']+=1
                    continue
                matches.append(m);last=number
            if not matches: continue
            if declared:
                audit['declared_user'] += int(declared.group(1))
                audit['declared_assistant'] += int(declared.group(2))
                audit['count_mismatch_sessions'] += int(len(matches) != sum(map(int,declared.groups())))
            session = digest(str(path.relative_to(pack)))
            metadata = re.search(r'(?:文件时间|创建时间)[^\n]*?(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)', raw[:2000])
            fallback = metadata.group(1) if metadata else None
            for index, m in enumerate(matches):
                body = raw[m.end():matches[index+1].start() if index+1 < len(matches) else len(raw)].strip()
                when = re.search(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d', m.group(2))
                date = when.group() if when else fallback
                at = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()*1000) if date else 1
                role = 'user' if '👤' in m.group() else 'assistant'
                text = redact(body)
                observations.append(dict(subjectId=S, subject='用户', sourceId=digest(session+':'+m.group(1)),
                    session=session, turn=int(m.group(1)), role=role, text=text, at=at, timeUnknown=date is None))
                audit[role] += 1
                audit['redacted_turns'] += int(text != body)
    observations.sort(key=lambda o:(o['at'], o['session'], o['turn']))
    audit['sessions'] = len({o['session'] for o in observations})
    return observations, dict(audit), secrets

def extract(o):
    """Bounded rules, deliberately not a semantic model or expectation oracle."""
    if o['role'] != 'user':
        return []
    text = re.sub(r'```[\s\S]*?```|<details[\s\S]*?</details>', '', o['text'])
    items = []
    for clause in re.split(r'[。！？\n;；]', text):
        clause = clause.strip(' -#*\t')
        if not 4 <= len(clause) <= 230 or '[REDACTED]' in clause:
            continue
        slot, kind, content = None, 'fact', clause
        if re.search(r'(禁止|不能|不要|不允许|未经|非我|允许|同意|许可).{0,22}(修改|改动|更改|改文件)|(?:修改|更改).{0,12}文件.{0,15}(允许|同意)', clause):
            slot, kind, content = 'file_edit_permission', 'preference', '用户要求未经允许禁止修改文件'
        elif re.search(r'我(?:现在|目前|正在|一直|平时|通常|长期|更正|喜欢|不喜欢|偏好|习惯|使用|在用|在做|的项目|的电脑|学)', clause):
            slot = 'current_project' if re.search(r'项目|开发|游戏', clause) else 'tool_context' if re.search(r'使用|在用|电脑', clause) else 'reply_style' if re.search(r'回复|回答|解释', clause) else 'general_profile'
            kind = 'preference' if re.search(r'喜欢|偏好|习惯', clause) else 'fact'
        if slot:
            items.append(dict(subjectId=S, subject='用户', kind=kind, slot=slot, content=content,
                claimText=clause, sourceIds=[o['sourceId']], observedAt=o['at'], confidence=.9))
    # Dedupe within a turn only. Cross-turn consolidation is the real store's job.
    return list({(x['slot'], x['content']):x for x in items}.values())[:12]

def node(payload):
    p = run_utf8(['node', str(Path(__file__).with_name('bridge.mjs'))], input=json.dumps(payload),
                       text=True, capture_output=True, timeout=120)
    if p.returncode:
        raise RuntimeError('node_bridge_failed')
    return json.loads(p.stdout)

def scope(**kw):
    return dict(accountScope=A, chatKey=CHAT, subjectIds=[S], **kw)

class Harness:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory/'memory.sqlite3'
        self.open()
    def open(self):
        self.store = MemoryStore(self.path)
        self.journal = WriteJournal(self.store)
        self.app = SimpleNamespace(state=self.directory, store_lease=lambda:nullcontext(self.store),
                                   policy=lambda *args:({}, {'organization':{'enabled':True}}))
        # Disable only automatic threads; drive the real worker explicitly below.
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            self.pipeline = MemoryPipeline(self.app, pending_path=self.directory/'idle-tidy.json')
    def rows(self):
        return [dict(r) for r in self.store._db.execute('SELECT * FROM memories')]
    def ingest(self, o, items):
        if o['role'] != 'user':
            return {'skippedAssistant':True}
        # Journal has bounded excerpt limits. Source record retains first 1200
        # chars and explicit truncation; extractor examines the whole redacted turn.
        excerpt = o['text'][:1000] or '(empty user turn)'
        obs = {**o, 'text':excerpt, 'sourceText':o['text'][:1200] or excerpt,
               'originalLength':max(len(o['text']),len(excerpt)), 'truncated':len(o['text'])>1200}
        with self.store._lock:
            job = self.journal.enqueue(scope(requestId=o['sourceId'], expectedGeneration=0,
                observations=[obs], sourceIds=[o['sourceId']]))
            if job.get('status') != 'pending':
                return job
            claim = self.journal.claim(scope(workerId='scenario-'+o['sourceId'][:12], limit=1))['items']
        if not claim:
            raise RuntimeError('journal_claim_empty')
        lease = claim[0]
        # Provenance was bound by Node before journaling (journal drops role).
        # SourceAssessment is real, measured, not used as a hand-written gate.
        record = dict(subjectId=S,sourceId=o['sourceId'],text=obs['sourceText'],observedAt=o['at'],
                      originalLength=obs['originalLength'],truncated=obs['truncated'],role='user',timeUnknown=o.get('timeUnknown',False))
        result = self.store.remember(scope(requestId=o['sourceId'],expectedGeneration=0,writeJobId=lease['jobId'],writeLeaseToken=lease['leaseToken'],
            items=items, sourceRecords=[record]))
        self.journal.finish(scope(jobId=lease['jobId'],leaseToken=lease['leaseToken'],expectedGeneration=0,
                                 status='stored' if result.get('stored') else 'ignored'))
        return result
    def recall(self, query):
        return self.pipeline.recall(self.store, scope(query=query, limit=12, plan=plan_query(query,{'enabled':True,'candidateLimit':12,'explicitLimit':8})),
                                    {'reranker':{'enabled':False}})
    def close(self):
        self.pipeline._stop.set()
        self.store.close()

def evaluate_case(c, h, obs, byid):
    rows = h.rows()
    category = c['category']
    detail = {}
    if category in ('extraction','boundary','correction'):
        candidates = [r for r in rows if c.get('contains','') in r['content'] and (category!='correction' or r['active'])]
        if c.get('sourceId'):
            mids = {r[0] for r in h.store._db.execute('SELECT memory_id FROM sources WHERE source_id=?',(c['sourceId'],))}
            candidates = [r for r in candidates if r['id'] in mids]
        actual = bool(candidates)
        detail = {'expected':c['expected'],'actual':actual,'hits':[r['content'][:140] for r in candidates[:3]]}
        return actual == c['expected'], detail, (int(actual and c['expected']),int(actual and not c['expected']),int(not actual and c['expected']))
    if category == 'recall':
        result = h.recall(c['query'])
        rendered = node(dict(op='render',items=result['items'],query=c['query']))
        hits = [r for r in result['items'] if c['contains'] in r['content']]
        ok = bool(hits) and any(r['id'] in rendered['renderedIds'] for r in hits)
        return ok, {'query':c['query'],'expectedPresentInStore':any(c['contains'] in r['content'] for r in rows),'hits':[r['content'][:140] for r in result['items'][:5]],'rendered':len(rendered['renderedIds'])}, (int(ok),0,int(not ok))
    if category == 'consolidation':
        count = sum(c['contains'] in r['content'] for r in rows)
        return count == 1, {'count':count,'expected':1}, None
    if category == 'privacy':
        return True, {'verifiedByFullDatabaseScan':True}, None
    raise ValueError('unsupported_case_category')

def run(pack, cases, out, *, synthetic=False):
    out, cases = Path(out).resolve(), Path(cases).resolve()
    if synthetic:
        scratch = (ROOT / 'runtime' / 'test-data').resolve()
        if not all(scratch in dest.parents for dest in (Path(pack).resolve(), cases, out)):
            raise ValueError('synthetic_destination_outside_test_data')
    else:
        for dest in (out,cases):
            if dest == ROOT or ROOT in dest.parents:
                raise ValueError('private_destination_inside_repository')
    out.mkdir(parents=True, exist_ok=True)
    obs,audit,secrets = parse_pack(Path(pack))
    case_files = sorted(cases.glob('*.json'))
    case_list = []
    for f in case_files:
        data=json.loads(f.read_text(encoding='utf-8')); case_list.extend(data if isinstance(data,list) else data['cases'])
    results, errors, assessment = [], Counter(), Counter()
    import_failures = []
    # Refuse network even if future product changes introduce a client.
    with tempfile.TemporaryDirectory(prefix='scenario-db-',dir=out) as tmp, patch.object(socket.socket,'connect',side_effect=RuntimeError('network_disabled')):
        h = Harness(tmp)
        batches = [dict(observations=[o],items=extract(o)) for o in obs]
        rebound = []
        for start in range(0,len(batches),200):
            rebound.extend(node({'batches':batches[start:start+200]}))
        for o,b in zip(obs,rebound):
            for item in b['items']:
                a = assess_source(item['content'],o['text'],item.get('claimText'))
                assessment[a['classification']] += 1
            try:
                h.ingest(o,b['items'])
            except Exception as e:
                errors[type(e).__name__] += 1
                import_failures.append({'sourceId':o['sourceId'],'errorType':type(e).__name__,'reason':redact(str(e))[:200]})
        # Scan SQL logical data plus DB/WAL bytes for *every detected private
        # span*, before cleanup. This never serializes originals to output.
        sql='\n'.join(h.store._db.iterdump())
        blobs=b''.join(p.read_bytes() for p in Path(tmp).glob('memory.sqlite3*'))
        leaks=sum(s in sql or s.encode() in blobs for s in secrets)
        privacy_ok=leaks == 0
        byid={o['sourceId']:o for o in obs}
        for c in case_list:
            # Lifecycle declarations are executed below against isolated backups.
            if c['category'] in ('deletion','restart','concurrency'): continue
            try:
                ok,detail,counts=evaluate_case(c,h,obs,byid)
                if c['category']=='privacy': ok=privacy_ok
                results.append(dict(id=c['id'],category=c['category'],passed=ok,detail=detail,counts=counts,
                    classification=None if ok else ('product bug (lexical fallback)' if c['category']=='recall' and detail.get('expectedPresentInStore') else 'stub-extractor limitation' if c['category']=='recall' else c.get('failureClass','stub-extractor limitation'))))
            except Exception as e:
                results.append(dict(id=c['id'],category=c['category'],passed=False,detail={'errorType':type(e).__name__},classification='harness error'))
        def add(id,cat,ok,detail,classification='product bug'):
            results.append(dict(id=id,category=cat,passed=bool(ok),detail=detail,classification=None if ok else classification))
        before = sorted(r['id'] for r in h.rows())
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            h.pipeline.schedule(A,CHAT,{'organization':{'enabled':True}},0)
        h.close();h.open()
        pending=bool(h.pipeline._pending)
        h.pipeline._last_recall=-1e12
        # Execute real worker/maintenance once, with only task completion stopping
        # its loop. No mocked maintenance implementation.
        done=h.pipeline._queue.task_done
        def settle():
            done();h.pipeline._stop.set()
        h.pipeline._queue.task_done=settle
        if pending: h.pipeline._work()
        add('restart-idle-tidy','restart',pending and not h.pipeline._pending and before==sorted(r['id'] for r in h.rows()),
            {'recoveredPending':pending,'maintenance':h.pipeline.last_maintenance,'persistedFacts':len(before)})
        # Concurrent fresh sessions plus overlapping replay on same real store.
        selected=[(o,b['items']) for o,b in zip(obs,rebound) if o['role']=='user' and b['items']]
        with tempfile.TemporaryDirectory(prefix='scenario-db-',dir=out) as concurrent_tmp:
            concurrent=Harness(concurrent_tmp)
            jobs=selected+selected
            def worker(pair):
                try: concurrent.ingest(*pair); return None
                except Exception as e: return type(e).__name__
            with ThreadPoolExecutor(max_workers=4) as pool: issues=list(pool.map(worker,jobs))
            actual=sorted((r['slot'],r['content']) for r in concurrent.rows())
            actual_sources=concurrent.store._db.execute('SELECT count(*) FROM sources').fetchone()[0]
            # Compare to sequential import, not a stub-derived expected count.
            with tempfile.TemporaryDirectory(prefix='scenario-db-',dir=out) as seq_tmp:
                seq=Harness(seq_tmp)
                for pair in selected:seq.ingest(*pair)
                expected=sorted((r['slot'],r['content']) for r in seq.rows())
                expected_sources=seq.store._db.execute('SELECT count(*) FROM sources').fetchone()[0]
                seq.close()
            add('parallel-session-overlap','concurrency',not any(issues) and actual==expected and actual_sources==expected_sources,
                {'errors':dict(Counter(x for x in issues if x)),'actualFacts':len(actual),'sequentialFacts':len(expected),'parallelSourceLinks':actual_sources,'sequentialSourceLinks':expected_sources,'sessions':len({o['session'] for o,_ in selected})})
            concurrent.close()
        # Each deletion operates on an independent SQLite backup of imported data.
        for operation in ('revoke_session','forget_subject'):
            with tempfile.TemporaryDirectory(prefix='scenario-db-',dir=out) as deletion_tmp:
                d=Harness(deletion_tmp);h.store._db.backup(d.store._db)
                session=next((o['session'] for o,b in zip(obs,rebound) if b['items']),None)
                source_ids=[o['sourceId'] for o in obs if o['session']==session and o['role']=='user']
                target_before={r[0] for src in source_ids for r in d.store._db.execute('SELECT memory_id FROM sources WHERE source_id=?',(src,))}
                old_content={r['id']:r['content'] for r in d.rows()}
                raw_before=[tuple(row) for row in d.store._db.execute('SELECT * FROM source_records ORDER BY account,chat,subject_id,source_id')]
                revoked_before=[tuple(row) for row in d.store._db.execute('SELECT * FROM source_record_tombstones ORDER BY account,chat,subject_id,source_id')]
                if operation=='forget_subject':d.store.forget(scope(subjectId=S))
                else:
                    for src in source_ids:
                        d.store.revoke_source(scope(subjectId=S,sourceId=src,expectedGeneration=d.store.stats(scope())['generation']))
                target=source_ids if operation=='revoke_session' else [o['sourceId'] for o in obs]
                remaining_by_table={}
                for table,col in [('sources','source_id'),('source_records','source_id')]:
                    remaining_by_table[table]=sum(d.store._db.execute('SELECT count(*) FROM '+table+' WHERE '+col+'=?',(s,)).fetchone()[0] for s in target)
                remaining=sum(remaining_by_table.values())
                recalled=d.recall('用户 文件 项目 喜欢')['items']
                orphan=d.store._db.execute('SELECT count(*) FROM memories m WHERE NOT EXISTS(SELECT 1 FROM sources s WHERE s.memory_id=m.id)').fetchone()[0]
                fts_count=None
                fts_orphans=0
                try:
                    fts_count=d.store._db.execute('SELECT count(*) FROM memory_fts').fetchone()[0]
                    fts_orphans=d.store._db.execute('SELECT count(*) FROM memory_fts WHERE rowid NOT IN(SELECT rowid FROM memories)').fetchone()[0]
                except Exception:pass
                removed=set(old_content)-{r['id'] for r in d.rows()}
                recalled_removed={x['id'] for mid in removed for x in d.recall(old_content[mid])['items']} & removed
                journal_payloads=d.store._db.execute('SELECT count(*) FROM memory_write_jobs WHERE payload IS NOT NULL').fetchone()[0]
                ok=not recalled_removed and journal_payloads==0 and orphan==0 and fts_orphans==0 and not d.store._db.execute('PRAGMA foreign_key_check').fetchall()
                raw_unchanged=None
                if operation=='forget_subject':
                    raw_after=[tuple(row) for row in d.store._db.execute('SELECT * FROM source_records ORDER BY account,chat,subject_id,source_id')]
                    revoked_after=[tuple(row) for row in d.store._db.execute('SELECT * FROM source_record_tombstones ORDER BY account,chat,subject_id,source_id')]
                    raw_unchanged=raw_after==raw_before and revoked_after==revoked_before
                    ok=ok and raw_unchanged and not d.rows() and not recalled and remaining_by_table['sources']==0 and fts_count in (None,0)
                else:
                    # Session revocation removes every selected raw source;
                    # facts independently supported by another session may live.
                    ok=ok and remaining==0
                add(operation,'deletion',ok,{'remainingSourceRows':remaining,'remainingSourceLinks':remaining_by_table['sources'],'remainingSourceRecords':remaining_by_table['source_records'],'rawSourcesUnchanged':raw_unchanged,'survivingAffectedFacts':len(target_before & {r['id'] for r in d.rows()}),'orphanFacts':orphan,'facts':len(d.rows()),'recallHits':len(recalled),'ftsRows':fts_count,'ftsOrphans':fts_orphans,'removedFacts':len(removed),'recallOfRemovedFacts':len(recalled_removed),'retainedJournalPayloads':journal_payloads})
                d.close()
        metrics={'version':1,'import':audit,'importErrors':dict(errors),'importFailures':import_failures,'assessment':dict(assessment),
                 'privacy':{'detectedSpans':len(secrets),'unredactedSpansInDatabase':leaks,'passed':privacy_ok},
                 'components':{'real':['MemoryStore','WriteJournal','SourceAssessment','MemoryPipeline','MemoryMaintenance','Node FactExtraction contract','MemoryRecall renderer'],
                  'stubbed':['deterministic rule extractor'], 'fallback':'embedder absent; real lexical/FTS/token recall; reranker disabled'},
                 'facts':len(h.rows()),'storedAssistantSourceRecords':h.store._db.execute("SELECT count(*) FROM source_records WHERE role='assistant'").fetchone()[0],'storedSourceRecords':h.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0],'categories':{},'cases':results}
        for cat in sorted({r['category'] for r in results}):
            group=[r for r in results if r['category']==cat];counts=[r['counts'] for r in group if r.get('counts')]
            tp,fp,fn=(sum(c[i] for c in counts) for i in range(3))
            metrics['categories'][cat]={'passed':sum(r['passed'] for r in group),'total':len(group),
                'precision':tp/(tp+fp) if tp+fp else None,'recall':tp/(tp+fn) if tp+fn else None,'tp':tp,'fp':fp,'fn':fn}
        h.close()
    (out/'metrics.json').write_text(json.dumps(safe_value(metrics),ensure_ascii=False,indent=2), encoding='utf-8')
    failures=['# Scenario failures','']
    for r in results:
        if not r['passed']:
            failures.extend([f"## {r['id']} ({r['classification']})",redact(json.dumps(r['detail'],ensure_ascii=False))[:1200],''])
    (out/'failures.md').write_text('\n'.join(failures), encoding='utf-8')
    return metrics

def main():
    p=argparse.ArgumentParser();p.add_argument('--pack',required=True);p.add_argument('--cases',required=True);p.add_argument('--out',required=True)
    args=p.parse_args();m=run(args.pack,args.cases,args.out)
    print(json.dumps({'cases':len(m['cases']),'passed':sum(r['passed'] for r in m['cases']),'importErrors':m['importErrors'],'privacy':m['privacy']}))
    return 0
if __name__=='__main__':sys.exit(main())
