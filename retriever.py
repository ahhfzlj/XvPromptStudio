"""Small interoperable local FTS5 index for knowledge and skill routing."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
from time import perf_counter
from urllib.parse import urlsplit
from verified_pack import canonical_pstack_ids, upstream_rows

DEBUG_CUES = ("排查","报错","崩溃","失败","复现","出错","修好","重复记录","debug","bug")
REPEAT_CUES = ("总忘","又犯","又出错","反复","每次","总把","之前修过")
PROFILES = (
    (DEBUG_CUES, "根因 复现 regression root cause error"),
    (("重构","改坏","兼容","老功能","旧接口","refactor"), "影响面 blast-radius regression 保持不变"),
    (("更快","很慢","耗时","瓶颈","提速","性能","优化流程","一半"), "性能 基准 benchmark first principles 数量级 delusional"),
    (("新手","零基础","概念","讲懂","学习","比喻","解释"), "新手 teach terminology reframe"),
    (("文案","公告","文章","邮件","写作","简洁","精简"), "writing concise reader unslop 清晰"),
    (("审查","只读","查漏","评估","防止","验证"), "interrogate review evidence 证据 验收"),
    (("网页","工具","软件","做一个","开发","程序","应用"), "experience prove-it-works workflow deliverable"),
    (REPEAT_CUES, "correct regressions 约束 结构 防复发"),
)
FALLBACK = ("sharpen","in-your-own-words","reframe","prove","experience","premise",
            "poteto-mode","teach","blast-radius","correct","interrogate")
WORDS = re.compile(r"[a-z0-9][a-z0-9_-]{1,45}|[\u3400-\u9fff]+",re.I)
VALID_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")


def terms(value):
    for match in WORDS.finditer(value.casefold()):
        word = match.group()
        if "\u3400" <= word[0] <= "\u9fff":
            yield from (word[i:i+2] for i in range(len(word)-1))
        else:
            yield word


def complexity(value):
    if len(value)>500 or re.search(r"删除|不可逆|发布|迁移|权限|安全|并发|性能|数量级",value):
        return "deep"
    return "light" if len(value)<40 and not re.search(r"并且|不能|不要|以及|同时",value) else "standard"


class Knowledge:
    def __init__(self,seed,directory):
        self.seed = seed
        self.path = Path(directory)/"knowledge-imports.sqlite3"
        self.lock = threading.RLock()
        self.db = sqlite3.connect(":memory:",check_same_thread=False)
        self.db.execute("CREATE VIRTUAL TABLE snippets USING fts5(id UNINDEXED, title, tags, method, tokenize='unicode61')")
        self.refresh()

    @staticmethod
    def routable(row):
        return (row["source_type"]=="primary_pstack" and row.get("routing",True)) or (
            row["source_type"]=="secondary_interpretation" and row.get("routing") is True)

    def refresh(self):
        with self.lock:
            cards = {row["id"]:row for row in self.seed["entries"]}
            if self.path.is_file():
                with closing(sqlite3.connect(self.path)) as db:
                    rows = db.execute("SELECT value FROM cards").fetchall()
                for (raw,) in rows:
                    row = json.loads(raw)
                    if row["source_type"]=="primary_pstack" or row["id"] not in cards:
                        cards[row["id"]]=row
            self.cards = cards
            self.canonical = canonical_pstack_ids(cards.values())
            self.db.execute("DELETE FROM snippets")
            self.db.executemany("INSERT INTO snippets VALUES(?,?,?,?)",[
                (r["id"]," ".join(terms(r["title_zh"]+" "+r.get("title_en",""))),
                 " ".join(terms(r.get("triggers","")))," ".join(terms(" ".join(r.get(field,"") for field in (
                    "core_mechanism","why_it_works","when_to_use","example_text","anti_pattern","keywords","zh_summary","verbatim_en")))))
                for r in cards.values() if r["source_type"]!="imported_unverified"])
            self.db.commit()

    def page(self,query="",category="",offset=0,limit=30):
        tokens = query.strip().casefold().split()
        with self.lock:
            cards = list(self.cards.values())
        chosen = []
        for row in cards:
            if category and row["category"]!=category:
                continue
            haystack = " ".join((row["title_zh"],row.get("title_en",""),row.get("triggers",""),row["id"],row["zh_summary"])).casefold()
            if all(token in haystack for token in tokens):
                chosen.append(row)
        return {"entries":chosen[offset:offset+limit],"total":len(chosen),"more":offset+limit<len(chosen)}

    def get(self,card_id):
        with self.lock:
            return self.cards.get(card_id) if isinstance(card_id,str) else None

    def search(self,query,category="",limit=6):
        words = list(dict.fromkeys(terms(query)))[:48]
        with self.lock:
            ranked = [query] if query in self.cards else []
            if words:
                match = " OR ".join('"'+word+'"' for word in words)
                ranked.extend(row[0] for row in self.db.execute(
                    "SELECT id FROM snippets WHERE snippets MATCH ? ORDER BY bm25(snippets,0,5,4,1)",(match,)))
            hits = []
            for key in dict.fromkeys(ranked):
                card = self.cards[key]
                if card["source_type"]=="imported_unverified" or category and category!=card["category"]:
                    continue
                hits.append({"card_id":key,"title":card["title_zh"],"category":card["category"],
                             "use":card.get("when_to_use") or card["zh_summary"][:150]})
                if len(hits)>=limit:
                    break
            return hits

    def retrieve(self,raw,instruction="",previous=(),*,domain="general",engineering=True):
        started = perf_counter()
        value = raw+"\n"+instruction
        folded = value.casefold()
        expanded = " ".join(extra for phrases,extra in PROFILES if any(cue in folded for cue in phrases))
        matched = [card_id for cues,card_id in ((DEBUG_CUES,"principle-fix-root-causes"),(REPEAT_CUES,"correct"))
                   if any(cue in folded for cue in cues)]
        words = list(dict.fromkeys(terms(expanded+" "+value)))[:90]
        mode = complexity(value)
        limit = {"light":8,"standard":10,"deep":12}[mode]
        with self.lock:
            found = []
            if words:
                query = " OR ".join('"'+word+'"' for word in words)
                found = [row[0] for row in self.db.execute(
                    "SELECT id FROM snippets WHERE snippets MATCH ? ORDER BY bm25(snippets,0,3,5,1) LIMIT 30",(query,))]
            ids = dict.fromkeys(self.canonical.get(item,item)
                                for item in (*matched,*found[:limit-2-len(matched)],*previous[:2],*FALLBACK,*found)
                                if isinstance(item,str))
            if not engineering:
                ids = dict.fromkeys((*found,*previous[:2],*self.cards))
            chosen = [self.cards[i] for i in ids if i in self.cards and self.routable(self.cards[i])][:limit]
        return {"candidates":chosen,"complexity":mode,"retrieval_ms":round((perf_counter()-started)*1000,3)}

    def import_pack(self,pack,verify=False):
        if not isinstance(pack,dict) or pack.get("schema")!=2 or not isinstance(pack.get("entries"),list) or len(pack["entries"])>1500:
            raise ValueError("请选择 Xv V2 格式的知识包。")
        checked = []
        for row in pack["entries"]:
            if not isinstance(row,dict) or not isinstance(row.get("id"),str) or not VALID_ID.fullmatch(row["id"]):
                raise ValueError("知识包的条目编号无效。")
            keys=("title_en","title_zh","category","kind","triggers","core_mechanism","verbatim_en","source_url","verified_at","sha256")
            if any(not isinstance(row.get(key),str) or len(row[key])>200000 for key in keys):
                raise ValueError("知识包的条目格式有误。")
            link=urlsplit(row["source_url"])
            if link.scheme!="https" or link.hostname not in ("github.com","poteto.fyi") or link.username or link.password or not re.fullmatch(r"[a-f0-9]{64}",row["sha256"]):
                raise ValueError("知识包的来源地址或校验值无效。")
            if row["verbatim_en"] and sha256(row["verbatim_en"].encode()).hexdigest()!=row["sha256"]:
                raise ValueError("知识包中的文本校验失败。")
            cleaned={key:row[key] for key in keys}
            cleaned.update(id=row["id"],verbatim_en="",source_type="imported_unverified",
                           zh_summary=row["core_mechanism"],keywords=row["triggers"],
                           why_it_works="",when_to_use="",example_text="",anti_pattern="")
            checked.append((cleaned["id"],json.dumps(cleaned,ensure_ascii=False)))
        with self.lock:
            current=dict(self.cards)
        verified=upstream_rows(pack,current) if verify else {}
        with self.lock,closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,value TEXT NOT NULL)")
            db.executemany("INSERT INTO cards VALUES (?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                           [(cid,value) for cid,value in checked if cid not in verified and (
                            cid not in self.cards or self.cards[cid]["source_type"]=="imported_unverified")])
            db.executemany("INSERT INTO cards VALUES (?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                           [(key,json.dumps(row,ensure_ascii=False)) for key,row in verified.items()])
            db.commit()
            added=db.total_changes
            self.refresh()
        return added
