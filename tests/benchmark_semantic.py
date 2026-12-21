"""Run from repository root. No remote calls or personal inputs."""
import sys,time,statistics
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from semantic import Encoder,rank,grams,norm
from local_route import route
import numpy as np

rows=[]
queries=[]
for line in Path(__file__).with_name("semantic_cases.txt").read_text("utf8").splitlines():
    key,desc,*cases=line.split("|")
    rows.append(dict(id=key,name=key,description=desc,metadata={}))
    queries.extend((key,q) for q in cases)
assert len(set(q for _,q in queries))==200
if __name__=="__main__":
    print("rules top1",sum((route(q,'generic','auto',rows)['selected'] or [{}])[0].get('id')==k for k,q in queries),flush=True)
    for name in ("small","bge-m3"):
        start=time.perf_counter()
        enc=Encoder("models/"+name,("b9837c19ce154ff0726d398ee77abbc03a7faf0476c6f93016c84e531be7ebb5","48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26")) if name=="small" else Encoder("models/"+name)
        print(name,"load",round(time.perf_counter()-start,3),flush=True)
        docs=[r["name"]+" "+r["description"] for r in rows]
        idx=np.stack([enc.encode(d) for d in docs]),list(range(len(rows))),[grams(norm(d)) for d in docs]
        elapsed=[]
        hits=[]
        for key,q in queries:
            start=time.perf_counter()
            vec=enc.encode(("为这个句子生成表示以用于检索相关文章：" if name=="small" else "")+q)
            result=rank(idx,vec,q,rows,"generic")
            elapsed.append((time.perf_counter()-start)*1000)
            hits.append([x["id"] for x in result].index(key))
        print("top1/5/6",*[sum(v<n for v in hits) for n in (1,5,6)],"p50/p95 ms",np.percentile(elapsed,[50,95]),flush=True)
        print("unrelated top scores", [rank(idx,enc.encode(q),q,rows,"generic")[0]["similarity"] for q in ("你好","随便","谢谢","帮帮我","今天吃什么","明天会下雨吗","再说吧","继续","一加一等于几","不需要修改")],flush=True)
