import json
import unittest

from compiler import built_request, validate
from scope_guard import guard_device_prompt, unconfirmed_device_access


class DeviceScopeTests(unittest.TestCase):
    RAW = "我想做个自己用的记账小工具，手机电脑都能看，刷新别丢数据，不用注册。"
    INDEX = {"complexity":"standard","retrieval_ms":0.2,"candidates":[]}

    def test_guard_is_in_the_copied_prompt_not_just_assumptions(self):
        prompt = "做一个响应式记账工具，支持手机、电脑和刷新后保留。"
        result = validate(json.dumps({"compiled_prompt":prompt}),self.RAW,self.INDEX)
        self.assertIn(prompt,result["compiled_prompt"])
        self.assertIn("跨设备访问或共享数据需要另行确认",result["compiled_prompt"])
        self.assertIn("不增加远程访问、网络暴露或放宽认证",result["compiled_prompt"])
        self.assertFalse(result["scope_correction"])

    def test_drops_conflicting_draft_and_keeps_user_constraints(self):
        for proposal in (
            "不用注册，同时监听 0.0.0.0:8000，手机通过电脑 IP 访问",
            "手机与电脑共用数据和记录，运行局域网服务。",
            "将两端同步数据并开启局域网服务。",
            "Provide LAN access so both devices use a shared database.",
        ):
            with self.subTest(proposal=proposal):
                result=validate(json.dumps({"compiled_prompt":proposal,
                                            "intent_summary":"用户要局域网共享",
                                            "assumptions":["两端共享同一份数据"]}),self.RAW,self.INDEX)
                self.assertTrue(result["scope_correction"])
                self.assertIn(self.RAW,result["compiled_prompt"])
                self.assertIn("同一浏览器刷新",result["compiled_prompt"])
                self.assertNotIn(proposal,result["compiled_prompt"])
                self.assertNotIn("用户要局域网共享",result["intent_summary"])
                self.assertIn("需要单独确认",result["assumptions"][0])

    def test_explicit_access_retained_and_revisions_can_confirm_it(self):
        confirmed=self.RAW+"我要两台设备共享同一份数据。"
        original="手机和电脑访问同一份已授权数据。"
        self.assertEqual(guard_device_prompt(original,confirmed),(original,False))
        self.assertEqual(guard_device_prompt(original,self.RAW,"我确认要设备间跨设备共享记录。"),(original,False))
        self.assertTrue(unconfirmed_device_access(self.RAW,"我还不确定是否同步数据。"))
        self.assertTrue(unconfirmed_device_access(self.RAW,"暂时不要跨设备同步。"))

    def test_safe_negative_or_unrelated_artifact_is_not_replaced(self):
        result,clashed=guard_device_prompt("适配手机和电脑；不用同步数据。",self.RAW)
        self.assertFalse(clashed)
        self.assertIn("不用同步数据",result)
        raw="写一份给手机和电脑读者阅读的社团公告"
        self.assertEqual(guard_device_prompt("写简洁的公告。",raw),("写简洁的公告。",False))

    def test_model_request_carries_exact_architecture_uncertainty(self):
        payload=built_request(self.RAW,"generic",self.INDEX)
        material=json.loads(payload.split("\n\n",1)[1])
        self.assertIn("未确认跨设备访问",material["scope_boundary"])
        self.assertIn("最终可复制提示词",payload)
