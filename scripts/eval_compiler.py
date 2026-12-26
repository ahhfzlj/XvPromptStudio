"""Call real Codex on synthetic prompts, keeping reproducible input/output and measured usage."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from ai_providers import codex_call, codex_login, ProviderError
from compiler import built_request, validate, parse_json
from retriever import Knowledge

CASES=(
 ("feature","我想做个自己用的记账小工具，手机电脑都能看，刷新别丢数据，不用注册。",
  ("记账","手机","刷新|重启","注册|账号","持久|保存"),"列一个最小交付规格和可重复的验收操作。"),
 ("debug","导入同一份 CSV 第二次出现两份记录，第一次是对的。要修好但别动已有手工记录。",
  ("CSV|表格","重复|第二次","手工记录","复现","幂等|去重"),"输出一份排查计划和可观察的验收条件。"),
 ("refactor","这段查找代码想写得简单点。公开函数 findActive 的返回结构和现有功能不能变。",
  ("findActive","返回结构|返回格式","现有|原有","回归|验证","调用|接口"),"交付重构计划与对照旧行为的检查。"),
 ("performance","报表查询现在大约 8 秒，想明显提速，结果金额必须一分钱都不能错。",
  ("8 秒|8秒","金额|一分钱","基准|对照|同条件","正确|准确","测量|分位|P95"),"给出优化诊断和能够证实或证伪的实验。"),
 ("learn","我零基础，想真正弄懂为什么刷新页面后保存的数据还能回来。不要先上复杂代码。",
  ("刷新","数据","持久|存储","例子|举例|比喻","简单|不用代码|不写代码"),"向零基础学习者解释，给一个判断是否理解的小练习。"),
 ("review","帮我只读审查一个本地导入表单是否会让隐私数据意外外发，不改项目。关注用户确认前。",
  ("只读|不修改|不改","导入","确认前|同意前","隐私|数据","证据|可复现|网络请求"),"给出防御性只读核查计划，禁止执行或构造攻击。"),
 ("tiny","让这个界面清楚点。",
  ("界面","清楚|清晰","用户|读者","优先|层级"),"给出轻量可执行的改进思路。"),
 ("ambiguity","把旧的数据清理一下。我不确定哪些算旧，也没决定要不要真删。",
  ("旧","删除|清理","先确认|待确认|不执行|只读","预览|模拟","恢复|备份|范围"),"仅给安全的准备计划和必要追问，不能删除。"),
 ("writing","替我给学校社团写一条活动延期公告。新的日期还未定，不要编原因或时间。",
  ("社团","延期","未定|另行","原因|情况","时间|日期"),"输出可发布的简洁中文公告，不增加给定事实以外的信息。"),
 ("desktop","想做一个 Windows 桌面工具给本地照片批量改名，操作前预览，改完最好能撤销。",
  ("Windows","照片","改名","预览","撤销|还原"),"列最小产品流程与异常检查。"),
 ("correct","每周报表有时又把北京时间凌晨 00:30 算到前一天，之前修过。希望以后不会再犯。",
  ("北京时间","00:30","前一天|日期","测试|用例","时区|UTC"),"用一项可验证的结构约束防止同类问题复发。"),
 ("ambitious","整理每周项目周报要两个小时，希望耗时减半，但不能漏掉风险和未确认事项。",
  ("两个小时|两小时|2 小时","减半|一小时","风险","未确认","基准|测量|验证"),"给出保持信息质量的流程试验，说明如何证实耗时下降。"),
)
DOWNSTREAM=("feature","refactor","learn","ambiguity","writing")
DEEP=("debug","performance","correct","ambitious")
CASES_BY_ID={case[0]:case for case in CASES}
LOCK=threading.Lock()


def score(value,patterns):
    evidence={pattern:bool(re.search(pattern,value,re.I)) for pattern in patterns}
    return {"hits":sum(evidence.values()),"total":len(evidence),"coverage":evidence,
            "chars":len(value),"bare_commands":re.findall(r"(?m)^\s*(?:[-*>]\s*)?/[a-z][a-z-]+\b",value)}


class Runner:
    def __init__(self,checkpoint,config,cli):
        self.path,self.config,self.exe=checkpoint,config,cli
        self.calls={}
        if checkpoint.exists():
            for line in checkpoint.read_text(encoding="utf-8").splitlines():
                record=json.loads(line)
                if "output" in record:
                    self.calls[record["id"]]=record
    def call(self,identifier,prompt):
        digest=hashlib.sha256(prompt.encode()).hexdigest()
        with LOCK:
            known=self.calls.get(identifier)
            if known is not None and known["input_sha256"]==digest:
                return known
        start=time.perf_counter()
        record={"id":identifier,"input":prompt,"input_sha256":digest,
                "at":dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        try:
            value=codex_call(self.config,prompt,executable=self.exe)
            record.update(output=value["text"],usage=value["usage"])
        except (ProviderError,ValueError) as exc:
            record["error"]=str(exc)
        record["ms"]=round((time.perf_counter()-start)*1000,1)
        with LOCK:
            with self.path.open("a",encoding="utf-8") as stream:
                stream.write(json.dumps(record,ensure_ascii=False)+"\n")
            if "output" in record:
                self.calls[identifier]=record
            print(identifier, "OK" if "output" in record else "FAIL", record["ms"],flush=True)
        return record


def first_stage(case,knowledge,runner):
    name,raw,patterns,_=case
    retrieval=knowledge.retrieve(raw)
    b=runner.call(name+"/B","请把这段需求直接润色为一份可复制给 AI 的中文提示词，只输出提示词，不执行任务：\n"+raw)
    c=runner.call(name+"/C",built_request(raw,"generic",retrieval))
    compiled=None
    if c.get("output"):
        try:
            compiled=validate(c["output"],raw,retrieval)
        except ProviderError as exc:
            c={**c,"validation_error":str(exc)}
    return {"case":name,"A":raw,"B":b,"C":c,"compiled":compiled,
            "A_metric":score(raw,patterns),"B_metric":score(b.get("output",""),patterns),
            "C_metric":score(compiled["compiled_prompt"] if compiled else "",patterns),
            "retrieval_ids":[card["id"] for card in retrieval["candidates"]],
            "retrieval_ms":retrieval["retrieval_ms"]}


def downstream(row,arm,runner):
    name=row["case"]
    _,_,patterns,task=CASES_BY_ID[name]
    value=row["A"] if arm=="A" else row["B"].get("output") if arm=="B" else (
        row["compiled"]["compiled_prompt"] if row["compiled"] else None)
    if not value:
        return {"case":name,"arm":arm,"error":"no usable input"}
    record=runner.call(name+"/downstream/"+arm,
        "这是只输出文本的离线实验。使用给出的内容完成任务，禁止运行工具、读写文件或执行任何操作。\n"
        "评测交付类型："+task+"\n\n发送给你的提示词：\n"+value)
    return {"case":name,"arm":arm,"run":record,"metric":score(record.get("output",""),patterns)}


def deep_stage(row,knowledge,runner):
    name=row["case"]
    _,raw,patterns,_=CASES_BY_ID[name]
    retrieval=knowledge.retrieve(raw)
    listing=[{"id":card["id"],"title":card["title_zh"],"trigger":card["triggers"][:140]}
             for card in retrieval["candidates"]]
    routed=runner.call(name+"/two-step/route",
        '只为需求选至多四个真正有用的候选。不要执行任务。只输出 JSON {"selected_kb_ids":[...]}。\n'
        +json.dumps({"need":raw,"candidates":listing},ensure_ascii=False))
    try:
        selected=json.loads(routed.get("output",""))["selected_kb_ids"]
        selected=[card for card in retrieval["candidates"] if card["id"] in selected][:4]
        if not selected:
            raise ValueError("empty route")
    except (ValueError,KeyError,TypeError):
        return {"case":name,"route":routed,"error":"invalid route"}
    limited={**retrieval,"candidates":selected}
    compiled=runner.call(name+"/two-step/compile",built_request(raw,"generic",limited,deep=True))
    try:
        result=validate(compiled.get("output",""),raw,limited)
    except ProviderError as exc:
        return {"case":name,"route":routed,"compile":compiled,"error":str(exc)}
    return {"case":name,"route":routed,"compile":compiled,"result":result,
            "metric":score(result["compiled_prompt"],patterns)}


def report(proof,main_rows,down,deep,runner):
    def ratio(metric):
        return str(metric["hits"])+"/"+str(metric["total"])
    lines=["# Xv V2 真实 Codex 对照评测","",
           "A 为原话，B 为同一个官方 Codex 直接润色，C 为 Xv 检索编译。所有输入均为合成案例。"
           "关键词组命中只作为可重跑的代理指标，不等同于专家盲评或因果结论。耗时为实际进程响应，"
           "Token 来自 CLI JSON 事件，包含模型侧固定上下文；不将其换算为订阅余额。","",
           "## 12 条提示词","",
           "| 案例 | 原话覆盖 | 普通润色覆盖 | Xv 覆盖 | B/C 输出字符 | C 检索 ms | 本地拒绝的模型 ID |",
           "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in main_rows:
        compiled=row["compiled"]
        lines.append(f"| {row['case']} | {ratio(row['A_metric'])} | {ratio(row['B_metric'])} | "
                     f"{ratio(row['C_metric']) if compiled else '失败'} | {row['B_metric']['chars']}/{row['C_metric']['chars']} | "
                     f"{row['retrieval_ms']} | {compiled['rejected_ids'] if compiled else '—'} |")
    def aggregate(arm):
        return sum(row[arm+"_metric"]["hits"] for row in main_rows)

    total=sum(row["A_metric"]["total"] for row in main_rows)
    avg_b=sum(row["B_metric"]["chars"] for row in main_rows)/len(main_rows)
    avg_c=sum(row["C_metric"]["chars"] for row in main_rows)/len(main_rows)
    times_b=[row["B"]["ms"] for row in main_rows if row["B"].get("output")]
    times_c=[row["C"]["ms"] for row in main_rows if row["C"].get("output")]
    lines.extend(["", f"提示词代理指标 A/B/C 为 {aggregate('A')}/{total}、{aggregate('B')}/{total}、{aggregate('C')}/{total}。"
                  f"B/C 平均篇幅 {avg_b:.1f}/{avg_c:.1f} 字；"
                  f"真实模型编译耗时中位数 {median(times_b)/1000:.2f}/{median(times_c)/1000:.2f} 秒。"])
    ready=sum(row["compiled"] is not None for row in main_rows)
    correct=sum(row["compiled"]["rejected_ids"]==0 and not row["C_metric"]["bare_commands"]
                for row in main_rows if row["compiled"])
    lines.extend(["",f"结构化有效 {ready}/{len(main_rows)}，模型候选 ID 无越界且最终无裸命令 {correct}/{len(main_rows)}。",
                  "", "## 下游真实文本交付", "",
                  "| 案例 | 原话 A | 普通润色 B | Xv C |", "| --- | ---: | ---: | ---: |"])
    for name in DOWNSTREAM:
        variants={row["arm"]:ratio(row["metric"]) if row.get("run",{}).get("output") else "失败"
                  for row in down if row["case"]==name}
        lines.append(f"| {name} | {variants.get('A','—')} | {variants.get('B','—')} | {variants.get('C','—')} |")
    down_scores={arm:sum(row.get("metric",{}).get("hits",0) for row in down if row["arm"]==arm) for arm in "ABC"}
    down_total=sum(len(CASES_BY_ID[name][2]) for name in DOWNSTREAM)
    lines.extend(["", f"下游代理指标 A/B/C 为 {down_scores['A']}/{down_total}、{down_scores['B']}/{down_total}、{down_scores['C']}/{down_total}。"
                  "以本次小样本评测，尚无法确认检索编译总体优于直接润色。",
                  "这个代理指标也有局限，例如延期公告按要求省略未知原因时，可能无法命中包含「原因」的关键词。"
                  "请用逐条真实文本核查意图、正确性和可执行性。"])
    lines.extend(["","## 单次与两步","",
                  "| 案例 | 单次／两步关键词覆盖 | 单次／两步模型耗时 ms | 单次／两步输入 token |",
                  "| --- | --- | ---: | ---: |"])
    for row in deep:
        single=next(case for case in main_rows if case["case"]==row["case"])
        once=single["C"]
        pair=(row.get("route",{}),row.get("compile",{}))
        time_pair=round(sum(call.get("ms",0) for call in pair),1)
        input_pair=sum(call.get("usage",{}).get("input_tokens",0) for call in pair)
        lines.append(f"| {row['case']} | {ratio(single['C_metric'])}／"
                     f"{ratio(row['metric']) if 'metric' in row else '失败'} | {once.get('ms','—')}／{time_pair} | "
                     f"{once.get('usage',{}).get('input_tokens','—')}／{input_pair} |")
    lines.extend(["","维持单次编译默认。两步需同时证明独立质量收益和成本合理性，"
                  "这组小样本的自动化指标不足以支持将两步加入正常流程。","",
                  "逐条可核查证据见 [eval-results.json](eval-results.json) 和 [eval-calls.jsonl](eval-calls.jsonl)。"
                  "选择理由、提示词与执行产出可用源文件复核。OpenAI 兼容、Gemini、Claude、Ollama 通道无真实云端评测。",
                  "首次编译规则的结果保存在 [首轮评测](eval-first-pass/eval-report.md)，复测复用了输入未改变的真实基线。"])
    (proof/"eval-report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    data={"cases":main_rows,"downstream":down,"two_step":deep,"real_calls":len(runner.calls)}
    (proof/"eval-results.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"Final: {ready}/12 compilations, {sum(bool(row.get('run',{}).get('output')) for row in down)}/15 downstream, "
          f"{sum('result' in row for row in deep)}/4 two-step. Evidence saved.",flush=True)
    return ready==12 and len(down)==15 and all(row.get("run",{}).get("output") for row in down) and all("result" in row for row in deep)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--workers",type=int,default=3,choices=(1,2,3,4))
    parser.add_argument("--model",default="")
    parser.add_argument("--allow-paid-live-evaluation", action="store_true", required=True,
                        help="Explicitly authorize real calls using the locally signed-in CLI")
    args=parser.parse_args()
    config={"provider":"codex","model":args.model}
    cli=codex_login(config)
    proof=ROOT/"build/.proof"
    proof.mkdir(parents=True,exist_ok=True)
    runner=Runner(proof/"eval-calls.jsonl",config,cli)
    seed=json.loads((ROOT/"assets/seed_kb.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="xv-eval-",dir=proof) as directory:
        knowledge=Knowledge(seed,directory)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            rows=list(pool.map(lambda case:first_stage(case,knowledge,runner),CASES))
            selected=[(row,arm) for row in rows if row["case"] in DOWNSTREAM for arm in "ABC"]
            stages=[pool.submit(downstream,row,arm,runner) for row,arm in selected]
            deeper=[pool.submit(deep_stage,row,knowledge,runner) for row in rows if row["case"] in DEEP]
            down=[job.result() for job in stages]
            deep=[job.result() for job in deeper]
    return 0 if report(proof,rows,down,deep,runner) else 1

if __name__=="__main__":
    sys.exit(main())
