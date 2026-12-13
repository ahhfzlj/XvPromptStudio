"""Predictable local prompt generation. The engine has no network or storage dependencies."""
import re

SCENARIOS = {
    "feature": ("新功能", "先复述用户路径，按最小可用范围实现并验证。"),
    "debug": ("Bug 排查", "先复现并定位根因。记录预期、实际、复现条件和修复验证。"),
    "refactor": ("重构", "先列出必须保留的行为与调用方，再说明重构边界和回归验证。"),
    "review": ("独立审查", "仅读取指定内容。把可复现的问题、证据和影响按优先级列出。"),
    "learn": ("学习提问", "先用生活例子讲清概念，再给操作步骤和一个可检验的小练习。"),
}
TOOLS = {"codex": "Codex", "gpt": "GPT / ChatGPT", "gemini": "Gemini", "antigravity": "Antigravity"}
PRINCIPLES = {
    "restate": ("先复述目标", "先用自己的话复述目标、已知条件和待确认点，再开展工作。"),
    "root": ("先查根因", "先说明能复现问题的证据和根因，再提出最小修复。"),
    "prove": ("用结果验证", "从实际使用入口运行可重复的检查，报告观察结果、失败及未测项。"),
    "experience": ("从使用体验出发", "先描述用户怎样完成任务，再选择足够的实现。"),
    "premise": ("检验前提", "指出最可能带偏方案的假设，给出验证它的办法。"),
}
DIMENSIONS = {
    "goal": ("目标与交付", r"(.+)(网页|工具|程序|应用|脚本|界面|清单|报告|输出|交付|修复|解释)", "你想最后拿到什么？例如一个文件、一段可操作的步骤，还是一个能运行的功能？"),
    "scope": ("上下文与范围", r"(项目|目录|文件|设备|平台|浏览器|系统|版本|现有|用户|数据)", "在哪里用？有哪些现有文件、设备或资料可参考？"),
    "limits": ("禁止项与非目标", r"(不要|不允许|不能|不修改|禁止|保留|不破坏|不得|无需|只允许|仅限)", "哪些东西绝对不能碰，或者这次没有必要做？"),
    "edge": ("边界与异常", r"(为空|空输入|没网|异常|失败|超时|丢失|重复|无结果|边界|离线|无权限)", "输入为空、重复操作或失败时，应该怎样表现？"),
    "accept": ("验收证据", r"(验收|实测|截图|通过测试|实际运行|复现|退出码|结果证据|秒内|毫秒)", "你看到什么，才会相信它已经做好？例如截图、测试输出或实际启动。"),
    "align": ("复述与待确认", r"(复述|先确认|先问|不确定|提问|说明假设|确认后|对齐)", "AI 在动手前需要先复述目标，或等你确认哪些决定？"),
}
PROFILES = {
    "codex": (
        ("文件与改动计划", "先确认目标目录、入口、已有约定和可改范围。列出最小变更；无法确认路径时先问。"),
        ("执行与验证", "给出在目标目录可复制执行的命令，记录退出码。若是 GUI 交付，实际启动并走一遍主要流程。"),
    ),
    "gpt": (
        ("第 1 步 · 对齐再继续", "先用通俗中文复述我的目标，集中列出最多三个会改变交付的疑问。信息够用时写明假设。"),
        ("第 2 步 · 按阶段输出", "将回答按可执行步骤组织，每步解释为什么做、如何判断结果，再给一个最小例子。"),
    ),
    "gemini": (
        ("资料处理", "逐项列出使用了哪些资料。把来源可证实的事实、基于资料的推断、仍未知的信息分开。"),
        ("结果格式", "先给结论，再用「证据｜结论｜待核实」列出对应关系。找不到的证据保留待核实，不猜测。"),
    ),
    "antigravity": (
        ("任务卡与授权", "给任务编号、工作目录、允许改动和只读边界。写清每项交付内容。"),
        ("协作与验收", "按风险调用必要的审查或测试角色。同一稳定版本交接文件、已跑命令、真实结果和剩余风险。"),
    ),
}
RULES = (
    "保留我的原话所表达的目标；只用已给出的事实。",
    "把缺少的输入写成待确认问题，不要替我补造范围、指标或实测数据。",
    "给出独立可执行的提示词，包含目标、范围、限制、异常和验收证据。",
)

