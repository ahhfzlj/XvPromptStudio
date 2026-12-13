"""Build the licensed pstack corpus and metadata-only Poteto site index."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from verified_pack import canonical_pstack_ids
SITE = "https://poteto.fyi/"
GITHUB = "https://github.com/cursor/plugins/"
REVISION = "ec2ee9f09a3165bd40808da23ae20ac6290fdc15"
LABEL = {"skill":"技能","principle":"原则","prompt":"提示词","playbook":"工作流","quote":"语录索引","essay":"长文与访谈"}
LEGACY = {"principle-prove-it-works":"prove", "principle-experience-first":"experience",
          "principle-attack-the-premise":"premise", "02-poteto-mode":"guide-workflow"}
METHODS = {
 "in-your-own-words":("先复述真实目标","意图 复述 对齐 模糊 目标 intent restate",
    "用自己的话压缩目标、已知条件和假设。只有歧义会实质改变交付时才集中追问，并给出可用的默认版本。"),
 "sharpen":("Sharpen · 深化而不扩大范围","深化 精准 验收 需求 边界 优化 sharpen scope",
    "保持原目标和限制，用具体交付、边界例子与可核查标准增加严谨度。"),
 "reframe":("Reframe · 换成精确表达","术语 新手 刷新别丢 说不清 学习 reframe vocabulary",
    "识别痛点与专业概念，只引入会改变行动或验证方式的术语，并用通俗语言解释。"),
 "principle-prove-it-works":("Prove It Works · 用真实证据验证","实测 验收 测试 证据 测量 刷新 证明 prove verification",
    "从实际入口检查正常路径和相关边界，记录结果。区分已执行的检查与仍待验证的内容。"),
 "principle-redesign-from-first-principles":("从第一性原理重审方案","第一性原理 瓶颈 提速 性能 数量级 first principles",
    "从必须保持的结果推导最小机制，测量真实瓶颈并与替代方案比较。保留基准与不变量。"),
 "principle-fix-root-causes":("先修根因","错误 排查 复现 偶发 失败 崩溃 重复 根因 root cause bug",
    "复现问题，区分触发条件与根因，针对根因修复并验证原复现和邻近行为。"),
 "correct":("Correct · 固化重复错误的教训","反复 总忘 又犯 错误 复发 每次 规则 correct constraint",
    "把教训落为可重复验证的最轻量约束，例如回归用例、数据校验或工作流检查。"),
 "principle-encode-lessons-in-structure":("把教训落实到结构","反复 防复发 校验 每次 日期 时区 structure",
    "用类型、校验或测试让失败模式变成可检测条件，优先修正在错误进入系统的边界。"),
 "poteto-mode":("Poteto Mode · 按任务选择流程","工作流 多步骤 规划 审查 风险 poteto workflow",
    "按任务类型和风险选择必要的澄清、执行和验证步骤，简单任务用短流程。"),
 "blast-radius":("评估改动影响面","重构 老功能 别改坏 保持 兼容 不动 影响面 refactor regression",
    "识别入口、调用者和必须不变的行为，把受影响边界对应到验证。"),
 "interrogate":("用反例检验方案","审查 检查 独立 风险 反例 边界 review counterexample",
    "按授权只读核查，给出证据、影响和优先级，区分已证实问题和未知。"),
 "teach":("Teach · 用例子讲懂","学习 新手 看不懂 举例 概念 解释 teach explain",
    "从读者基础和一个具体例子开始，解释术语并给一个可核对的小练习。"),
 "principle-experience-first":("从真实使用体验出发","界面 操作 新手 手机 可用 清楚 易用 experience usability",
    "先描述使用者从入口到结果的路径和障碍，再选最小实现。"),
 "principle-attack-the-premise":("检验问题的前提","第一性原理 提速 慢 优化 方案 前提 premise",
    "列出决定方案的假设和必须不变的约束，先检验最可能出错的前提。"),
 "unslop":("删掉冗余表达","精简 写作 文案 废话 更短 文章 concise writing",
    "保留读者用来理解、决策或行动的内容，删去重复和套话。"),
 "principle-minimize-reader-load":("减少阅读负担","文案 篇幅 简明 要点 简单 冗余 reader writing",
    "将结论和下一步放前面，保留核对事实所需的最少细节。"),
 "benchmark-checklist":("建立可比较的基准","性能 更快 很慢 八秒 P95 指标 基准 benchmark latency",
    "固定输入与环境并记录耗时和准确性。同条件复测，分开报告观察结果和改进目标。"),
}


def sha(value):
    return hashlib.sha256(value).hexdigest()


def fetch(url, limit=2_000_000):
    req = Request(url, headers={"User-Agent":"XvPromptStudio-source-verifier/2.0"})
    with urlopen(req, timeout=18) as response:
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.hostname not in {"poteto.fyi","codeload.github.com"}:
            raise ValueError("unexpected redirect")
        value = response.read(limit + 1)
    if len(value) > limit:
        raise ValueError("response too large")
    return value


def line(value, maximum=180):
    return " ".join(value.split())[:maximum]


def card(card_id, kind, en_title, title, triggers, mechanism, original, source, timestamp, checksum, **extra):
    return {"id":card_id, "kind":kind, "category":LABEL[kind], "title_en":en_title, "title_zh":title,
            "triggers":triggers, "keywords":triggers, "core_mechanism":mechanism, "verbatim_en":original,
            "zh_explanation":mechanism, "zh_summary":mechanism, "why_it_works":"", "when_to_use":"",
            "example_text":"", "anti_pattern":"", "source_url":source, "verified_at":timestamp, "sha256":checksum,
            **extra}


def pstack(revision, timestamp):
    archive = fetch("https://codeload.github.com/cursor/plugins/zip/" + revision, 100_000_000)
    prior = {row["id"]:row for row in json.loads((ROOT/"scripts/curriculum.json").read_text(encoding="utf-8"))}
    result = []
    seen = set()
    with ZipFile(BytesIO(archive)) as bundle:
        for name in sorted(bundle.namelist()):
            if "/pstack/" not in name:
                continue
            path = name.split("/pstack/", 1)[1]
            if path == "LICENSE":
                license_text = bundle.read(name)
            if not path.endswith(".md"):
                continue
            asset = Path(path)
            stem = asset.parent.name if asset.name == "SKILL.md" else asset.stem
            if stem.startswith("principle-") or "/principles/" in "/" + path:
                kind = "principle"
            elif "/playbooks/" in "/" + path or path.startswith("docs/guide/"):
                kind = "playbook"
            elif path.startswith("skills/") and asset.name == "SKILL.md":
                kind = "skill"
            else:
                continue
            card_id = LEGACY.get(stem, stem)
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", card_id):
                card_id = "pstack-" + sha(path.encode())[:16]
            if card_id in seen:
                card_id += "-" + sha(path.encode())[:8]
            seen.add(card_id)
            raw = bundle.read(name)
            original = raw.decode("utf-8")
            heading = re.search(r"(?m)^#\s+(.+)", original)
            original_title = line(heading.group(1) if heading else stem.replace("-", " "))
            legacy = prior.get(card_id, {})
            description = re.search(r"(?m)^description:\s*([^\n]+)", original)
            title, triggers, mechanism = METHODS.get(stem, (
                legacy.get("title_zh", original_title), legacy.get("keywords", stem.replace("-", " ")),
                legacy.get("zh_summary") or (line(description.group(1), 260) if description else "从该文件查看方法与操作条件。")
            ))
            row = card(card_id, kind, original_title, title, triggers, mechanism, original,
                       GITHUB+"blob/"+revision+"/pstack/"+path, timestamp, sha(raw),
                       source_type="primary_pstack", revision=revision)
            for key in ("why_it_works","when_to_use","example_text","anti_pattern"):
                row[key] = legacy.get(key, "")
            result.append(row)
    if b"MIT License" not in license_text or b"Lauren Tan" not in license_text:
        raise ValueError("pstack MIT license could not be verified")
    if len(result) < 40 or not set(prior).issubset(seen):
        raise ValueError("upstream omitted stable V1 entries: " + str(set(prior) - seen))
    mark_pstack_mirrors(result)
    return result, license_text


def mark_pstack_mirrors(rows):
    canonical = canonical_pstack_ids(rows)
    for row in rows:
        card_id = row["id"]
        row["canonical_id"] = canonical.get(card_id,card_id)
        row["routing"] = row["canonical_id"] == card_id


class Page(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.title, self.links, self.in_title = [], [], False
        self.feed(raw.decode("utf-8"))
    def handle_starttag(self, tag, attributes):
        if tag == "title":
            self.in_title = True
        href = dict(attributes).get("href")
        if tag == "a" and href:
            self.links.append(href)
    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
    def handle_data(self, value):
        if self.in_title:
            self.title.append(value)


def site(url, timestamp):
    try:
        raw = fetch(url)
        page = Page(raw)
    except (OSError, ValueError) as error:
        return None, {"url":url,"status":"unavailable","error":type(error).__name__,"http_status":getattr(error,"code",None)}
    title = line(" ".join(page.title).split(" · Lauren Tan")[0])
    slug = urlsplit(url).path.strip("/").replace("/", " ")
    section = slug.split(" ",1)[0]
    kind = {"prompts":"prompt","quotes":"quote","fix":"skill","glossary":"principle"}.get(section,"essay")
    triggers = slug.replace("-"," ") + " " + title
    mechanism = "本条为公开资料索引。应用其观点前，请在来源页查看上下文与引用的一手出处。"
    if "delusional" in slug:
        triggers += " 数量级 局部最优 挑战 改进 性能 10x"
        mechanism = "先明确不能牺牲的约束，再探索有挑战的改进目标，用基准与验证判定。目标倍数是待验证假设。"
    elif "vocabulary" in slug:
        triggers += " 术语 专业词 新手 模糊 词汇"
        mechanism = "准确命名问题能帮助搜索和判断。只引入与目标和验收有关的概念，并解释词义。"
    elif "restate" in slug:
        triggers += " 真实意图 复述 对齐"
        mechanism = "动手前用自己的话表达目标、限制与不确定处，并保留用户已有的明确要求。"
    links = sorted({urljoin(url, href) for href in page.links if urlsplit(urljoin(url, href)).hostname in {
        "x.com","www.youtube.com","youtu.be","github.com","www.latent.space","www.ycombinator.com"
    } and urlsplit(urljoin(url, href)).scheme == "https"})
    row = card("site-"+sha(url.encode())[:16],kind,"",title or "Poteto 资料索引",triggers,
               mechanism,"",url,timestamp,sha(raw),source_type="secondary_interpretation",
               routing=not mechanism.startswith("本条为"), primary_links=links[:25])
    return row, {"url":url,"status":"metadata_only","sha256":row["sha256"],"cited_links":links}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--revision",default=REVISION)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.revision):
        raise ValueError("expected a git commit SHA")
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    originals, license_text = pstack(args.revision,timestamp)
    xml = ElementTree.fromstring(fetch(SITE+"sitemap.xml"))
    urls = sorted({node.text for node in xml.findall(".//{*}loc") if node.text.startswith(SITE)
                   and urlsplit(node.text).path.strip("/").split("/",1)[0] not in {"en","zh-tw"}})
    with ThreadPoolExecutor(max_workers=10) as pool:
        rows = list(pool.map(lambda url: site(url,timestamp), urls))
    indexed = [row for row,_ in rows if row]
    site_audit = [row for _,row in rows]
    external = sorted({url for row in site_audit for url in row.get("cited_links",[]) if not url.startswith(GITHUB)})
    data = {"schema":2,"revision":args.revision,"entries":originals+indexed,
            "catalogs":[{"url":SITE+name,"source_type":"curated_reference"} for name in ("","prompts/","articles/","interviews/")]}
    payload = json.dumps(data,ensure_ascii=False,indent=2)+"\n"
    proof = ROOT/"build/.proof"
    proof.mkdir(parents=True,exist_ok=True)
    (proof/"kb_pack.json").write_text(payload,encoding="utf-8",newline="\n")
    (ROOT/"assets/seed_kb.json").write_text(payload,encoding="utf-8",newline="\n")
    (ROOT/"assets/PSTACK-LICENSE.txt").write_bytes(license_text)
    audit = {"revision":args.revision,"verified_at":timestamp,
             "primary":[{key:row[key] for key in ("id","source_url","kind","sha256","canonical_id","routing")} for row in originals],
             "catalogue":site_audit,"linked_external_not_independently_verified":external,
             "policy":"Exact pstack MIT text. Site metadata and original Xv editorial notes, without reproducing unlicensed prose or crediting unverified quotations."}
    (proof/"kb-audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"pstack {len(originals)} originals; Poteto {len(indexed)}/{len(urls)} canonical pages; {len(external)} linked external references")

if __name__ == "__main__":
    main()
