import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from compiler import compile_request
from local_route import missing_constraints, route
from optimizer_context import options, preview
from retriever import Knowledge
from skills_store import SkillsStore
from test_xv008a import upload

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "image-prompting": "帮我画个白裙少女|画一张落日|油画风肖像|摄影棚特写|生成一张森林|人物插画|画面要压暗|参考图换背景|夜景海报|photo of a lake",
    "wallpaper-composition": "锁屏图|桌面背景|做手机壁纸|留白的桌布|电脑壁纸|wallpaper for pc|手机背景|主屏背景|给图标留空|动漫壁纸",
    "xv-performance": "程序特别慢|浏览器卡顿|性能优化|响应慢|内存暴涨|加载慢|模型跑不动|数据库提速|打开要等好久|performance tuning",
    "xv-interface": "让这个软件看起来更高级|界面拥挤|改改配色|首页太花|页面太挤|整理导航栏|按钮不显眼|ui redesign|调整排版|增强视觉层级",
    "xv-writing": "写邮件|产品文案|写一篇游记|家长会通知|演讲提纲|帮忙润色|发言稿|道歉信|写一封信|email to my team",
    "xv-analysis": "分析芙宁娜为什么孤独",
    None: "你好|随便|帮帮我|解释壁纸的含义|不要画只分析|这是什么|今天吃什么|改好点|以后再说",
}


class LocalTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SkillsStore(ROOT,tmp.name)
        self.kb = Knowledge(json.loads((ROOT/"assets/seed_kb.json").read_text("utf8")),tmp.name)
        self.addCleanup(self.kb.db.close)

    def test_routes(self):
        rows = self.store.list()
        for expected,cases in CASES.items():
            for raw in cases.split("|"):
                with self.subTest(raw=raw):
                    selected = route(raw,"generic","auto",rows)["selected"]
                    self.assertEqual(selected[0]["id"] if selected else None,expected)

    def test_one_round(self):
        calls=[]
        def model(prompt,*,resources):
            self.assertFalse(resources.tools)
            data=json.loads(prompt.split("\n\n",1)[1])
            self.assertNotIn("catalog",data)
            self.assertIn("不要文字",data["explicit_constraints"])
            self.assertFalse(resources.cards)
            self.assertEqual(set(resources.files),{("image-prompting","SKILL.md")})
            calls.append(prompt)
            return json.dumps(dict(compiled_prompt="白裙少女",skill_ids=["image-prompting","speed"]))
        result=compile_request(self.kb,model,"帮我画个白裙少女，16:9，不要文字",skills=self.store,
                               optimization={"local_first":True})
        self.assertEqual(len(calls),1)
        self.assertEqual(result["skill_ids"],["image-prompting"])
        self.assertEqual(result["intent_review"],["16:9","不要文字"])
        self.assertEqual(result["trace"]["context_tokens"]["skill_catalog"],0)

    def test_preview_and_abstention(self):
        raw="芙宁娜一个人坐在雨夜窗边"
        data=preview(self.store,raw,"generic",options(dict(local_first=True,domain="image")))
        self.assertEqual(data["preselected_skills"][0]["id"],"xv-anime")
        self.assertFalse(route(raw,"generic","auto",self.store.list())["selected"])
        self.assertFalse(route("性能优化","generic","auto",[
            dict(name=k,id=k,description="性能调优",metadata={}) for k in ("foo","bar")])["selected"])

    def test_over_budget(self):
        self.store.enable("xv-anime",False,False)
        upload(self.store,"anime","不发送"*2500)
        def model(prompt,*,resources):
            self.assertNotIn("不发送",prompt)
            return '{"compiled_prompt":"完成"}'
        result=compile_request(self.kb,model,"二次元少女",skills=self.store,optimization={"local_first":True})
        self.assertEqual(result["loaded_resources"][0]["status"],"超出单轮预算，整项跳过")
        self.assertFalse(result["loaded_resources"][0]["delivered"])

    def test_units(self):
        self.assertEqual(missing_constraints("16：9，100字","16:9，1100字"),["100字"])