# Each entry includes the author's explanation and a related article ID for study.
TERMS = [
    ("持久化", "Persistence", "刷新别丢|重启还在|永久保存|保存数据|持久", "把数据写到以后还能读取的位置。", "prove"),
    ("回归测试", "Regression test", "别改坏|原来还能用|不破坏|已有功能|回归", "重做以前的关键操作，确认改动没有引入问题。", "prove"),
    ("影响面评估", "Blast radius", "影响哪些|会不会影响|不碰其他|影响面|牵连", "找出会受改动影响的页面、数据和调用方。", "blast-radius"),
    ("验收标准", "Acceptance criteria", "怎么才算|算做完|验收|交付标准", "提前写清可观察的完成条件。", "sharpen"),
    ("根因分析", "Root cause analysis", "老是出错|根本原因|根因|为什么会坏", "定位为什么会失败，再选择修复。", "premise"),
    ("复现步骤", "Reproduction steps", "怎么出现|复现|第一次正常|有时候|偶发", "让另一个人按同样的步骤看到同一问题。", "prove"),
    ("边界条件", "Edge case", "空内容|为空|最大|最小|超过|边界", "检查最小值、最大值和输入极端情况。", "sharpen"),
    ("异常恢复", "Recovery", "失败了怎么办|报错以后|恢复|重试", "失败后有明确状态并能继续使用。", "sharpen"),
    ("离线优先", "Offline-first", "没网|断网|离线|上不了网", "核心操作在没有互联网时也能完成。", "experience"),
    ("最小权限", "Least privilege", "不读|不能修改|只读|权限|访问范围", "仅授予完成任务所必需的访问。", "blast-radius"),
    ("反目标", "Non-goal", "不做|不要|无需|暂时不|禁止", "说明本轮有意排除的工作。", "sharpen"),
    ("范围界定", "Scoping", "只限|只改|指定目录|这些文件|范围", "明确允许操作的项目和文件。", "in-your-own-words"),
    ("需求对齐", "Alignment", "复述|先确认|听懂|对齐|别理解错", "双方用自己的话确认预期一致。", "in-your-own-words"),
    ("可维护性", "Maintainability", "以后好改|方便维护|好理解|读得懂|维护", "后续修改更清楚，改小事不必重做。", "experience"),
    ("可观察性", "Observability", "看不到发生|日志|看过程|日志和指标", "通过日志或指标了解系统内部状态。", "prove"),
    ("冒烟测试", "Smoke test", "先跑一下|能不能打开|冒烟|实际启动|双击", "快速验证程序能启动并完成基本操作。", "prove"),
    ("端到端测试", "End-to-end test", "从头到尾|完整流程|从入口|端到端", "从用户入口把流程完整走一遍。", "prove"),
    ("数据迁移", "Data migration", "老数据|升级数据|旧数据库|迁移", "把旧版数据转换为新版可用的格式。", "blast-radius"),
    ("原子性", "Atomicity", "一半成功|不留半成品|全部成功|撤回", "一组修改作为整体成功或一起失败。", "interrogate"),
    ("幂等性", "Idempotency", "重复点|反复执行|重复导入|幂等", "同一次操作重复做不会多产生副作用。", "interrogate"),
    ("输入校验", "Input validation", "输入不对|空格|乱填|校验|格式不对", "提前确认用户输入能安全、正确地处理。", "sharpen"),
    ("可用性", "Usability", "新手|好上手|直观|操作方便", "让目标用户能少出错、少找路。", "experience"),
    ("无障碍", "Accessibility", "键盘操作|读屏|视障|颜色对比", "让不同能力和设备的用户都能操作。", "experience"),
    ("响应式布局", "Responsive layout", "适配手机|小屏|移动端|窗口拉窄", "界面能在不同窗口宽度下自然排布。", "experience"),
    ("延迟预算", "Latency budget", "秒开|反应快|延迟|毫秒|卡顿", "给等待时间设上限，再实测。", "prove"),
    ("可复现构建", "Reproducible build", "打包|另一台电脑构建|固定版本|构建步骤", "用明确依赖和步骤让他人重复构建。", "prove"),
    ("数据备份", "Data backup", "备份|恢复原样|导出导入|换电脑", "留下可在需要时还原的数据副本。", "prove"),
    ("版本兼容", "Compatibility", "兼容|旧版本|不同版本|以前的版本", "新版仍能处理规定要支持的旧用法。", "blast-radius"),
    ("渐进增强", "Progressive enhancement", "基础可用|可选增强|不开也能用|降级", "先保证基本功能，再添加可选能力。", "experience"),
    ("数据最小化", "Data minimization", "隐私|少传|不上传|私密|保密", "仅收集和发送完成任务必要的数据。", "blast-radius"),
    ("事实与推断分离", "Fact/inference separation", "事实|推断|编造|没查证|可信", "给可证事实列来源，推测单独标明。", "interrogate"),
    ("基准对照", "Baseline", "变快多少|对照|对比原来|前后比较", "保留改动前的数据，方便同条件对比。", "prove"),
    ("故障隔离", "Fault isolation", "别连带崩|独立|一个坏了|隔离", "一个部分的失败尽量不扩散到其他部分。", "blast-radius"),
    ("最小可行产品", "MVP", "先做个小版|先跑通|最小版|验证想法", "用最小的一组功能验证核心假设。", "premise"),
    ("可追溯性", "Traceability", "来源|溯源|链接|能核查|版本号", "能回到原始资料或特定版本核对。", "interrogate"),
    ("同意边界", "Consent boundary", "我同意才|先问我|授权|不外发|需确认", "需要用户同意的操作与默认操作分开。", "sharpen"),
    ("稳定接口", "API contract", "接口|调用方|字段格式|输入输出", "把输入、输出及错误行为写成约定。", "blast-radius"),
    ("备选方案", "Trade-off", "怎么选|优缺点|多种方案|取舍", "说明不同选择的成本、收益和约束。", "reframe"),
]


