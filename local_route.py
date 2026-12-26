"""Offline routing. Only descriptor text participates in ranking."""
from functools import lru_cache
from math import sqrt
import re
import unicodedata

# Concept, domain, examples/synonyms, and a fallback editing principle.
PROFILES = {
    "壁纸": ("image", "锁屏|桌面背景|桌布|壁纸|wallpaper|给图标留|手机背景|主屏背景", "为时钟或图标留空间，保留指定画幅。"),
    "动漫": ("image", "二次元|动画风|日漫|赛璐璐|anime|漫画风|动漫|番剧", "用线条、色块和表情描述画风，保留角色辨识特征。"),
    "界面": ("coding", "界面|ui|ux|排版|配色|按钮|导航栏|设计系统|页面太挤|首页|软件看起来|视觉层级|更高级的网页|页面好看", "从信息层级、间距和交互状态提出可验证的改进，保留既有功能。"),
    "性能": ("coding", "性能|太慢|很慢|特别慢|好慢|卡顿|卡死|内存暴涨|加载慢|耗时|延迟高|跑不动|performance|提速|打开要等|响应慢", "先定基线和复现步骤，定位瓶颈，再比较同一负载的结果。"),
    "调试": ("coding", "报错|闪退|崩溃|异常退出|bug|debug|调试|修复错误|无法启动|白屏", "区分已知现象与假设，要求最小复现和回归验证。"),
    "写作": ("writing", "文章|邮件|文案|润色|改写|通知|发言稿|演讲|周报|公告|写信|朋友圈|小红书|写一封|写一篇|写个故事|写一段|道歉信|email|copywriting", "保留事实与口吻，按读者和使用场景组织内容。"),
    "理解": ("learning", "分析|为什么|解释|讲讲|讲懂|学习|教我|原理|怎么看待|解读|读懂|区别|怎么理解|是什么|explain|教程", "分清事实与推断，用一个贴近问题的例子说明。"),
    "绘画": ("image", "画一|画个|画出|帮我画|画幅|生图|插画|画面|海报|摄影|参考图|构图|特写|镜头|图像|图片|illustration|photo|artwork|image|生成一张|绘制|肖像", "保持主体、动作、位置、情绪与画幅一致，避免擅加物件。"),
    "编程": ("coding", "代码|函数|脚本|数据库|重构|编程|python|javascript|接口|sql|api|算法|单元测试|程序开发", "明确输入输出、边界情况和验收方式。"),
}


def norm(value):
    return unicodedata.normalize("NFKC", value).casefold()


def concepts(value):
    return [key for key, (_, cues, _) in PROFILES.items() if any(
        re.search(r"(?<![a-z0-9])"+cue+r"(?![a-z0-9])", value) if cue.isascii() else cue in value
        for cue in cues.split("|"))]


def grams(value):
    return (
        set(re.findall(r"[a-z0-9]+", value)) | set(re.findall(r"(?=([\u3400-\u9fff]{2}))", value)))


@lru_cache(maxsize=512)
def profile(label, description):
    return concepts(label), concepts(description), grams(label+" "+description)


