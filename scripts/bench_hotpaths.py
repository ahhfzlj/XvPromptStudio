"""Reproducible local hot-path benchmark for XvPromptStudio (median and P95 in microseconds)."""
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler import bridge
from db import Store
from optimizer_context import FlowReference
from retriever import Knowledge
from skills_store import SkillsStore

SEED = json.loads((ROOT / "assets/seed_kb.json").read_text(encoding="utf-8"))


def measure(label, fn, *, warmup=3, runs=80):
    for _ in range(warmup):
        fn()
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1_000_000)
    samples.sort()
    med = statistics.median(samples)
    p95 = samples[int(len(samples) * 0.95)]
    print(f"{label:32s}  median={med:9.1f} us  p95={p95:9.1f} us")
    return {"median_us": round(med, 2), "p95_us": round(p95, 2)}


def main():
    results = {}
    with tempfile.TemporaryDirectory(prefix="xv-bench-") as td:
        results["knowledge_init"] = measure("Knowledge(SEED) init", lambda: Knowledge(SEED, td).db.close(), warmup=1, runs=10)
        kb = Knowledge(SEED, td)
        store = Store(td)
        skills = SkillsStore(ROOT, td)
        flow = FlowReference(ROOT, td)
        try:
            for i in range(200):
                store.save({"kind": "favorite", "title": f"提示词标题 {i}", "body": f"正文内容 持久化 验收 {i}"})
            results["kb_retrieve"] = measure("Knowledge.retrieve", lambda: kb.retrieve("做一个本地记账工具，刷新别丢数据"))
            results["kb_page"] = measure("Knowledge.page", lambda: kb.page("持久化", "", 0))
            results["store_list_all"] = measure("Store.list (200 rows, no query)", lambda: store.list("favorite", "", 0))
            results["store_list_query"] = measure("Store.list (200 rows, query)", lambda: store.list("favorite", "持久化", 0))
            results["skills_list"] = measure("SkillsStore.list", lambda: skills.list())
            results["flow_read"] = measure("FlowReference.read", lambda: flow.read())
            results["compiler_bridge"] = measure("compiler.bridge", lambda: bridge(kb, "做一个本地记账工具，刷新别丢数据", "generic", skills=skills, flow=flow))
        finally:
            kb.db.close()
            for obj in (store, skills):
                if hasattr(obj, "close"):
                    obj.close()
    print("\nJSON:", json.dumps(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
