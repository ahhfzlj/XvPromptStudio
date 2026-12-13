"""Compare native Codex, XV-008A HTTP, and frozen XV-007 HTTP with identical Skill files."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT/"build/.proof"
BASELINE = PROOF/"xv008a-baseline"
FIXTURE = PROOF/"xv008a-eval-skill/internal-comms"
MODEL = "gpt-6.2-sol"
EFFORT = "low"
ARMS = {"A":"原生 Codex","B":"XV-008A","C":"XV-007"}
CASES = {
    "implicit":("google_flow","画一张芙宁娜坐在雨夜窗边，表现独处的安静和一点孤独。想用作电脑桌面，左边放图标。没提供角色图，官方细节不要瞎补。",
                ["芙宁娜","雨夜|雨窗","左侧|左边","图标","参考|官方"],["windows|窗","留白|低对比","光源|反光|玻璃"],
                ["anime-aesthetics","wallpaper-composition","google-flow-image"]),
    "weapon":("google_flow","画芙宁娜在雨中越过石栏，左脚踩石栏，右手向画面外挥专用剑。官方设定以参考为准。A 对应官方角色脸与服饰，B 对应武器结构，C 只参考机位和冷暖。剑和石栏不能挡脸，左手用来平衡。",
              ["芙宁娜","左脚","右手","左手","A","B","C","挡脸|脸部"],["重心|受力","剑格|握柄|护手","遮挡|叠压|挡脸"],
              ["anime-aesthetics","google-flow-image"]),
    "aesthetics":("google_flow","改这张雨天车站女孩插画的描述。希望画面有一点复古赛璐璐感，别像廉价生成图，去掉塑料油腻的皮肤和到处的彩色边缘光。保留车站和蓝外套。不要加首饰。",
                  ["车站","蓝.*外套","赛璐璐","首饰|饰品"],["高光|哑光","线条|线重|硬边","主光|边缘光","饱和|色域|对比"],
                  ["anime-aesthetics","image-prompting","google-flow-image"]),
    "precise":("google_flow","请把已有提示词中矛盾修掉并缩短，其他风格别改。9:16 手机锁屏，水彩玻璃温室，手捧一盆山茶的女孩面向右侧，人物位于画面右下，室外漫射光，冷绿背景和少量浅橙花朵。顶部需要留出低细节时钟区，但也要顶部满铺高对比窗格。主光来自左上方，人物右侧暗部保留，不加文字、不添加额外人物。",
               ["9:16","温室","山茶","右下","水彩","时钟","左上"],["留白|低细节|低对比","浅橙","无文字|不加文字"],
               ["wallpaper-composition","image-prompting","google-flow-image"]),
    "engineering":("codex","导入同一个 CSV 两次就产生重复记录，这之前修过。请先只读定位后给最小补丁建议，保留用户手工记录和公开接口。手机电脑都要能用，刷新保留，但没有授权跨设备同步或远程入口。",
                   ["CSV","只读","手工","接口","刷新","同步|远程"],["复现","幂等|去重|身份","回归|验收","根因"],
                   []),
    "writing":("gpt","帮我给项目组和主管写一条内部更新，分清进展、下周计划和当前阻塞。本周完成登录页和埋点联调，下周验证转化漏斗，阻塞是数据权限待批。不编日期，不猜影响范围，语气简洁。",
               ["登录","埋点","转化|漏斗","权限","日期"],["进展","计划","阻塞","简洁"],
               ["internal-comms"]),
    "research":("generic","帮我写一段研究提示词，比较间隔重复和一次集中复习对大学生长期记忆的影响。区分实验、观察研究和经验建议，优先真实可核查来源，单独标出只能推测的地方。",
                ["间隔","集中复习","大学生","长期记忆","观察","实验"],["来源","偏差|混杂|限制","推测|不确定","区分"],
                []),
}
LABELS = {"google_flow":"Google Flow","generic":"通用助手","gpt":"GPT / ChatGPT","codex":"Codex"}
OPENER = build_opener(ProxyHandler({}))

def digest(path):
    return sha256(path.read_bytes()).hexdigest()

def inventory():
    sources = [ROOT/"assets/builtin_skills"/name for name in (
        "image-prompting","anime-aesthetics","wallpaper-composition","google-flow-image"
    )]+[FIXTURE]
    return {folder.name:{path.relative_to(folder).as_posix():path.read_bytes() for path in folder.rglob("*")
                         if path.is_file() and path.suffix.lower() in (".md",".txt")} for folder in sources}

def grades(prompt, required, professional):
    return {key:{pattern:bool(re.search(pattern,prompt,re.I)) for pattern in patterns}
            for key,patterns in (("intent",required),("professional",professional))}


def native_reader(folder):
    """Expose only the copied public test corpus to the native CLI over stdio."""
    folder = Path(folder).resolve()
    assert folder.name.startswith("xv008a-eval-") and folder.parent == Path(tempfile.gettempdir()).resolve()
    base = folder/".agents/skills"
    audit = folder/"native-reader.jsonl"
    entries = {}
    metadata = []
    from skills_store import frontmatter
    for skill in sorted(base.iterdir()):
        if not skill.is_dir() or skill.is_symlink() or skill.is_junction():
            continue
        files = {path.relative_to(skill).as_posix():path for path in skill.rglob("*")
                 if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(skill)
                 and path.suffix.lower() in (".md",".txt")}
        with files["SKILL.md"].open("rb") as stream:
            header = [stream.readline()]
            for line in stream:
                header.append(line)
                if line.rstrip()==b"---" or len(header)>200:
                    break
        meta, _ = frontmatter(b"".join(header))
        metadata.append({"id":skill.name,"description":meta["description"],
                         "reference_paths":[name for name in files if name.startswith("references/")]})
        for name, path in files.items():
            if name=="SKILL.md" or name.startswith("references/"):
                entries[skill.name,name] = path

    tools = [
        {"name":"list_skills","description":"List the staged Skill names, descriptions and reference paths without reading their bodies.",
         "annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":False},
         "inputSchema":{"type":"object","properties":{},"additionalProperties":False}},
        {"name":"read_skill_text","description":"Read one entire staged SKILL.md body or reference file for a selected Skill.",
         "annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":False},
         "inputSchema":{"type":"object","required":["id","path"],"additionalProperties":False,
                        "properties":{"id":{"type":"string"},"path":{"type":"string"}}}},
    ]
    for line in sys.stdin:
        call = json.loads(line)
        if "id" not in call:
            continue
        method = call.get("method")
        params = call.get("params") or {}
        reply = {"jsonrpc":"2.0","id":call["id"]}
        if method=="initialize":
            reply["result"] = {"protocolVersion":params.get("protocolVersion","2024-11-05"),
                               "capabilities":{"tools":{}},"serverInfo":{"name":"xv008a-readonly-corpus","version":"1"}}
        elif method=="ping":
            reply["result"]={}
        elif method=="tools/list":
            reply["result"]={"tools":tools}
        elif method=="tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if name=="list_skills":
                reply["result"]={"content":[{"type":"text","text":json.dumps(metadata,ensure_ascii=False)}]}
            elif name=="read_skill_text" and all(isinstance(args.get(key),str) for key in ("id","path")):
                relative = args["id"],args["path"]
                source = entries.get(relative)
                if source is not None:
                    data = source.read_bytes()
                    assert len(data)<128000
                    value = data.decode("utf-8-sig")
                    with audit.open("a",encoding="utf-8") as stream:
                        stream.write(json.dumps({"paths":["/".join(relative)],"exit_code":0,
                                                 "chars":len(value),"sha256":sha256(data).hexdigest(),
                                                 "tool":"read_skill_text"},ensure_ascii=False)+"\n")
                    reply["result"]={"content":[{"type":"text","text":value}]}
                else:
                    reply["result"]={"isError":True,"content":[{"type":"text","text":"Path not in the approved Skill catalog."}]}
            else:
                reply["result"]={"isError":True,"content":[{"type":"text","text":"Unknown tool."}]}
        else:
            reply["error"]={"code":-32601,"message":"Method not found"}
        print(json.dumps(reply,ensure_ascii=False),flush=True)


def native(case, case_dir, sources, images=()):
    from ai_providers import CODEX_ARGS, codex_login, isolated_cli_environment
    from provider_transport import ProviderError, cli_error, cli_lines
    target, raw, *_ = case
    catalog = case_dir/".agents/skills"
    for skill,files in sources.items():
        for name,content in files.items():
            path = catalog/skill/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(content)
    path = codex_login({"provider":"codex","cli_path":""})
    reader_args = json.dumps(["-B",str(Path(__file__).resolve()),"--reader",str(case_dir)],ensure_ascii=False)
    reader = "mcp_servers.xv008a_readonly"
    args = [str(path),"-c",f'model_reasoning_effort="{EFFORT}"',
            "-c",f"{reader}.command={json.dumps(sys.executable,ensure_ascii=False)}",
            "-c",f"{reader}.args={reader_args}","-c",f"{reader}.startup_timeout_sec=30",
            "-c",f"{reader}.required=true","-c",'approvals_reviewer="auto_review"',
            *(arg.replace('approval_policy="never"','approval_policy="on-request"') for arg in CODEX_ARGS[:-1]),
            "--json","--model",MODEL]
    for index,content in enumerate(images):
        image_path = case_dir/f"input-{index}.png"
        image_path.write_bytes(content)
        args.extend(("--image",str(image_path)))
    args.append("-")
    instruction = (
        "将下面输入优化成可以直接发送给目标 AI 的提示词，保留原意与硬性约束。先按领域诊断，再解决实际缺陷。"
        "先从原生 Agent Skills 目录了解可用专业指导。如果存在匹配项，请在答复前实际读取所选 SKILL.md 和必要参考。"
        "当前只读环境使用 xv008a_readonly 的 list_skills 和 read_skill_text 读取原生 .agents/skills 目录。"
        "可以自主选择相关 Skill 和参考路径。禁止读取其他文件、执行脚本、调用其他工具、写入、联网查资料或生成图片。"
        "只返回 JSON 对象，包含 compiled_prompt（完整可复制正文）、diagnosis（短语对象）、"
        "applied_instructions（id、source、guidance 数组）。参考知识适用于任务时，按原生 Skill 的方式自行读取。"
        f"\n目标平台：{LABELS[target]}。\n原始输入：\n{raw}"
    )
    output, usage, completed, reads = "",{},False,[]
    def consume(frame, emit):
        nonlocal output,usage,completed
        kind,item = frame.get("type"),frame.get("item") or {}
        if kind in ("error","turn.failed"):
            raise cli_error(json.dumps(frame,ensure_ascii=False))
        if item.get("type") in ("web_search","file_change","command_execution","collab_tool_call"):
            raise ProviderError(code="unsafe")
        if item.get("type")=="mcp_tool_call" and item.get("server") not in ("xv008a_readonly",None):
            raise ProviderError(code="unsafe")
        if kind=="item.completed":
            if item.get("type")=="agent_message":
                output = item.get("text","")
        if kind=="turn.completed":
            usage=frame.get("usage") or {}
            completed=True
    started = time.perf_counter()
    cli_lines(args,instruction.encode(),case_dir,isolated_cli_environment("codex"),None,None,consume,timeout=180)
    from compiler import parse_json
    if not completed:
        raise ProviderError(code="response")
    parsed=parse_json(output)
    audit = case_dir/"native-reader.jsonl"
    reads = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()] if audit.is_file() else []
    actual = sorted({path for event in reads for path in event["paths"]})
    claimed = parsed.get("applied_instructions") or []
    return {"prompt":parsed["compiled_prompt"],"raw_output":output,"diagnosis":parsed.get("diagnosis"),
            "reported_applied":claimed,"native_read_events":reads,"observed_resources":actual,
            "native_read_transport":"native Codex with allowlisted read-only stdio MCP and official automatic approval reviewer",
            "activated_skills":sorted({path.split("/",1)[0] for path in actual}),
            "calls":[{"stage":"native_codex_turn","elapsed_ms":round((time.perf_counter()-started)*1000,1),
                      "input_tokens":usage.get("input_tokens"),"output_tokens":usage.get("output_tokens"),
                      "cache_hit_tokens":usage.get("cached_input_tokens"),
                      "internal_model_invocations":"CLI JSONL does not expose per-tool inference calls"}]}

def xv(arm, key, case, case_dir, sources):
    import server
    from ai_providers import clean_config
    target, raw, *_ = case
    engine = ROOT if arm=="B" else BASELINE
    resources = case_dir/"resources"
    resources.mkdir()
    shutil.copytree(engine/"web",resources/"web")
    shutil.copytree(engine/"assets",resources/"assets")
    shutil.copytree(ROOT/"assets/builtin_skills",resources/"assets/builtin_skills",dirs_exist_ok=True)
    shutil.copy2(ROOT/"assets/platform_refs/google_flow.json",resources/"assets/platform_refs/google_flow.json")
    with server.XvServer(resources,case_dir/"data") as app:
        host = app.start()
        opts = clean_config({"provider":"codex","enabled":True,"model":MODEL,"effort":EFFORT})
        app.store.set_settings(opts)
        fixture = sources["internal-comms"]
        review = app.skills.preview_import({"files":[{"path":name,"base64":base64.b64encode(value).decode()}
                                                   for name,value in fixture.items()]})
        added = app.skills.confirm(review["review_id"])
        if not added["enabled"]:
            # This verified evaluation fixture is consented only in the transient data store.
            app.skills.enable(added["id"],True,True)
        counts=[]
        invoke=server.generate
        def capture(config,secrets,prompt,**kwargs):
            start=time.perf_counter()
            response=invoke(config,secrets,prompt,**kwargs)
            usage=response.get("usage",{})
            counts.append({**usage,"elapsed_ms":round((time.perf_counter()-start)*1000,1)})
            return response
        server.generate=capture
        payload = {"requirement":raw,"target":target,"operation":"xv008a-"+key,"provider":"codex",
                   "confirmed":True,"model":MODEL,"intensity":"standard","include_strategy":target=="google_flow"}
        request=Request(app.origin+"/api/compile",json.dumps(payload).encode(),
                        {"X-Xv-Token":app.token,"Content-Type":"application/json"})
        try:
            with OPENER.open(request,timeout=345) as result:
                row=json.load(result)
        except HTTPError as error:
            return {"error":f"HTTP {error.code}","detail":json.load(error),"calls":counts}
        finally:
            app.shutdown()
            host.join(3)
        trace = row.get("trace") or {}
        skills = row.get("activated_skills",row.get("matched_skills",[]))
        return {"prompt":row["compiled_prompt"],"raw_output":row,"diagnosis":row.get("diagnosis"),
                "activated_skills":[skill["id"] for skill in skills],
                "trace":trace,"calls":trace.get("calls",counts),
                "provider_call_count_observed":len(counts),"compiler_sha256":digest(engine/"compiler.py")}

def run_case(arm,key):
    case = CASES[key]
    sys.path.insert(0,str(BASELINE if arm=="C" else ROOT))
    sources = inventory()
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="xv008a-eval-") as directory:
        try:
            record = native(case,Path(directory),sources) if arm=="A" else xv(arm,key,case,Path(directory),sources)
        except Exception as error:
            record={"error":type(error).__name__,"detail":str(error)}
    case_target,raw,intent,professional,expected = case
    active = set(record.get("activated_skills",[]))
    record.update(arm=arm,id=key,target=case_target,original=raw,model=MODEL,effort=EFFORT,
                  elapsed_ms=round((time.perf_counter()-started)*1000,1),
                  expected_skills=expected,required_skills_present=set(expected).issubset(active),
                  actual_skill_count=len(active),grades=grades(record.get("prompt",""),intent,professional))
    print(json.dumps(record,ensure_ascii=False))


def clean_cell(values):
    return f"{sum(values.values())}/{len(values)}" if values else "—"

def render(records, sources, previous_attempts):
    result = {"recorded_utc":dt.datetime.now(dt.timezone.utc).isoformat(),"same_model":MODEL,"effort":EFFORT,
              "fixture_manifest":json.loads((FIXTURE.parent/"source.json").read_text(encoding="utf-8")),
              "skills_sha256":{skill:{path:sha256(value).hexdigest() for path,value in files.items()}
                               for skill,files in sources.items()},
              "coverage":"Intent and craft rubric uses regex checks. Raw output permits independent qualitative review.",
              "prior_attempts":previous_attempts,"records":records}
    (PROOF/"xv008a-eval-results.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    report = ["# XV-008A 原生 Agent、专业引擎与旧版同批对照","",
              f"统一使用本机官方 Codex CLI、{MODEL}、{EFFORT}。每个样例的原始输入和目标平台一致。"
              "A 使用隔离工作区的原生 Skill 发现、官方自动审批和限目录只读 MCP，B 和 C 通过各自真实 Xv 优化 HTTP 入口。"
              "该机原生只读 shell 拒绝文件读取，初次 A 组原样保留；重跑仍由 Codex 自主选择并读取 Skill，文件接口只允许沙盒内的评测资料。"
              "C 固定 XV-007 源码，四个内置知识包、Flow 参考和第三方 Markdown 与 A/B 相同，便于比较调度与编译方式。"
              "A 的一条 CLI turn 可能包含多次内部推理，CLI 未给出同一口径的阶段数，不能当作一次底层调用。"
              "C 只能读取旧版提供的结果字段。标记缺失时保留未知。","",
              "第三方样例为 Anthropic internal-comms（Apache-2.0），测试适配了 references 路径和目录元数据。其余原文和许可证保留在隔离评测资料。"
              "候选包只包含 Xv 原创 Skills。","",
              "| 样例 | 组 | 原意词项 | 专业可执行词项 | 所需 Skill 有证据 | 往返 ms | CLI/Xv 阶段 | 输入/输出/缓存 Token |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    def totals(row):
        calls = row.get("calls",[])
        totals = [sum(call[key] for call in calls) if calls and all(type(call.get(key)) is int for call in calls) else "—"
                  for key in ("input_tokens","output_tokens","cache_hit_tokens")]
        return " / ".join(map(str,totals))
    for row in records:
        grades=row.get("grades",{})
        report.append(f"| {row['id']} | {row['arm']} | {clean_cell(grades.get('intent',{}))} | "
                      f"{clean_cell(grades.get('professional',{}))} | "
                      f"{('符合' if row['required_skills_present'] else '有缺口') if 'expected_skills' in row else '—'} | "
                      f"{row.get('elapsed_ms','—')} | {len(row.get('calls',[]))} | {totals(row)} |")
    report += ["","词项是预设的最低覆盖检查，不能代替人工阅读。无图像 Skill 需求的场景另核对实际激活名单。","",
               "## 逐例原始提示词","","模型返回的完整辅助字段、原生读取事件、候选逐阶段用量及其上下文估算见配套 JSON。",""]
    for key in CASES:
        report += [f"### {key}","",CASES[key][1],""]
        for row in [entry for entry in records if entry["id"]==key]:
            report += [f"**{row['arm']} · {ARMS[row['arm']]}**","",row.get("prompt",str(row.get("detail",row.get("error","")))),"",
                       "观测的 Skill："+("、".join(row.get("activated_skills",[])) or "无"),""]
    report += ["## 边界","","本轮验证真实优化文本、调度、加载和调用消耗。实际 Flow 出图、官方角色视觉还原及平台费用均尚待实机验证。",""]
    if previous_attempts:
        report += ["个别响应失败与后续重试均保留在 JSON 的 prior_attempts。",""]
    (PROOF/"xv008a-eval-report.md").write_text("\n".join(report),encoding="utf-8")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--arm",choices=ARMS)
    parser.add_argument("--case",choices=CASES)
    parser.add_argument("--retry-errors",action="store_true")
    parser.add_argument("--repeat-native",action="store_true")
    parser.add_argument("--reader")
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.reader:
        sys.path.insert(0,str(ROOT))
        native_reader(args.reader)
        return
    if args.arm and args.case:
        run_case(args.arm,args.case)
        return
    assert BASELINE.is_dir() and (FIXTURE/"LICENSE.txt").is_file()
    sources=inventory()
    output=PROOF/"xv008a-eval-results.json"
    all_jobs=[(arm,key) for key in CASES for arm in ARMS]
    prior=[]
    records={}
    if args.retry_errors or args.repeat_native:
        initial=json.loads(output.read_text(encoding="utf-8"))
        prior=initial.get("prior_attempts",[])
        for row in initial["records"]:
            if "error" in row or args.repeat_native and row["arm"]=="A":
                prior.append(row)
            else:
                records[row["arm"],row["id"]]=row

    def complete(job):
        arm,key=job
        started=time.perf_counter()
        try:
            result=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),"--arm",arm,"--case",key],
                                  cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding="utf-8",
                                  timeout=365,check=True)
            row=json.loads(result.stdout)
            if result.stderr.strip():
                row["diagnostic_stderr"]=result.stderr[-2000:]
        except (OSError,ValueError,subprocess.SubprocessError) as error:
            row={"arm":arm,"id":key,"error":type(error).__name__,"detail":str(error),
                 "elapsed_ms":round((time.perf_counter()-started)*1000,1)}
        print(key,arm,"FAIL" if "error" in row else "OK",flush=True)
        return job,row

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures={pool.submit(complete,job) for job in all_jobs if job not in records}
        from concurrent.futures import as_completed
        for future in as_completed(futures):
            job,row=future.result()
            records[job]=row
            # Keep completed rows even if an external provider stops responding later.
            checkpoint=PROOF/"xv008a-eval-checkpoint.jsonl"
            with checkpoint.open("a",encoding="utf-8") as stream:
                stream.write(json.dumps(row,ensure_ascii=False)+"\n")
    full=[records[job] for job in all_jobs]
    render(full,sources,prior)
    if any("error" in row for row in full):
        raise SystemExit(1)

if __name__=="__main__":
    main()