def route(raw, target, domain, items):
    value = norm(raw)
    hits = concepts(value)
    # Classify the requested deliverable before matching subjects like wallpaper or anime.
    writing=re.search(r"(?<!编)(?<!撰)(写|撰写|改写|起草).{0,32}(介绍|小传|简介|文案|文章|邮件|稿子|故事|教程)",value)
    development=re.search(r"(开发|编写|实现|做|搭建|重构).{0,50}(软件|程序|系统|工具|应用|网站|app|插件|管理器)",value)
    if writing and (not development or writing.start()<development.start()):
        hits=["写作"]
    elif development:
        hits=["编程"]+[h for h in hits if PROFILES[h][0]=="coding" and h!="编程"]
    elif re.search(r"这张图|改图|修图|图中|照片里",value):
        hits=hits+["绘画"]
    if re.search("不要画|不用画|不需要生图|只分析|只解释|只写文案", value):
        hits = [h for h in hits if PROFILES[h][0] != "image"]
    automatic = domain == "auto"
    if automatic:
        if hits[:1]==["编程"] and re.search("软件|系统|应用|工具|程序",value):
            domain = "coding"
        elif hits==["写作"]:
            domain = "writing"
        elif re.search("只分析|只解释",value):
            domain = "learning"
        elif re.search("只写文案",value):
            domain = "writing"
        elif ("性能" in hits or "调试" in hits) and re.search("软件|程序|应用|网站|系统|代码",value):
            domain = "coding"
        elif re.search("分析|解读|解释",value) and not re.search("画一|画个|生成一张",value):
            domain = "learning"
        elif target == "google_flow":
            domain = "image"
        elif re.search("^(请|帮我|请帮我)?(分析|解释|讲讲|解读|为什么)", value):
            domain = "learning"
        elif re.search("^(请|帮我|请帮我)?(画|绘制|生成一张)", value):
            domain = "image"
        else:
            domain = PROFILES[hits[0]][0] if hits else "general"
    focus = next((k for k in hits if PROFILES[k][0] == domain), None)
    if not focus and domain == "image":
        focus = "绘画"
    tokens = grams(value)
    ranked = []
    for item in items:
        meta = item["metadata"]
        platform = meta.get("platform","general")
        specialty = meta.get("domain","general")
        if platform not in ("general","",target):
            continue
        if specialty in ("image","coding","learning","writing") and specialty!=domain:
            continue
        label = norm(item["name"]+" "+meta.get("tags",""))
        tags, desc, terms = profile(label, norm(item["description"]))
        examples = [grams(norm(x)) for x in re.split(r"[|；;\n]",meta.get("examples","")[:1000]) if x.strip()]
        similarity = len(tokens & terms) / sqrt(max(1,len(tokens)*len(terms)))
        reason, score = "描述相似", similarity
        if focus and focus!="理解" and (focus in tags or (focus in desc and (not tags or focus!="绘画"))):
            score += .78 if focus in tags else .64
            reason = focus
        for example in examples:
            common = tokens & example
            if len(common)>=3 and len(common)/sqrt(len(tokens)*len(example))>=.58:
                score,reason = max(.86,score),"用例相似"
        matched = [tag.strip() for tag in re.split("[,，;；|]",norm(meta.get("tags",""))[:1000])
                   if len(tag.strip())>=3 and tag.strip() in value and not tag.strip().isdigit()]
        if matched and score<.68:
            score,reason = (.82 if focus=="绘画" and specialty=="image" else .68),"标签相符"
        if focus and focus not in tags and score<.8:
            secondary=next((h for h in hits if h in tags and h!="理解" and PROFILES[h][0]==domain),None)
            if secondary:
                score,reason=max(.62,score),secondary
        if item["id"] == "image-prompting" and domain == "image":
            score, reason = (.72 if focus=="绘画" else .52), "图像创作"
        if platform == target and platform != "general" and (domain != "general" or focus):
            score, reason = .91, "目标平台"
        if score<.48 and len(tokens & terms) >= 2:
            score += .18
        if score >= .48 and value.strip():
            ranked.append(dict(id=item["id"],name=item["name"],score=round(score,3),reason=reason))
    ranked.sort(key=lambda row:(-row["score"],row["id"]))
    if len(ranked)>1 and ranked[0]["score"]-ranked[1]["score"] < .04 and ranked[0]["reason"]==ranked[1]["reason"]:
        ranked = []
        note = "候选接近，采用通用规则"
    else:
        primary = ranked[:1]
        for row in ranked[1:]:
            if primary[0]["reason"]=="目标平台" or (
                    row["reason"]=="目标平台" or
                    row["reason"] in hits and row["reason"] not in (focus,"绘画","编程","理解","写作",primary[0]["reason"])):
                primary.append(row)
                break
        ranked=primary
        note = "、".join(r["name"]+"（"+r["reason"]+"）" for r in ranked) or "无可靠匹配，采用通用规则"
    return dict(domain=domain, focus=focus, selected=ranked, notice=note)


def anchors(raw):
    parts = re.split(r"[，。；！？,\n]", raw)
    limits = [s.strip() for s in parts if re.search("不要|不得|禁止|不允许|不能|必须|只用|保留|不加|无文字|仅限|保持|不超过|不改变",s)]
    numbers = re.findall(r"\d{1,5}\s*[:：x×]\s*\d{1,5}|\d+(?:\.\d+)?(?:字|秒|分钟|小时|张|人|个|页|行|段|%|天|条)",raw)
    return list(dict.fromkeys(numbers+[v for v in limits if len(v)<=100]))[:16]


def missing_constraints(raw, output):
    def canonical(s):
        return re.sub(r"\s+","",norm(s)).replace("×","x")
    result = canonical(output)
    return [v for v in anchors(raw) if not re.search(
        (r"(?<!\d)" if v[0].isdigit() else "")+re.escape(canonical(v))+
        (r"(?!\d)" if v[-1].isdigit() else ""),result)]
