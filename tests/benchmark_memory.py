"""Real 3,000-record store benchmark using the delivered CPU ONNX BGE embedder."""
import json
import math
import statistics
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"platform"/"scripts"))
from memory_store import MemoryStore
from memory_embedding import OnnxEmbedder

ACCOUNT="f"*64
SUBJECT="e"*64
CHAT="wechat:group:30001"
N=3000

def percentile(values,p):
    data=sorted(values)
    return data[min(len(data)-1,math.ceil(p*len(data))-1)]

def main():
    db=ROOT/"work"/"memory-benchmark-3000.sqlite"
    for suffix in ("","-wal","-shm"):
        path=Path(str(db)+suffix)
        if path.exists(): path.unlink()
    embedder=OnnxEmbedder(ROOT/"models"/"bge-small-zh-v1.5",ROOT/"runtime"/"vendor313")
    store=MemoryStore(db,embedder=embedder,half_life_days=14,semantic_threshold=.55)
    base={"accountScope":ACCOUNT,"chatKey":CHAT}
    t0=time.perf_counter()
    for first in range(0,N,12):
        items=[]
        for i in range(first,min(first+12,N)):
            content=("我正在学习Rust编程，当前练习项目编号00000。" if i==0 else
                     f"该成员记录的兴趣主题是类别{i%37:02d}，唯一事实编号{i:05d}，备注为长期保留的个人偏好和计划。")
            items.append({"subjectId":SUBJECT,"subject":"benchmark-user","kind":"fact" if i else "preference",
                "content":content,"importance":.7,"confidence":.9,"sourceIds":[f"benchmark-source-{i:05d}"],
                "slot":f"benchmark-slot-{i:05d}","observedAt":int(time.time()*1000)})
        result=store.remember({**base,"requestId":f"benchmark-batch-{first//12:04d}","expectedGeneration":0,"items":items})
        if not result.get("ok") or result.get("stored") != len(items):
            raise RuntimeError(f"seed batch failed at {first}: {result}")
    insert_seconds=time.perf_counter()-t0
    exact={"query":"唯一事实编号00001","limit":8,**base}
    semantic={"query":"他在学习哪一种编程语言","limit":8,**base}
    cases={}
    expected={"exact":"唯一事实编号00001","semantic":"我正在学习Rust编程"}
    for label,request in (("exact",exact),("semantic",semantic)):
        cold=[]
        for _ in range(30):
            store._vector_cache.clear()
            t=time.perf_counter(); got=store.recall(request); cold.append((time.perf_counter()-t)*1000)
            if not any(expected[label] in item["content"] for item in got["items"]):
                raise RuntimeError(f"{label} query did not retrieve expected fact {expected[label]!r}")
        # Populate cache once, then time 30 repeat reads.
        store.recall(request)
        warm=[]
        for _ in range(30):
            t=time.perf_counter(); got=store.recall(request); warm.append((time.perf_counter()-t)*1000)
            if not any(expected[label] in item["content"] for item in got["items"]):
                raise RuntimeError(f"{label} warm query did not retrieve expected fact {expected[label]!r}")
        cases[label]={"coldP95Ms":percentile(cold,.95),"coldMedianMs":statistics.median(cold),
                      "warmP95Ms":percentile(warm,.95),"warmMedianMs":statistics.median(warm),
                      "coldSamplesMs":[round(x,3) for x in cold],"warmSamplesMs":[round(x,3) for x in warm]}
    result={"records":N,"scope":"one account + one group + one subject","embedder":embedder.name,
            "dimension":embedder.dimension,"insertBatches":math.ceil(N/12),"insertSeconds":insert_seconds,
            "performanceTargetP95Ms":100,"cases":cases,"allP95UnderTarget":all(v["coldP95Ms"]<100 and v["warmP95Ms"]<100 for v in cases.values())}
    output=ROOT/"artifacts"/"performance-store.json"
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    store.close()
    print(json.dumps({k:v for k,v in result.items() if k!="cases"},ensure_ascii=False,indent=2))
    print("exact:",cases["exact"]["coldP95Ms"],cases["exact"]["warmP95Ms"])
    print("semantic:",cases["semantic"]["coldP95Ms"],cases["semantic"]["warmP95Ms"])
    print("artifact:",output)

if __name__=="__main__": main()
