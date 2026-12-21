"""A synthetic, local-only Python model stub for browser tests."""
from argparse import ArgumentParser
import base64
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import server
from ai_providers import ProviderError

DISPATCH_FIXTURE = False

def model(config,secrets,prompt,cancel=None,on_event=None,images=(),resources=None):
    context=json.loads(prompt.split("\n\n",1)[1])
    selected=[]
    if context["target"]=="Google Flow":
        for name,path in [("image-prompting",""),("google-flow-image","references/reference-roles.md"),
                          ("fixture-palette","references/anti-ai-slop.md"),("wallpaper-composition","")]:
            if DISPATCH_FIXTURE and name=="wallpaper-composition":
                continue
            resources.invoke("read_skill",{"skill_id":name})
            selected.append(name)
            if path:
                resources.invoke("read_skill_reference",{"skill_id":name,"path":path})
        context["platform_reference"]=resources.invoke("read_platform_reference",{"platform":"google_flow"})
    candidate="fake-id"
    if "search_knowledge" in resources.tools:
        candidate=resources.invoke("search_knowledge",{"query":"teach"})[0]["card_id"]
        resources.invoke("read_knowledge",{"card_id":candidate})
    resources.deliver()
    if on_event:
        on_event({"type":"thinking"})
    if "慢请求" in context["original"] or "慢请求" in context["revision_instruction"]:
        if on_event:
            on_event({"type":"delta","text":"stream fragment"})
        if cancel.wait(12):
            raise ProviderError("本次请求已取消。")
    result="精简测试结果。保留刷新后数据。" if context["revision_instruction"] else "测试优化：在本地记账，检查刷新后数据。"
    if context["target"] == "Google Flow":
        result = "芙宁娜静静靠在雨夜车窗旁，窗光映出安静的轮廓。画面左侧留出低对比的桌面图标区。"
    if "<img" in context["original"]:
        result+=" <img src=x onerror=alert(1)>"
    intent = "雨夜车窗、独处氛围和桌面留白。" if context["target"] == "Google Flow" else "要做一个个人记账工具。"
    value=json.dumps({"compiled_prompt":result,"intent_summary":intent,"knowledge_ids":[candidate,"fake-id"],
                      "skill_ids":selected,"unused":{"wallpaper-composition":"插画目的没有屏幕裁切要求"},
                      "contributions":{key:result[:8] for key in [candidate,*selected]},
                      "diagnosis":{"missing_info":["图标位置待确认"]} if context["target"]=="Google Flow" else {},
                      "flow_strategy":{"model":context.get("platform_reference",{}).get("verified",{}).get("default_model"),
                                       "diagnostic":"检查主体剪影与图标区边界。"} if context["target"]=="Google Flow" else {},
                      "applied_instructions":[{"id":"fixture-palette","source":"references/anti-ai-slop.md","guidance":"以哑光高光塑造肤质。"}],
                      "key_differences":["补充验证"],"learned_terms":[{"term":"持久化","explanation":"退出再打开数据还在"}]},
                      ensure_ascii=False)
    if context.get("visual_input"):
        output=json.loads(value)
        output["image_summary"] = ["可见红色杯子，"+x.metadata["role"] for x in images]
        if context["visual_input"]["mode"]=="feedback":
            output.update(compiled_prompt="仅调整杯面高光，保留窗景和构图。", preserve="窗景和构图",
                          feedback_causes={"prompt_issue":"未明确高光边缘的软硬程度。",
                                           "missing_reference":"杯型由参考图一限定，材质需单独说明。",
                                           "model_limitation":"单次结果无法判断平台能力上限。",
                                           "anatomy_structure":"杯柄与桌面的关系无需调整。",
                                           "aesthetic_bias":"高光过硬，改用柔和的亮部过渡。"},
                          full_revision="窗边的哑光茶杯，留出左侧空间。",
                          preference_suggestions=["避免塑料高光，偏好哑光质感。"])
        value=json.dumps(output,ensure_ascii=False)
    if on_event:
        on_event({"type":"delta","text":value[:20]})
    return {"text":value,"model":"fixture-model","provider":"codex","billing":"subscription","usage":{"input_tokens":12,"output_tokens":5}}

def main():
    global DISPATCH_FIXTURE
    parser=ArgumentParser()
    parser.add_argument("--data-dir",required=True)
    parser.add_argument("--dispatch-fixture",action="store_true")
    args=parser.parse_args()
    DISPATCH_FIXTURE = args.dispatch_fixture
    server.generate=model
    with server.XvServer(ROOT,args.data_dir) as app:
        # Keep the four-skill trace scenario independent of retired built-ins.
        files = {"SKILL.md": "---\nname: fixture-palette\ndescription: Synthetic palette example.\nlicense: CC0-1.0\n---\nUse soft light.",
                 "references/anti-ai-slop.md": "Synthetic reference: choose matte highlights."}
        review = app.skills.preview_import({"files":[
            {"path":path,"base64":base64.b64encode(body.encode()).decode()} for path,body in files.items()]})
        if not review["replaces_existing"]:
            app.skills.confirm(review["review_id"])
        print(app.url,flush=True)
        app.serve_forever()

if __name__=="__main__":
    main()
