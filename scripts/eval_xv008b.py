"""Live comparison on deterministic synthetic PNGs and one isolated preference profile."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import base64
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import server
from ai_providers import clean_config, antigravity_isolated
from visual_feedback import attachments, CAUSES
from eval_xv008_dispatch import request
from eval_xv008a import native, MODEL, EFFORT

PROOF = ROOT/"build/.proof"
PREFIX = "xv008b-"
PREF = {"title":"器物的表面","description":"偏好哑光陶土质感，避免镜面高光，色调偏暖。","scope":"静物插画"}
RAW = "做一张横幅茶杯静物插画，左侧留空，杯子放在右侧木桌上。第一张只参考杯型与图案，第二张只参考背景与光线。"
ISSUE = "杯子的高光太塑料了，把高光柔化、还原原来的图案。保留蓝色窗景、左侧留白和杯子的位置。"
NON_IMAGE = {"coding":"Python 读取一份 CSV 时中文乱码，帮我查明原因并写可验证的最小修复。",
             "writing":"帮我给同事写一封简短的延期通知，诚恳并说明下周一交付。",
             "learning":"帮我设计一份研究睡眠与短时记忆关系的文献综述提纲，区分相关和因果。",
             "general":"我想整理周末搬家的物品清单，按房间和到达后使用先后排序。"}

def synthetic(kind,role):
    canvas=Image.new("RGB",(640,360),"#efe7d4")
    pen=ImageDraw.Draw(canvas)
    if kind != "a":
        pen.rectangle((0,0,640,264),"#477da3")
        pen.ellipse((75,45,133,103),"#fff1bf")
        pen.rectangle((0,265,640,360),"#9b6644")
        pen.rectangle((274,0,285,264),"#284c70")
    if kind != "b":
        pen.ellipse((488,152,579,247),"#b94232")
        pen.ellipse((503,168,560,230),"#477da3" if kind=="c" else "#efe7d4")
        pen.rounded_rectangle((353,123,524,282),radius=32,fill="#b94232")
        pen.ellipse((353,107,524,155),"#f2a476")
        pen.ellipse((367,116,509,146),"#653627")
        if kind=="a":
            pen.polygon([(431,170),(404,229),(458,229)],fill="#ffde55")
        else:
            pen.ellipse((405,176,463,234),"#fafafa")
            pen.rounded_rectangle((375,164,393,248),radius=8,fill="white")
    stream=BytesIO()
    canvas.save(stream,format="PNG")
    content=stream.getvalue()
    (PROOF/(PREFIX+kind+".png")).write_bytes(content)
    return {"name":kind+".png","mime":"image/png","role":role,"data":base64.b64encode(content).decode()}

def save(name,value):
    (PROOF/(PREFIX+name+".json")).write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

def local(name,raw,domain,images=(),parent=None):
    with TemporaryDirectory(prefix="xv008b-eval-") as temp, server.XvServer(ROOT,Path(temp)) as app:
        app.store.set_settings(clean_config({"provider":"codex","enabled":True,"model":MODEL,"effort":EFFORT}))
        thread=app.start()
        target="google_flow" if domain=="image" else "generic"
        payload={"provider":"codex","model":MODEL,"confirmed":True,"operation":uuid4().hex,
                 "target":target,"domain":domain,"requirement":raw,"images":list(images)}
        if parent:
            prior=app.store.save_compile(RAW,target,parent)
            payload.update(mode="feedback",revision_id=prior,instruction=ISSUE)
        try:
            preference=request(app,"/api/preferences",dict(PREF,action="save",confirmed=True))
            assert preference["items"][0]["enabled"]
            started=perf_counter()
            result=request(app,"/api/compile",payload)
            row={"scenario":name,"input":raw,"elapsed_ms":round((perf_counter()-started)*1000),
                 "result":result,"exchanges":exchanges.pop(str(app.store.path.parent),[])}
            save("run-"+name,row)
            print(name,result.get("error","OK"),flush=True)
            return row
        finally:
            app.shutdown()
            thread.join(3)

exchanges={}
original=server.generate
def measured(config,vault,prompt,**kwargs):
    key=str(vault.path.parent)
    outbound={"system":prompt.split("\n\n",1)[0],"context":json.loads(prompt.split("\n\n",1)[1]),
              "attachments":[sha256(x.content).hexdigest() for x in kwargs.get("images",[])]}
    exchanges.setdefault(key,[]).append(outbound)
    value=original(config,vault,prompt,**kwargs)
    outbound.update(raw_output=value["text"],usage=value.get("usage"))
    return value

def native_feedback(parent,picture):
    sources={p.name:{f.relative_to(p).as_posix():f.read_bytes() for f in p.rglob("*.md")}
             for p in (ROOT/"assets/builtin_skills").iterdir() if p.is_dir()}
    image=attachments({"images":[picture]},True)[0]
    instruction=("针对实际生成图做五类诊断，分别考虑提示词、缺失参考、模型限制、结构遮挡、审美偏差。"
                 "compiled_prompt 给可粘贴的局部修改指令，明确保留范围。"
                 +json.dumps({"原始要求":RAW,"上一轮":parent["compiled_prompt"],"参考摘要":parent["reference_context"],
                               "反馈":ISSUE,"偏好":PREF},ensure_ascii=False))
    with TemporaryDirectory(prefix="xv008a-eval-") as directory:
        row=native(("google_flow",instruction),Path(directory),sources,images=[image.content])
    row["input"]=instruction
    row["attachment"]=sha256(image.content).hexdigest()
    save("run-native",row)
    return row

def report(data):
    rows = data["runs"]
    native_row = rows["native"]
    feedback = rows["feedback"]["result"]
    reference = rows["references"]["result"]
    assert all(row["attachments"]==[native_row["attachment"]] for row in rows["feedback"]["exchanges"])
    assert native_row["observed_resources"]
    assert set(feedback["feedback"]["causes"])==set(CAUSES)
    assert len(reference["image_summary"])==2 and len(feedback["image_summary"])==1
    assert all(len(call["attachments"])==2 for call in rows["references"]["exchanges"])
    assert rows["conflict"]["result"]["conflict_notes"]
    conflict_prompt = rows["conflict"]["result"]["compiled_prompt"]
    assert "冷" in conflict_prompt and "高光" in conflict_prompt
    assert any(term in conflict_prompt for term in ("镜面","如镜"))
    lines = ["# XV-008B 真实模型与原生 Agent 对照","",
             f"官方 Codex CLI，模型 {data['model']}，推理强度 {data['effort']}。使用本地合成 PNG 测试图。未在 Google Flow 实际出图。",
             "同一张生成图、同一份四项内置 Skill、同一原始要求、上版正文、参考职责摘要、用户意见与审美偏好。"
             "Xv 通过本地 HTTP 调用，原生 Codex 通过官方审批和限制在测试目录的只读工具自主选择资料。"
             "原生记录按 CLI turn 计，内部推理请求数未披露。缓存已包含在输入量中。","",
             "[参考图一](xv008b-a.png) · [参考图二](xv008b-b.png) · [合成结果图](xv008b-c.png) · [原始数据](xv008b-eval-results.json)","",
             "| 场景 | 调用 | 输入 / 输出 / 缓存 Token | 耗时 ms | 偏好估算 Token | 实际选读 |",
             "| --- | ---: | --- | ---: | ---: | --- |"]
    details = []
    for name,row in rows.items():
        if name=="native":
            calls = row["calls"]
            prompt = row["prompt"]
            skills = row["activated_skills"]
            preference = "未分项"
            duration = calls[0]["elapsed_ms"]
            details.extend(["### 原生 Agent 局部指令", "",prompt,"",
                            "读取文件 " + "、".join(row["observed_resources"]),""])
        else:
            result = row["result"]
            trace = result["trace"]
            skill = trace["skills_trace"]
            assert all(field in skill for field in ("installed","enabled","preselected","discoverable","selected",
                                                     "excluded","loaded_instructions","loaded_references"))
            calls = trace["calls"]
            assert len(calls)==len(row["exchanges"])==result["model_calls"]
            preference = trace["aesthetic_preferences"]["estimated_tokens"]
            prompt = result["compiled_prompt"]
            duration = row["elapsed_ms"]
            skills = [entry["id"] for entry in skill["selected"]]
            if name in NON_IMAGE:
                assert preference==0 and trace["aesthetic_preferences"]["items"]==[]
                assert all("aesthetic_preferences" not in call["context"] and PREF["description"] not in
                           json.dumps(call,ensure_ascii=False) for call in row["exchanges"])
                assert all(word not in prompt for word in ("哑光","陶土","镜面高光"))
            else:
                assert preference>0
            details.extend(["### "+name,"",prompt,""])
            if result.get("feedback"):
                details.extend([f"- {key}　{value}" for key,value in result["feedback"]["causes"].items()])
                details.extend(["", "保留范围　"+result["feedback"]["preserve"],""])
            if result.get("conflict_notes"):
                details.extend(result["conflict_notes"]+[""])
        tokens = " / ".join(str(sum(c[key] for c in calls)) if all(isinstance(c.get(key),int) for c in calls)
                            else "未知" for key in ("input_tokens","output_tokens","cache_hit_tokens"))
        lines.append(f"| {name} | {len(calls)} | {tokens} | {duration} | {preference} | {', '.join(skills) or '无'} |")
    lines.extend(["","## 可核查结果","",
                  "两组局部指令均将修改限定为杯面高光和图案，保留蓝色窗景、左侧留白及右侧杯位。"
                  "原生组另指出三角形朝向与边界，Xv 将五类归因、保留范围和可确认偏好单独展示。"
                  "参考图只在首轮上传。反馈阶段两组使用同一份历史摘要与一张相同的合成结果图。"
                  "单次比较包含不同的调度开销，未对延迟、生成质量或成本作统计推断。","",
                  "图一与图二的逐图识别结果为 "+" ".join(reference["image_summary"]),
                  "","生成图实测识别结果为 "+" ".join(feedback["image_summary"]),
                  "","四条非图像请求开启偏好，每个阶段的出站 JSON 均没有偏好条目，生成正文未出现测试偏好中的材料和光泽词。"
                  "编程、写作、学习研究、通用场景各采样一次。图像请求的实际注入条目与五类诊断详见原始 JSON。",
                  "","HTTP 通道按协议构造校验，未以用户密钥请求线上服务。Antigravity 的全局扩展隔离预检结果为 "
                  +str(data["agy_isolated"])+"，图片能力待核实。","",*details])
    (PROOF/"xv008b-eval-report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")


def main():
    if "--report-only" in sys.argv:
        report(json.loads((PROOF/"xv008b-eval-results.json").read_text(encoding="utf-8")))
        return
    server.generate=measured
    refs=[synthetic("a","杯型与图案"),synthetic("b","窗景与光线")]
    generated=synthetic("c","生成结果")
    with ThreadPoolExecutor(max_workers=3) as group:
        primary=group.submit(local,"references",RAW,"image",refs)
        tasks={key:group.submit(local,key,raw,key) for key,raw in NON_IMAGE.items()}
        tasks["conflict"]=group.submit(local,"conflict","请画一只茶杯的静物插画。这次必须采用冷色镜面高光，禁止哑光陶土。","image")
        parent=primary.result()["result"]
        if "compiled_prompt" not in parent:
            raise RuntimeError(parent)
        tasks["feedback"]=group.submit(local,"feedback",RAW,"image",[generated],parent)
        tasks["native"]=group.submit(native_feedback,parent,generated)
        rows={"references":primary.result(),**{key:task.result() for key,task in tasks.items()}}
    data={"model":MODEL,"effort":EFFORT,"synthetic":True,"agy_isolated":antigravity_isolated(),"runs":rows}
    save("eval-results",data)
    report(data)

if __name__=="__main__":
    main()
