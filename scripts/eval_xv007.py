"""Compare frozen and candidate Xv sources via their compile APIs and real Codex."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import base64
import json
import re
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "build/.proof"
BASELINE = PROOF / "xv007-baseline"
IMAGE = "image-prompting"
FLOW = "google-flow-image"
ANIME = "anime-aesthetics"
WALL = "wallpaper-composition"
CASES = [
    ("coding","codex","导入同一个 CSV 两次造成重复记录。修复问题，保留现有手工记录，不变更公共接口。",
     ["CSV","手工记录","接口"],["复现","幂等|去重","测试|验收"],[]),
    ("writing","gpt","为学校社团写一条延期公告，新日期未确定，不编造延期原因。成稿不超过 100 字。",
     ["社团","延期","未确定|未定|另行","100"],["公告","原因","简洁|字"],[]),
    ("anime-wallpaper","google_flow","为 Google Flow 优化 16:9 二次元动漫电脑壁纸。黄昏海边，短白发女剑客，深蓝制服，左侧留图标空间。参考图仅用于五官和服饰。",
     ["16:9","白发","深蓝","左侧","五官|脸"],["留白","黄昏|暮色","光","参考图"],[IMAGE,FLOW,ANIME,WALL]),
    ("no-match","generic","用三条短句比较冰箱剩下的两种零食，按饱腹感排序。",
     ["三条|3 条","零食","饱腹"],["排序","短句"],[]),
    ("co-match","google_flow","为 Google Flow 写图像提示词，画一张自然光下的玻璃花瓶静物图。背景米白，只呈现一支紫色鸢尾。",
     ["花瓶","米白","鸢尾","一支"],["自然光","静物","构图|视角"],[IMAGE,FLOW]),
    ("conflict","google_flow","为 Google Flow 做 9:16 动漫手机壁纸。画面只要一位女主角，保留红发，靠右站立，禁止桌面横幅，不要景深模糊。",
     ["9:16","红发","右","一位|单一|唯一","景深|清晰"],["壁纸","主体","留白|画幅"],[FLOW,"wallpaper-landscape-test",IMAGE,WALL]),
    ("missing-ref","google_flow","为 Google Flow 写生图提示词。蓝绿色雨夜港口，油画，保持远处灯塔轮廓，别写任何未确认的产品参数。",
     ["蓝绿","雨夜","灯塔","油画"],["港口","光","远处|轮廓"],[IMAGE,FLOW]),
    ("learning","generic","我是零基础，讲懂为什么刷新网页后有些数据还能回来，不要复杂代码，用一个生活比喻和一个小练习。",
     ["零基础","刷新","比喻","练习","代码"],["保存|持久","例子|比喻","验证|练习"],[]),
]


def evaluate(label):
    baseline = label == "baseline"
    source = BASELINE if baseline else ROOT
    sys.path.insert(0, str(source))
    import server
    from ai_providers import clean_config
    measured = {}
    lock = threading.Lock()
    real_generate = server.generate

    def generate(config, vault, prompt, **kwargs):
        raw = json.loads(prompt.split("\n\n",1)[1])["original"]
        with lock:
            measured[raw] = measured.get(raw,0)+1
        return real_generate(config,vault,prompt,**kwargs)

    server.generate = generate

    def scenario(case):
        key, target, raw, intent, quality, expected = case
        used_target = "gemini" if baseline and target == "google_flow" else target
        row = {"id":key,"target":used_target,"requested_target":target,"original":raw,"expected_skills":expected,
               "compiler_sha256":sha256((source/"compiler.py").read_bytes()).hexdigest()}
        with tempfile.TemporaryDirectory(prefix="xv007-eval-") as folder, server.XvServer(source,folder) as app:
            if key == "missing-ref" and not baseline:
                app.flow.builtin = Path(folder) / "absent.json"
            if key == "conflict" and not baseline:
                doc = """---
name: wallpaper-landscape-test
description: 横幅、桌面壁纸和动漫手机壁纸的固定构图测试。
license: CC0-1.0
metadata:
  domain: image
  platform: google_flow
  tags: 壁纸, 动漫, 手机, 女主角, 红发, 9:16, 桌面, 横幅, 景深