def text(value, limit=12000):
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()[:limit]


def options():
    return {
        "scenarios": [{"id": key, "label": value[0]} for key, value in SCENARIOS.items()],
        "tools": [{"id": key, "label": label} for key, label in TOOLS.items()],
        "principles": [{"id": key, "label": value[0]} for key, value in PRINCIPLES.items()],
        "terms": len(TERMS),
    }


def build_prompt(payload):
    requirement = text(payload.get("requirement"))
    if not requirement:
        raise ValueError("请先输入你的需求。")
    scenario = payload.get("scenario")
    tool = payload.get("tool")
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise ValueError("请选择有效的使用场景。")
    if not isinstance(tool, str) or tool not in TOOLS:
        raise ValueError("请选择有效的使用工具。")

    answers = payload.get("answers", {})
    selected = payload.get("principles", [])
    adopted = payload.get("terms", [])
    if not isinstance(answers, dict) or not isinstance(selected, list) or not isinstance(adopted, list):
        raise ValueError("补充信息格式有误。")
    answers = {key: text(answers.get(key), 1500) for key in DIMENSIONS}
    selected = [key for key in PRINCIPLES if key in selected]
    adopted = [row[0] for row in TERMS if row[0] in adopted]

    checks = []
    found = 0
    questions = []
    for key, (label, pattern, question) in DIMENSIONS.items():
        answer = answers[key]
        status = "answered" if answer else "hint" if re.search(pattern, requirement, re.I) else "missing"
        found += 2 if status == "answered" else 1 if status == "hint" else 0
        checks.append({"id": key, "label": label, "status": status, "question": question})
        if not answer:
            questions.append((status != "missing", {"id": key, "question": question, "label": label}))
    questions.sort(key=lambda pair: pair[0])

    full_input = "\n".join([requirement, *answers.values()]).lower()
    scored = []
    for label, english, aliases, meaning, lesson in TERMS:
        matches = sum(alias.lower() in full_input for alias in aliases.split("|"))
        scored.append((matches, {"label": label, "en": english, "meaning": meaning,
                                "lesson": lesson, "matched": bool(matches)}))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    suggestions = [term for _, term in scored[:min(10, max(5, sum(score > 0 for score, _ in scored)))]]

    sections = [
        {"title": "我的原始需求", "body": requirement, "reason": "把原话留下，方便核对之后的改写有没有走偏。"},
        {"title": "任务目标", "body": SCENARIOS[scenario][1], "reason": "先说明何种工作需要完成，判断依据就可以跟着任务变化。"},
    ]
    for key, (label, _, question) in DIMENSIONS.items():
        if key == "goal" and not answers[key]:
            continue
        body = answers[key] or ("需要时先确认：" + question)
        sections.append({"title": label, "body": body, "reason": "显式写出这部分，便于你核对输入、限制和完成证据。"})
    if selected:
        sections.append({"title": "工作方式", "body": "\n".join("- " + PRINCIPLES[key][1] for key in selected),
                         "reason": "为 AI 指定可观察的工作步骤并帮助你检查它是否执行。"})
    if adopted:
        sections.append({"title": "补充术语", "body": "请结合我给出的上下文理解：" + "、".join(adopted) + "。",
                         "reason": "用准确名称表示已确认的诉求，便于搜索和讨论。"})
    for title, body in PROFILES[tool]:
        sections.append({"title": title, "body": body, "reason": f"这段针对 {TOOLS[tool]} 的使用场景组织交付。"})
    rendered = "\n\n".join("## " + part["title"] + "\n" + part["body"] for part in sections)
    meta = "请充当一名需求澄清教练。先重新命名我真正要解决的问题（Reframe），然后把提示词改得更精确（Sharpen）。\n"
    meta += "\n".join("- " + rule for rule in RULES)
    meta += "\n\n请按「理解与假设／关键追问／可直接复制的改写／为什么」输出。只分析并改写提示词。\n\n【原始需求】\n" + requirement
    if any(answers.values()):
        meta += "\n\n【已确认的补充】\n" + "\n".join(
            f"- {DIMENSIONS[key][0]}：{value}" for key, value in answers.items() if value
        )
    return {"prompt": rendered, "meta": meta, "sections": sections,
            "checks": checks, "score": round(found / (len(DIMENSIONS) * 2) * 100),
            "questions": [pair[1] for pair in questions[:5]], "suggestions": suggestions,
            "input": {"requirement": requirement, "scenario": scenario, "tool": tool,
                      "answers": answers, "principles": selected, "terms": adopted}}


def search_kb(entries, query="", category=""):
    words = text(query, 200).casefold().split()
    searchable = ("title_zh", "id", "zh_summary", "keywords", "verbatim_en", "example_text")
    return [entry for entry in entries if (not category or entry["category"] == category) and
            all(word in " ".join(entry[key] for key in searchable).casefold() for word in words)]
