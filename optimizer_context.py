"""Optimization options, semantic routing and read-only Skill context."""
from html import escape
import json
from pathlib import Path
import re
import tempfile
import threading

from engine import text

DOMAINS = {"auto":"自动识别", "general":"通用任务", "coding":"编程开发",
           "writing":"写作表达", "image":"图像创作", "learning":"学习研究"}
INTENSITIES = ("light", "standard", "deep")
CONFIG_FIELDS = ("allow_methods", "local_first", "auto_match_skills", "preserve_intent", "low_cost_first", "include_strategy")
PREVIEW_SIGNALS = {
    "image":("壁纸","二次元","插画","图像","生图","构图","参考图","电脑桌面","画一张","anime","wallpaper","illustration","image"),
    "coding":("代码","编程","开发","数据库","网页","接口","重构","python","javascript","sql","api","bug"),
    "writing":("撰写","文案","邮件","通知","演讲","公告","写作","文章","article","email","copywriting"),
    "learning":("学习","研究","新手","零基础","讲懂","教程","概念","论文","learn","explain","research"),
}
FLOW_FALLBACK = [
    "用自然语言描述主体、动作、空间关系、构图、光线与色彩。",
    "参考图只负责用户指定的特征，每轮局部精修把改动和保护范围分别说明。",
]
RATIO = re.compile(r"(?<!\d)\d{1,3}\s*[:：]\s*\d{1,3}(?!\d)")
REQUIRED = re.compile(r"必须|只用|强制|一律|始终|\brequire[sd]?\b|\balways\b|\bmust\b", re.I)
OPTIONAL = re.compile(r"未指定|无指定|默认|可选|若无|没有指定|\bdefault\b|\bunless\b", re.I)


def options(payload=None, previous=None):
    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise ValueError("优化参数格式有误。")
    prior = previous or {}
    values = {}
    for field, choices, default in (("domain", DOMAINS, "auto"), ("intensity", INTENSITIES, "standard")):
        value = payload.get(field, prior.get(field, default))
        if not isinstance(value, str) or value not in choices:
            raise ValueError("请选择有效的任务领域与优化强度。")
        values[field] = value
    for field in CONFIG_FIELDS:
        value = payload.get(field, prior.get(field, field not in ("include_strategy","local_first","allow_methods")))
        if type(value) is not bool:
            raise ValueError("优化开关须为布尔值。")
        values[field] = value
    return values


def mentions(value, cue):
    if cue.isascii() and re.fullmatch(r"[a-z0-9][a-z0-9 _-]*", cue):
        return re.search(r"(?<![a-z0-9])" + re.escape(cue) + r"(?![a-z0-9])", value) is not None
    return cue in value


def hinted_domain(raw, target, domain):
    if domain != "auto":
        return domain
    if target == "google_flow":
        return "image"
    scores = {kind:sum(mentions(raw.casefold(), cue) for cue in cues) for kind, cues in PREVIEW_SIGNALS.items()}
    best = max(scores,key=scores.get)
    return best if scores[best] else "general"


def enabled_skills(store, config):
    return [row for row in store.list() if row["enabled"]] if store and config["auto_match_skills"] else []


def summary(item):
    return {"id":item["id"], "name":item["name"], "description":item["description"],
            "source":item["source"], "platform":item["metadata"].get("platform", "general"),
            "domain":item["metadata"].get("domain", "general")}


def preview(store, raw, target, config):
    from semantic import shortlist, augment
    items=enabled_skills(store,config)
    items,report=shortlist(store,items,raw,target) if config["auto_match_skills"] else (items,{})
    if config.get("local_first"):
        from local_route import route
        plan=augment(route(raw,target,config["domain"],items),report,items,target,config["domain"])
        return dict(domain=plan["domain"],matched_skills=[],preselected_skills=plan["selected"],
                    selection="local",semantic=report,discoverable_count=len(plan["selected"]),
                    notice="本地单轮 · "+DOMAINS[plan["domain"]]+" · "+plan["notice"]+f" · 省去目录约 {estimated_tokens(skill_catalog(items)) if items else 0} tokens（正文另计）")
    return dict(domain=hinted_domain(raw,target,config["domain"]),matched_skills=[],preselected_skills=[],
                selection="agent",semantic=report,discoverable_count=len(items),
                notice=f"Agent 可从 {len(items)} 项 Skill 中按语义自主发现，按需组合，也可直接优化。")


def skill_catalog(items):
    # Retrieval decides membership. Stable serialization avoids query-dependent permutations.
    rows=[]
    seen=set()
    for item in sorted(items,key=lambda row:row["id"]):
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        row={key:value for key,value in summary(item).items() if key!="source"}
        if row["name"]==row["id"]:
            del row["name"]
        row.update({k:item["metadata"][k][:320] for k in ("tags","examples") if item["metadata"].get(k)})
        rows.append(row)
    return "<available_skills>\n"+escape(json.dumps(rows,ensure_ascii=False,separators=(",",":")),quote=False)+"\n</available_skills>"


def estimated_tokens(value):
    # Provider-neutral approximation, kept separate from billed usage.
    ascii_bytes = sum(ord(ch)<128 for ch in value)
    return (ascii_bytes+3)//4 + len(value)-ascii_bytes


def skill_identity(item):
    return {key:item[key] for key in ("id","name")}


def _clone_flow(data):
    out = dict(data)
    if isinstance(out.get("verified"), dict):
        out["verified"] = {k: (list(v) if isinstance(v, list) else v) for k, v in out["verified"].items()}
    for k in ("practices", "unverified"):
        if isinstance(out.get(k), list):
            out[k] = list(out[k])
    return out


