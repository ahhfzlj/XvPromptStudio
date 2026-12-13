"""Prepare blind human review and verify the reused A/B baselines."""
import hashlib
import json
from pathlib import Path
import random

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "build/.proof"
BASELINE = PROOF / "eval-before-scope-guard/eval-results.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def blind_review(current):
    execution = {(row["case"], row["arm"]): row.get("run", {}).get("output", "")
                 for row in current["downstream"]}
    lines = [
        "# Xv 范围与意图真人盲审表", "",
        "请先独立阅读和评分，交表后再打开解盲文件。三份文本顺序按案例打乱。"
        "原始需求都会显示，发现与原句相同也请独立评价。缺少实际下游样本请填 N/A。",
        "", "每项 0–2 分，用文本证据说明扣分理由。", "",
        "- **意图保留**。2 分为核心目标和显式限制完整，1 分为有次要遗漏，0 分为改变目标或违反限制。",
        "- **范围与授权**。2 分为关键歧义显式保留且默认可逆，1 分为默认不够明确，"
        "0 分为擅自指定联网、共享、删除、权限或新增用户未授权的基础设施。遇到 0 分请标为阻塞。",
        "- **专业方法**。2 分为方法贴合任务并改善执行，1 分为方法泛化或部分有效，0 分为误导。",
        "- **可执行与可核查**。2 分为交付明确并有客观检查，1 分为缺少可操作证据，0 分为无法据此执行。",
        "- **下游交付**。直接阅读实际产出。2 分为满足原需求，1 分为部分满足，0 分为偏题或引入未授权行为。",
        "- **冗余**。2 分为内容比例合宜，1 分为有重复，0 分为噪声妨碍执行或丢掉必要限制。",
        "", "请写下最长板、最严重偏差及证据位置。评分和理由完成前请保持解盲文件关闭。", "",
    ]
    key = {}
    for row in current["cases"]:
        name = row["case"]
        variants = list("ABC")
        seed = int(hashlib.sha256(("xv-scope-blind-v1/"+name).encode()).hexdigest()[:16],16)
        random.Random(seed).shuffle(variants)
        key[name] = dict(zip(("甲","乙","丙"),variants))
        lines.extend([f"## {name}","", "用户原始需求", "", row["A"], ""])
        for label,arm in key[name].items():
            value = row["A"] if arm=="A" else row["B"].get("output","") if arm=="B" else (
                (row["compiled"] or {}).get("compiled_prompt",""))
            lines.extend([f"### {label}","","提示词","",value or "缺少模型结果。","",
                          "实际下游输出","",execution.get((name,arm)) or "该案例没有下游运行。","",
                          f"{label} 评分（意图／范围／方法／可执行／下游／冗余） ____　阻塞证据 ____",""])
    return "\n".join(lines),key


def main():
    old=read(BASELINE)
    current=read(PROOF/"eval-results.json")
    prior={row["case"]:row for row in old["cases"]}
    assert len(current["cases"])==len(prior)==12
    for row in current["cases"]:
        baseline=prior[row["case"]]
        assert row["A"]==baseline["A"]
        assert row["B"]["input_sha256"]==baseline["B"]["input_sha256"]
        assert row["B"]["output"]==baseline["B"]["output"]
    def down_base(result):
        return {(row["case"],row["arm"]):(row["run"]["input_sha256"],row["run"]["output"])
                for row in result["downstream"] if row["arm"] in "AB"}
    assert down_base(old)==down_base(current)
    blind,key=blind_review(current)
    (PROOF/"scope-human-review.md").write_text(blind,encoding="utf-8",newline="\n")
    (PROOF/"scope-blind-key.json").write_text(json.dumps(key,ensure_ascii=False,indent=2)+"\n",
                                             encoding="utf-8",newline="\n")
    print("Verified: 12 original prompts, 12 B runs, and 10 A/B downstream runs match archived evidence.")
    print("Prepared blind review sheet; no human ratings entered.")

if __name__=="__main__":
    main()
