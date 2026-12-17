"""Synthetic daily-scope lexical scaling. Diagnostics, not a wall-clock unit gate."""
import argparse
import json
from pathlib import Path
import statistics
import math
import tempfile
import time

from core.memory.MemoryStore import MemoryStore

ROOT = Path(__file__).resolve().parents[2]
SCOPE = {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:123', 'subjectIds': ['b' * 64]}


def seed(store, count):
    rows, sources, fts = [], [], []
    for i in range(count):
        mid, source = f'{i+1:064x}', f'{i+count+1:064x}'
        text = f'合成编号{i:06d} 计划周五提交论文并学习 Python'
        rows.append((mid, SCOPE['accountScope'], SCOPE['chatKey'], 'b'*64, '合成成员', 'fact', text,
                     text.casefold(), '', '', .5, .9, 1800000000000, 1800000000000, 1800000000000, 1, None, 0))
        sources.append((SCOPE['accountScope'], SCOPE['chatKey'], source, 'b'*64, 'fact', text.casefold(), mid))
    with store._db:
        store._db.executemany('INSERT INTO memories(id,account,chat,subject_id,subject,kind,content,norm_content,slot,value_norm,importance,confidence,observed_at,created_at,updated_at,active,supersedes,generation) VALUES('+','.join('?'*18)+')', rows)
        store._db.executemany('INSERT INTO sources VALUES(?,?,?,?,?,?,?)', sources)
        if store._has_fts:
            store._db.execute('INSERT INTO memory_fts(rowid,content) SELECT rowid,content FROM memories')


def measure(count, repeats=7, *, with_evidence=False):
    scratch = ROOT/'runtime/test-data'; scratch.mkdir(parents=True, exist_ok=True)
    result = []
    with tempfile.TemporaryDirectory(prefix='recall-scale-', dir=scratch) as directory:
        store = MemoryStore(Path(directory)/'synthetic.sqlite3', now=lambda:1800000000000)
        try:
            seed(store, count)
            if with_evidence:
                with store._db:
                    store._db.execute('INSERT INTO source_records(account,chat,subject_id,source_id,text,observed_at,created_at,'
                        'truncated,source_length,source_start,role,original_text,time_unknown) '
                        "SELECT s.account,s.chat,s.subject_id,s.source_id,m.content,m.observed_at,m.created_at,0,length(m.content),0,'user',m.content,0 "
                        'FROM sources s JOIN memories m ON m.id=s.memory_id')
            for query in ('提交论文', '论文', '合成编号000042'):
                times, counts = [], []
                for i in range(repeats+2):
                    queries = []; store._db.set_trace_callback(queries.append)
                    start = time.perf_counter()
                    response = store.recall({**SCOPE, 'query':query, 'limit':8})
                    elapsed = (time.perf_counter()-start)*1000
                    store._db.set_trace_callback(None)
                    if i >= 2:
                        times.append(elapsed); counts.append(sum(not q.startswith('--') for q in queries))
                result.append({'memories':count,'sourceRecords':count if with_evidence else 0,'query':query,'medianMs':statistics.median(times),
                    'p95Ms':sorted(times)[max(0,math.ceil(len(times)*.95)-1)],'sqlStatements':max(counts),
                    'hits':len(response['items']),'truncated':response['budgetExhausted']})
        finally:
            store.close()
    return result


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--with-evidence', action='store_true')
    args=parser.parse_args()
    if args.output is None:
        args.output=ROOT/'runtime/test-data'/('recall-scale-evidence.json' if args.with_evidence else 'recall-scale.json')
    rows=[row for count in (1000,3000) for row in measure(count,with_evidence=args.with_evidence)]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp=args.output.with_suffix('.tmp');temp.write_text(json.dumps(rows,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');temp.replace(args.output)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == '__main__': main()