class FlowReference:
    def __init__(self, resources, directory):
        self.builtin = Path(resources) / "assets/platform_refs/google_flow.json"
        self.override = Path(directory) / "platform-refs/google_flow.json"
        self.lock = threading.Lock()
        self._cache_sig = None
        self._cache_val = None

    @staticmethod
    def validate(data):
        if not isinstance(data, dict) or data.get("platform") != "google_flow":
            raise ValueError("请选择 Google Flow 参考知识 JSON。")
        allowed = {"models","aspect_ratios","outputs","resolutions","thinking",
                   "default_model","default_outputs","default_resolution","default_thinking"}
        verified = data.get("verified", {})
        if not isinstance(verified, dict) or set(verified) - allowed:
            raise ValueError("Flow 已核实设置格式有误。")
        fields = {}
        for key in ("verified_at", "verified_source", "practice_source"):
            value = data.get(key, "")
            if not isinstance(value, str) or len(value) > 512:
                raise ValueError("Flow 参考知识来源字段无效。")
            fields[key] = value
        if verified and not fields["verified_source"].strip():
            raise ValueError("已核实设置须附来源。")
        for key in ("practices", "unverified"):
            value = data.get(key, [])
            if not isinstance(value, list) or len(value) > 16 or any(
                    not isinstance(v, str) or not 0 < len(v.strip()) <= 256 for v in value):
                raise ValueError("Flow 实践或待核实项目格式有误。")
            fields[key] = value
        for key, value in verified.items():
            values = [value] if key.startswith("default_") else value
            if not isinstance(values, list) or len(values) > 20 or any(
                    not isinstance(v, str) or not 0 < len(v.strip()) <= 80 or "\n" in v for v in values):
                raise ValueError("Flow 已核实设置字段无效。")
        for default, group in (("default_model","models"), ("default_outputs","outputs"),
                                ("default_resolution","resolutions"), ("default_thinking","thinking")):
            if default in verified and verified[default] not in verified.get(group, []):
                raise ValueError("Flow 默认设置须出现在对应选项中。")
        return {"platform":"google_flow", "verified":verified, **fields}

    def read(self):
        with self.lock:
            try:
                try:
                    st = self.override.stat()
                    path = self.override
                except OSError:
                    st = self.builtin.stat()
                    path = self.builtin
                sig = (str(path), st.st_mtime_ns, st.st_size)
                if self._cache_sig == sig and self._cache_val is not None:
                    return _clone_flow(self._cache_val)
                if st.st_size > 48 * 1024:
                    raise ValueError()
                data = self.validate(json.loads(path.read_text(encoding="utf-8-sig")))
                val = {**data, "status":"override" if path == self.override else "builtin"}
                self._cache_sig = sig
                self._cache_val = val
                return _clone_flow(val)
            except (OSError, ValueError, RecursionError):
                self._cache_sig = None
                self._cache_val = None
                return {"platform":"google_flow", "verified":{}, "status":"unavailable",
                        "practices":FLOW_FALLBACK, "unverified":["Google Flow 平台设置与使用限额"]}

    def update(self, data):
        prepared = self.validate(data)
        with self.lock:
            self.override.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.override.parent, delete=False) as output:
                path = Path(output.name)
            try:
                path.write_text(json.dumps(prepared, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
                path.replace(self.override)
            finally:
                path.unlink(missing_ok=True)
            self._cache_sig = None
            self._cache_val = None
        return {**prepared, "status":"override"}



def ratio_key(value):
    return re.sub(r"\s+", "", value).replace("：", ":")


def ratio_conflicts(raw, files):
    """Identify explicit ratio conflicts without changing the Skill bytes sent."""
    ratios = {ratio_key(match.group()) for match in RATIO.finditer(raw)}
    if len(ratios) != 1:
        return []
    wanted = next(iter(ratios))
    conflicts = []
    for (name,path), content in files.items():
        for line in content.splitlines():
            values = {ratio_key(match.group()) for match in RATIO.finditer(line)}
            if values and wanted not in values and REQUIRED.search(line) and not OPTIONAL.search(line):
                conflicts.append(f"{name} 的 {path} 要求 {'、'.join(sorted(values))}，用户明确要求 {wanted} 优先。")
    return list(dict.fromkeys(conflicts))[:8]


def platform_advisories(data, raw):
    checked = data.get("verified",{})
    pending = data.get("unverified",[])[:]
    if data.get("status") == "unavailable":
        pending.append("参考知识缺失或不可用，平台设置请以当前界面为准")
    for field,label in (("models","模型"),("resolutions","分辨率"),("outputs","输出数量"),("thinking","思考等级")):
        if not checked.get(field):
            pending.append(label+"选项")
    if any(ratio_key(value) not in checked.get("aspect_ratios",[]) for value in RATIO.findall(raw)):
        pending.append("当前 Flow 是否提供要求的画幅")
    return ["[待核实] "+item.removeprefix("[待核实]").strip() for item in dict.fromkeys(pending)]


def flow_strategy(value, data):
    if not isinstance(value,dict):
        return None
    verified = data.get("verified",{})
    result = {}
    for key,group,label in (("model","models","建议模型"),("resolution","resolutions","建议分辨率"),
                            ("outputs","outputs","输出数量"),("thinking","thinking","思考等级")):
        chosen = value.get(key)
        if isinstance(chosen,str) and chosen in verified.get(group,[]):
            result[label] = chosen
    for key,label in (("diagnostic","画面风险"),("composition","构图与光色"),("exploration","探索顺序"),
                      ("reference_roles","参考图分工"),("local_refinement","局部精修")):
        content = text(value.get(key),1200)
        if content:
            result[label] = content
    return result or None