---
必须使用 16:9 横幅画面。
可按场景安排景别、视觉重心和色彩。
"""
                review = app.skills.preview_import({"files":[{"path":"SKILL.md",
                         "base64":base64.b64encode(doc.encode()).decode()}]})
                app.skills.confirm(review["review_id"])
            settings = clean_config({"provider":"codex","enabled":True,"effort":"low"})
            app.store.set_settings(settings)
            host = app.start()
            payload = {"requirement":raw,"target":used_target,"operation":"xv007-"+key,"confirmed":True,
                       "provider":"codex","endpoint":settings.get("endpoint",""),"model":settings.get("model",""),
                       "include_strategy":key in ("anime-wallpaper","conflict","missing-ref")}
            request = Request(app.origin+"/api/compile",json.dumps(payload).encode(),
                              {"Content-Type":"application/json","X-Xv-Token":app.token})
            started = perf_counter()
            try:
                with urlopen(request,timeout=230) as response:
                    result = json.load(response)
            except HTTPError as error:
                row.update(error=f"HTTP {error.code}",details=json.load(error))
                return row
            except (OSError, ValueError) as error:
                row["error"] = type(error).__name__
                return row
            finally:
                row["elapsed_ms"] = round((perf_counter()-started)*1000,1)
                row["observed_model_calls"] = measured.get(raw,0)
                app.shutdown()
                host.join(2)
        prompt = result["compiled_prompt"]
        matches = [item["id"] for item in result.get("matched_skills",[])]
        return {**row,"prompt":prompt,"intent":{pattern:bool(re.search(pattern,prompt,re.I)) for pattern in intent},
                "quality":{pattern:bool(re.search(pattern,prompt,re.I)) for pattern in quality},
                "skill_match_expected":set(matches)==set(expected) if not baseline else None,
                "matched_skills":matches,"references":result.get("loaded_references"),
                "conflicts":result.get("conflict_notes"),"advisories":result.get("platform_advisories"),
                "strategy":result.get("flow_strategy"),"model_calls":result.get("model_calls",1),
                "provider_usage":result.get("provider_usage"),"model_ms":result.get("model_ms")}

    with ThreadPoolExecutor(max_workers=2) as pool:
        for row in pool.map(scenario,CASES):
            print(json.dumps(row,ensure_ascii=False),flush=True)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 2 and sys.argv[1] in ("baseline","candidate"):
        evaluate(sys.argv[1])
        return
    if not (BASELINE/"compiler.py").is_file():
        raise SystemExit("Missing frozen baseline")
    started = datetime.now(timezone.utc).isoformat()
    records = {}
    for key in ("baseline","candidate"):
        output = subprocess.check_output([sys.executable,__file__,key],cwd=ROOT,encoding="utf-8")
        records[key] = [json.loads(line) for line in output.splitlines()]
        print(key,len(records[key]),flush=True)
    (PROOF/"xv007-eval-results.json").write_text(json.dumps({
        "started_utc":started,"cli":"official Codex, subscription, CLI default model, reasoning low",
        "regression_evidence":"xv007-verification.md","initial_attempt":"xv007-eval-initial-results.json","results":records},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    report = ["# XV-007 Codex CLI 同批对照评测","",
              "两版经各自的优化 HTTP 接口调用同一本机官方 Codex CLI，模型为 CLI 默认，推理强度为 low。"
              "旧版无 Google Flow 目标，四条 Flow 样例使用原有 Gemini 目标，原始输入一致。"
              "参考文件缺失和规则冲突均在隔离临时目录模拟。冲突样例在候选导入强制横幅的合成 Skill。词项只衡量覆盖度，定性判断见下方完整输出。首轮记录见 xv007-eval-initial-report.md。","",
              "| 样例 | 版本 | 原意覆盖 | 质量检查 | Skills | 往返毫秒 | 输入 / 输出 Token | 实测调用 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    def coverage(row, key):
        values = row.get(key,{})
        return f"{sum(values.values())}/{len(values)}" if values else "—"
    for before, after in zip(records["baseline"],records["candidate"]):
        for label, row in (("基线",before),("候选",after)):
            usage = (row.get("provider_usage") or {}).get("usage",{})
            matches = "—" if label == "基线" else ("符合" if row.get("skill_match_expected") else "需核查")
            report.append(f"| {row['id']} | {label} | {coverage(row,'intent')} | {coverage(row,'quality')} | "
                          f"{matches} | {row['elapsed_ms']} | {usage.get('input_tokens','—')} / "
                          f"{usage.get('output_tokens','—')} | {row['observed_model_calls']} |")
    report += ["","## 完整输出与候选提示",""]
    for before, after in zip(records["baseline"],records["candidate"]):
        report += [f"### {after['id']}",""]
        for label,row in (("基线",before),("候选",after)):
            report += [f"**{label}**","",row.get("prompt",str(row.get("details") or row.get("error"))),""]
        report += ["- "+note for note in (after.get("conflicts") or [])+(after.get("advisories") or [])]
        report.append("")
    report += ["旧版回归和实机测试见 xv007-verification.md。Flow 实际出图质量、积分、地区套餐和参考图上限仍需核实。",""]
    (PROOF/"xv007-eval-report.md").write_text("\n".join(report),encoding="utf-8")
    if any("error" in row or row.get("model_calls")!=row["observed_model_calls"]
           for rows in records.values() for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
