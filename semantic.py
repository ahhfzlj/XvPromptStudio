"""Optional CPU-only Skill retrieval. Never download or execute model code."""
from contextlib import closing
from hashlib import sha256, file_digest
import logging
from pathlib import Path
import sqlite3
import threading
import time

from local_route import grams, norm

WEIGHTS = "2237f770aad5c71bbc1fc2d361a57f9a37400574cc9eff32626f0cdb49234730"
TOKENIZER = "249df0778f236f6ece390de0de746838ef25b9d6954b68c2ee71249e0a9d8fd4"
LIMIT = 24
TOP = 6


class Encoder:
    def __init__(self, folder, hashes=(WEIGHTS,TOKENIZER)):
        paths = [Path(folder)/name for name in ("model_int8.onnx","tokenizer.json")]
        for path, expected in zip(paths,hashes,strict=True):
            with path.open("rb") as stream:
                if file_digest(stream,"sha256").hexdigest()!=expected:
                    raise ValueError("Model integrity error")
        import onnxruntime as ort
        from tokenizers import Tokenizer
        opt=ort.SessionOptions()
        opt.intra_op_num_threads=4
        opt.add_session_config_entry("session.intra_op.allow_spinning","0")
        self.session=ort.InferenceSession(str(paths[0]),opt,providers=["CPUExecutionProvider"])
        self.fields={x.name for x in self.session.get_inputs()}
        self.tokenizer=Tokenizer.from_file(str(paths[1]))
        self.tokenizer.enable_truncation(max_length=192)
        self.key="v1:"+":".join(hashes)

    def encode(self, text):
        import numpy as np
        seq=self.tokenizer.encode(text)
        values=dict(input_ids=seq.ids,attention_mask=seq.attention_mask,token_type_ids=seq.type_ids)
        inputs={k:np.asarray([values[k]],dtype=np.int64) for k in self.fields}
        vec=self.session.run(["last_hidden_state"],inputs)[0][0,0]
        length=np.linalg.norm(vec)
        if not np.isfinite(length) or length<=0:
            raise ValueError("Invalid embedding")
        return vec/length


def documents(row):
    meta=row["metadata"]
    main=row["name"]+" "+row["description"]
    tags=meta.get("tags","")[:400]
    examples=meta.get("examples","")[:600].split("|")[:3]
    return [main]+([row["name"]+" "+tags] if tags else [])+[x.strip() for x in examples if x.strip()]


def build_index(encoder, path, items, stopped=None):
    import numpy as np
    vectors, offsets, terms = [], [], []
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vec BLOB)")
        db.execute("CREATE TEMP TABLE live (key TEXT PRIMARY KEY)")
        for row in items:
            docs=documents(row)
            terms.append(grams(norm(" ".join(docs))))
            offsets.append(len(vectors))
            for doc in docs:
                if stopped is not None and stopped.is_set():
                    raise InterruptedError("Index closed")
                key=sha256((encoder.key+"\0"+doc).encode()).hexdigest()
                db.execute("INSERT OR IGNORE INTO live VALUES (?)",(key,))
                cached=db.execute("SELECT vec FROM embeddings WHERE key=?",(key,)).fetchone()
                vec=np.frombuffer(cached[0],dtype=np.float32) if cached and len(cached[0])%4==0 else None
                if vec is None or vec.size!=1024 or not .999<np.linalg.norm(vec)<1.001:
                    vec=encoder.encode(doc)
                    db.execute("INSERT OR REPLACE INTO embeddings VALUES (?,?)",(key,vec.tobytes()))
                vectors.append(vec)
        db.execute("DELETE FROM embeddings WHERE key NOT IN (SELECT key FROM live)")
    return (np.stack(vectors) if vectors else None,offsets,terms)


def rank(index, query_vector, raw, items, target):
    import numpy as np
    vectors, offsets, terms=index
    scores=np.maximum.reduceat(np.einsum("ij,j->i",vectors,query_vector),offsets)
    words=grams(norm(raw))
    rows=[]
    for row,score,tokens in zip(items,scores,terms,strict=True):
        platform=row["metadata"].get("platform","general")
        bonus=.10 if platform==target and platform!="general" else 0
        lexical=len(words & tokens)/max(1,len(words)*len(tokens))**.5
        rows.append(dict(id=row["id"],name=row["name"],similarity=round(float(score),4),
                         score=round(float(score)+.16*lexical+bonus,4)))
    return sorted(rows,key=lambda x:(-x["score"],x["id"]))


