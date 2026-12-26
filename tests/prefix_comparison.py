"""Compare deterministic shared text prefixes offline. No provider requests."""
import json
from os.path import commonprefix
from pathlib import Path
from statistics import mean
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from compiler import compile_request
from optimizer_context import estimated_tokens
from skills_store import SkillsStore

SAMPLES=[
    "画一个在雨夜窗边发呆的芙宁娜","开发一个二次元壁纸管理软件",
    "请起草一封感谢邮件","界面太挤，保持所有功能","分析芙宁娜为什么感到孤独",
    "生成一张海报，必须保留标题","重构代码，不要更改接口","写一篇人物介绍",
    "菜单层级太多","随便聊聊","手机壁纸，16:9，不要文字","程序启动特别慢",
    "改写这封邀请函","把按钮排得整齐些","帮我写一篇摄影教程",
    "帮我画一张白裙少女插画","批量重命名文件","周报控制在300字",
    "网页在手机上错位","解释什么是构图",
]


def compare(store):
    # Hold the instructions and catalog identical so only serialization order varies.
    before,after=[],[]
    for _ in range(3):
        for raw in SAMPLES:
            def capture(prompt,resources):
                system,body=prompt.split("\n\n",1)
                data=json.loads(body)
                assert data["original"]==raw
                baseline={key:data[key] for key in (
                    "original","target","domain","revision_instruction","previous",
                    "explicit_constraints","revision_constraints","scope_boundary","catalog") if key in data}
                assert baseline==data
                before.append(system+"\n\n"+json.dumps(baseline,ensure_ascii=False,separators=(",",":")))
                after.append(prompt)
                return json.dumps({"compiled_prompt":raw})
            compile_request(None,capture,raw,skills=store)
    for name,batch in (("original-first",before),("stable-first",after)):
        sizes=[estimated_tokens(commonprefix([a,b])) for a,b in zip(batch,batch[1:])]
        print(name,"requests",len(batch),"cold input",estimated_tokens(batch[0]),
              "mean adjacent shared prefix (estimated tokens)",round(mean(sizes),1))
    assert all(len(a)==len(b) for a,b in zip(before,after))


if __name__=="__main__":
    with TemporaryDirectory() as directory:
        skills=SkillsStore(ROOT,directory)
        try:
            compare(skills)
        finally:
            skills.close()
