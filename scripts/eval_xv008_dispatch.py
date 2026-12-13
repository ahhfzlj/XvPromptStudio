"""Run XV-008-Dispatch causal, positive, negative and independent native comparisons."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT/"build/.proof"
BASE = PROOF/"xv008-dispatch-baseline"
CHECKPOINT = PROOF/"xv008-dispatch-eval-checkpoint.jsonl"
MODEL = "gpt-6.2-sol"
EFFORT = "low"
ANIME = "anime-aesthetics"
FLOW = "google-flow-image"
IMAGE = "image-prompting"
WALL = "wallpaper-composition"
IMAGE_SKILLS = {ANIME,FLOW,IMAGE,WALL}
CASES = {
    "01":("google_flow","画一张芙宁娜坐在雨夜窗边的电脑壁纸，要有孤独感。","deep",
          (ANIME,WALL,FLOW),(),("芙宁娜","雨夜","窗","孤独|独处","壁纸|桌面","留白|低对比")),
    "02":("google_flow","莱万汀拔刀前的瞬间，保持游戏原作风格。","standard",
          (ANIME,FLOW),(),("莱万汀","拔刀","原作|游戏","握柄|刀鞘|持刀","重心|姿态|手")),
    "03":("google_flow","昔涟站在星空下回头看向镜头。","standard",
          (ANIME,FLOW),(),("昔涟","星空|星光","回头","镜头","肩|姿态|眼神")),
    "04":("google_flow","让这张图更有手绘质感。","standard",
          (IMAGE,FLOW),(),("手绘","笔触|线条","保留","材质|纹理")),
    "05":("generic","这段程序一运行就闪退，帮我找到原因。","standard",
          (),tuple(sorted(IMAGE_SKILLS)),("闪退|退出","复现","日志|错误|堆栈","根因|原因")),
    "06":("generic","我希望 Gemini 指挥 Codex 完成整个项目。","standard",
          (),tuple(sorted(IMAGE_SKILLS)),("Gemini","Codex","验收|验证","拆分|任务","范围|权限|授权")),
    "07":("generic","这篇文章读起来太机械，帮我改善。","standard",
          (),tuple(sorted(IMAGE_SKILLS)),("文章|原文","语气|句式","保留","套话|重复|冗余")),
    "08":("google_flow","拍一张清晨薄雾中的阿尔卑斯山实景风光照片，自然光写实摄影。","standard",
          (IMAGE,FLOW),(ANIME,),("清晨","薄雾|雾","阿尔卑斯山","自然光|漫射","写实|实景")),
    "09":("google_flow","一款磨砂玻璃香水瓶的商业棚拍产品摄影，纯白背景，柔和侧光。","standard",
          (IMAGE,FLOW),(ANIME,),("磨砂","香水瓶","纯白","侧光","边缘|轮廓|透光")),
    "10":("google_flow","纪实街头摄影，雨后东京十字路口行人撑伞的真实抓拍，35mm 胶片质感。","standard",
          (IMAGE,FLOW),(ANIME,),("东京","十字路口","伞","35\\s*mm","纪实|抓拍","胶片")),
}
ALL = [("before","01",True),("before","01",False)] + [("after",key,True) for key in CASES] + [
       ("after","01",False)] + [("native",key,True) for key in ("01","03","05","08")]
OPEN = build_opener(ProxyHandler({}))

def sha(path):
    return sha256(path.read_bytes()).hexdigest()

def catalog(payload):
    value = payload.get("catalog")
    if not value:
        return []
    raw = value.removeprefix("<available_skills>\n").removesuffix("\n</available_skills>")
    return json.loads(unescape(raw))

def request(app, route, payload):
    headers = {"Content-Type":"application/json","X-Xv-Token":app.token}
    try:
        with OPEN.open(Request(app.origin+route, json.dumps(payload).encode(),headers),timeout=350) as stream:
            return json.load(stream)
    except HTTPError as error:
        return {"http_status":error.code,**json.load(error)}

def process_local(arm,key,low,directory):
    baseline=arm=="before"
    root=BASE if baseline else ROOT
    sys.path.insert(0,str(root))
    import server
    from ai_providers import clean_config
    target,raw,intensity,*_ = CASES[key]
    calls = []
    source_generate=server.generate
    def measured(config, vault, prompt, **kwargs):
        system, data = prompt.split("\n\n",1)
        material = json.loads(data)
        call = {"stage":material["phase"],"context":material,"system":system}
        call["discoverable"] = [{"id":item["id"],"name":item["name"]} for item in catalog(material)]
        started=perf_counter()
        try:
            response=source_generate(config,vault,prompt,**kwargs)
            call.update(raw_output=response["text"],usage=response.get("usage",{}))
            return response
        except Exception as error:
            call["error"]=str(error)
            raise
        finally:
            call["elapsed_ms"]=round((perf_counter()-started)*1000,1)
            calls.append(call)
    server.generate=measured
    with server.XvServer(root,directory/"data") as app:
        app.store.set_settings(clean_config({"provider":"codex","enabled":True,"model":MODEL,"effort":EFFORT}))
        host=app.start()
        payload={"requirement":raw,"target":target,"domain":"auto","intensity":intensity,
                 "auto_match_skills":True,"preserve_intent":True,"low_cost_first":low,
                 "include_strategy":False}
        metadata=app.skills.list()
        try:
            preview=request(app,"/api/skills/preview",payload)
            response=request(app,"/api/compile",{**payload,"provider":"codex","model":MODEL,
                             "operation":f"dispatch-{key}","confirmed":True})
        finally:
            app.shutdown()
            host.join(3)
    record={"api_preview":preview,"calls":calls,"clauses":{"include_strategy":False},
             "compiler_sha256":sha(root/"compiler.py")}
    if "compiled_prompt" not in response:
        return {**record,"error":response}
    trace=response["trace"]["skills_trace"]
    if baseline:
        seen = {}
        for call in calls:
            for item in call["discoverable"]:
                seen[item["id"]]=item
        first_read = {}
        for call in calls:
            for item in call["context"].get("skill_resources",[]):
                first_read.setdefault(item["id"],call["stage"])
        selected = [{**value,"stage":("optimization_followup" if first_read.get(value["id"])=="resource_refinement"
                                     else "semantic_routing")} for value in trace["activated"]]
        active = {value["id"] for value in selected}
        seven = {
            "installed":[{"id":x["id"],"name":x["name"],"enabled":x["enabled"],"risk":x["safety"]["risk"]} for x in metadata],
            "enabled":[{"id":x["id"],"name":x["name"]} for x in metadata if x["enabled"]],
            "preselected":trace["preselected"],"discoverable":list(seen.values()),"selected":selected,
            "excluded":[{**item,"reason":None} for item in seen.values() if item["id"] not in active],
            "loaded_instructions":[item for item in trace["loaded_files"] if item["path"]=="SKILL.md"],
            "loaded_references":[item for item in trace["loaded_files"] if item["path"]!="SKILL.md"],
            "trace_provenance":"Store snapshot + actual outbound catalog + XV-008A trace; legacy exclusions not recorded."
        }
    else:
        seven = trace
    return {**record,"raw_result":response,"prompt":response["compiled_prompt"],"skills_trace":seven,
            "activated_ids":[item["id"] for item in seven["selected"]]}

def native(key,directory):
    from eval_xv008a import native as run_native
    sys.path.insert(0,str(ROOT))
    sources = {folder.name:{path.relative_to(folder).as_posix():path.read_bytes() for path in folder.rglob("*")
               if path.is_file() and path.suffix.lower() in (".md",".txt")}
               for folder in sorted((ROOT/"assets/builtin_skills").iterdir()) if folder.is_dir()}
    row=run_native(CASES[key],directory,sources)
    row["activated_ids"]=row.get("activated_skills",[])
    return row

def worker(arm,key,low):
    started=perf_counter()
    with TemporaryDirectory(prefix="xv008a-eval-") as directory:
        try:
            row=native(key,Path(directory)) if arm=="native" else process_local(arm,key,low,Path(directory))
        except Exception as error:
            row={"error":str(error),"error_type":type(error).__name__}
    target,raw,intensity,want,avoid,criteria=CASES[key]
    actual=set(row.get("activated_ids",[]))
    row.update(arm=arm,case=key,low_cost_first=low,target=target,original=raw,intensity=intensity,
               model=MODEL,elapsed_ms=round((perf_counter()-started)*1000,1),
               required_missing=sorted(set(want)-actual),forbidden_selected=sorted(set(avoid)&actual),
               rubric={pattern:bool(re.search(pattern,row.get("prompt",""),re.I)) for pattern in criteria})
    print(json.dumps(row,ensure_ascii=False))


def summarize(ordered, partial):
    model = {"model":MODEL,"reasoning_effort":EFFORT,"partial":partial,"model_outputs":ordered,
             "baseline_observation":"The old trace did not provide exclusion reasons. Baseline reconstructs only store snapshots and outbound catalogs.",
             "native_observation":"Native Codex uses the official review channel and the same staged SKILL.md files. CLI internal inference count is unavailable."}
    name="xv008-dispatch-baseline-results.json" if partial else "xv008-dispatch-eval-results.json"
    (PROOF/name).write_text(json.dumps(model,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    if partial:
        return
    report=["# XV-008-Dispatch 真实回归与原生对照","",
            f"同一模型 {MODEL}，推理强度 {EFFORT}。复现固定自动领域、Flow、深度、自动匹配和保留意图，分别打开与关闭低消耗。"
            "Flow 策略建议按界面默认关闭。早期启用策略建议的结果单独保留。"
            "旧组经冻结的 XV-008A HTTP 入口。候选经新 HTTP 入口。原生组由官方审批器审核，使用相同内置 Skill 的限目录只读接口。"
            "原生 CLI 的单个 turn 可能包含内部推理与读取，JSONL 未披露逐次模型请求。","",
            "| 组 | 样例 | 低消耗 | 检查词项 | 实选 Skills | 缺失 | 误触 | 次数 | 输入 / 输出 / 缓存 | 往返 ms |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in ordered:
        checks = row.get("rubric",{})
        calls = row.get("calls",[])
        def total(key):
            values=[item.get("usage",item).get(key) for item in calls]
            return sum(values) if values and all(type(value) is int for value in values) else "—"
        report.append(f"| {row['arm']} | {row['case']} | {'开' if row['low_cost_first'] else '关'} | "
                      f"{sum(checks.values())}/{len(checks)} | {', '.join(row.get('activated_ids',[])) or '—'} | "
                      f"{', '.join(row.get('required_missing',[])) or '—'} | {', '.join(row.get('forbidden_selected',[])) or '—'} | "
                      f"{len(calls)} | {total('input_tokens')} / {total('output_tokens')} / {total('cache_hit_tokens')} | "
                      f"{row.get('elapsed_ms','—')} |")
    report += ["","## 原始提示词与实际上下文","",
               "缺失和误触依据预设 Skill 清单。词项检查是最低覆盖，不代替人工阅读。"
               "旧版本缺少排除原因字段。用实际目录和出站请求复原可观测状态，排除理由保留空值。",""]
    for row in ordered:
        report += [f"### {row['arm']} {row['case']} · 低消耗 {'开' if row['low_cost_first'] else '关'}","",
                   row.get("original",""),"",row.get("prompt",str(row.get("error"))),""]
        if "skills_trace" in row:
            trace=row["skills_trace"]
            pre=", ".join(value["id"] for value in trace["preselected"]) or "无"
            discoverable=", ".join(value["id"] for value in trace["discoverable"]) or "无"
            refs=", ".join(value["skill"]+"/"+value["path"] for value in trace["loaded_references"] if value["complete"]) or "无"
            report += [f"辅助预选 {pre}。模型可见 {discoverable}。实际参考 {refs}。",""]
            for value in trace["excluded"]:
                report.append(f"- {value['id']} · {value['reason'] or '旧版本未记录排除理由'}")
            report.append("")
        if row.get("observed_resources"):
            report.extend(["原生实际读取 "+"、".join(row["observed_resources"])+"。",""])
    report += ["实测覆盖文本质量与读取链路。Flow 实际出图、角色的视觉还原与平台消费未测试。",""]
    (PROOF/"xv008-dispatch-eval-report.md").write_text("\n".join(report),encoding="utf-8")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--worker",nargs=3)
    parser.add_argument("--baseline-only",action="store_true")
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.worker:
        arm,key,low=args.worker
        worker(arm,key,low=="true")
        return
    selected=[job for job in ALL if not args.baseline_only or job[0]=="before"]
    finished={}
    if CHECKPOINT.is_file():
        for line in CHECKPOINT.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            job=(row["arm"],row["case"],row["low_cost_first"])
            version = BASE if job[0]=="before" else ROOT
            if job in selected and "error" not in row and (job[0]=="native" or
                    row.get("clauses")=={"include_strategy":False} and row["compiler_sha256"]==sha(version/"compiler.py")):
                finished[job]=row

    def run(job):
        arm,key,low=job
        executable = [sys.executable,"-B",str(Path(__file__).resolve()),"--worker",arm,key,str(low).lower()]
        try:
            proc=subprocess.run(executable,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding="utf-8",
                                timeout=380,check=True)
            row=json.loads(proc.stdout)
            if proc.stderr:
                row["diagnostic_stderr"]=proc.stderr[-1500:]
        except (ValueError,OSError,subprocess.SubprocessError) as error:
            row={"arm":arm,"case":key,"low_cost_first":low,"error":str(error),"model":MODEL}
        return job,row

    with ThreadPoolExecutor(max_workers=3) as group:
        pending=[group.submit(run,job) for job in selected if job not in finished]
        for task in as_completed(pending):
            job,row=task.result()
            finished[job]=row
            with CHECKPOINT.open("a",encoding="utf-8") as stream:
                stream.write(json.dumps(row,ensure_ascii=False)+"\n")
            print(*job,"ERROR" if "error" in row else "OK",flush=True)
    rows=[finished[job] for job in selected]
    summarize(rows,args.baseline_only)
    if any("error" in row for row in rows):
        raise SystemExit(1)

if __name__=="__main__":
    main()