class SemanticIndex:
    def __init__(self, folder, directory):
        self.folder=Path(folder)
        self.path=Path(directory)/"semantic-index.sqlite3"
        self.state="idle" if self.folder.is_dir() else "missing"
        self.stopped=threading.Event()
        self.worker=None
        self.lock=threading.Lock()
        self.busy=threading.Lock()
        self.snapshot=None
        self.pending=None
        self.encoder=None

    def install(self, items):
        with self.lock:
            if self.stopped.is_set() or self.state not in ("missing","failed"):
                return
            self.state="downloading"
            self.progress=0
        threading.Thread(target=self._install,args=(items,),daemon=True).start()

    def _install(self, items):
        from tempfile import TemporaryDirectory
        from urllib.request import urlopen
        base="https://huggingface.co/onnx-community/bge-m3-ONNX/resolve/25b9af8e87a38eb120cfe87125383677b9cd309e/"
        files=[("tokenizer.json",17082799,TOKENIZER),("onnx/model_int8.onnx",568479395,WEIGHTS)]
        try:
            self.folder.parent.mkdir(parents=True,exist_ok=True)
            with TemporaryDirectory(dir=self.folder.parent) as temp:
                received=0
                for name,size,digest in files:
                    dest=Path(temp)/Path(name).name
                    h=sha256()
                    with urlopen(base+name,timeout=90) as response, dest.open("wb") as out:
                        while chunk:=response.read(512*1024):
                            if self.stopped.is_set():
                                return
                            if out.tell()+len(chunk)>size:
                                raise ValueError("Unexpected model size")
                            out.write(chunk)
                            h.update(chunk)
                            received+=len(chunk)
                            self.progress=received*100//585562194
                    if dest.stat().st_size!=size or h.hexdigest()!=digest:
                        raise ValueError("Invalid model package")
                self.folder.mkdir(exist_ok=True)
                for f in Path(temp).iterdir():
                    f.replace(self.folder/f.name)
            with self.lock:
                self.encoder=None
                self.pending=None
                self.state="idle"
            self.refresh(items)
        except Exception as exc:
            logging.warning("Model install failed: %s",type(exc).__name__)
            self.state="failed"

    def refresh(self, items):
        with self.lock:
            if self.stopped.is_set() or self.state in ("missing","failed","downloading"):
                return
            if self.pending==items or (self.snapshot==items and self.state=="ready"):
                return
            self.pending=items
            if self.state!="building":
                self.state="building"
                self.worker=threading.Thread(target=self._worker,daemon=True)
                self.worker.start()

    def close(self):
        with self.lock:
            self.stopped.set()
            worker=self.worker
        if worker:
            worker.join()

    def _worker(self):
        try:
            if self.encoder is None:
                self.encoder=Encoder(self.folder)
            while not self.stopped.is_set():
                with self.lock:
                    rows=self.pending
                index=build_index(self.encoder,self.path,rows,self.stopped)
                with self.lock:
                    if rows is self.pending:
                        self.snapshot,self.index=rows,index
                        self.state="ready"
                        return
        except Exception as exc:
            if self.stopped.is_set():
                return
            logging.warning("Semantic index unavailable: %s",type(exc).__name__)
            self.state="failed"

    def search(self, items, raw, target):
        if not items or not raw.strip() or self.stopped.is_set():
            return []
        self.refresh(items)
        with self.lock:
            if self.state!="ready" or items!=self.snapshot:
                return []
            index,encoder=self.index,self.encoder
        try:
            with self.busy:
                return rank(index,encoder.encode(raw),raw,items,target)
        except Exception as exc:
            with self.lock:
                if self.state=="ready" and self.index is index:
                    self.state="failed"
            logging.warning("Semantic query failed: %s",type(exc).__name__)
            return []


def shortlist(store, items, raw, target):
    engine=getattr(store,"semantic",None)
    if not engine:
        return items,{}
    start=time.perf_counter()
    ranked=engine.search(items,raw,target)
    report=dict(state=engine.state,progress=getattr(engine,"progress",0),total=len(items),candidates=ranked[:TOP],
                elapsed_ms=round((time.perf_counter()-start)*1000,1))
    if not ranked or ranked[0]["similarity"]<.54 or len(raw)>600:
        return items,report
    by_id={r["id"]:r for r in items}
    limit=TOP if len(items)>LIMIT else len(items)
    return [by_id[r["id"]] for r in ranked[:limit]],report


def augment(plan, report, items, target, domain):
    ranked=report.get("candidates",[])
    if plan["selected"] or not ranked or "接近" in plan["notice"]:
        return plan
    first=ranked[0]
    if first["similarity"]<.65 or (len(ranked)>1 and first["score"]-ranked[1]["score"]<.06):
        return plan
    meta=next(row["metadata"] for row in items if row["id"]==first["id"])
    if meta.get("platform","general") not in ("general","",target):
        return plan
    if domain!="auto" and meta.get("domain","general") not in ("general",domain):
        return plan
    if domain=="auto" and plan["domain"]!="general" and meta.get("domain") in ("image","coding","writing","learning") and meta["domain"]!=plan["domain"]:
        return plan
    return dict(plan,selected=[dict(first,reason="BGE-M3")],notice=first["name"]+"（BGE-M3）")
