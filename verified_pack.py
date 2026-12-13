"""Verify a user-selected knowledge pack against its public, pinned MIT source."""
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

from ai_providers import NoRedirect

PINNED = re.compile(r"https://github\.com/cursor/plugins/blob/([a-f0-9]{40})/pstack/([a-zA-Z0-9_./-]+\.md)")
ACCEPTED = ("skills/","playbooks/","principles/","docs/guide/")
LEGACY = {"principle-prove-it-works":"prove","principle-experience-first":"experience",
          "principle-attack-the-premise":"premise","02-poteto-mode":"guide-workflow"}
MAX_SIZE = 100_000_000


def canonical_pstack_ids(rows):
    """Map a platform mirror to the root card without rewriting either card's identity."""
    groups = {}
    for row in rows:
        if row["source_type"] != "primary_pstack":
            continue
        source = PINNED.fullmatch(row["source_url"])
        if source:
            path = source[2]
            groups.setdefault(path.removeprefix("claude-code/"), []).append((path, row["id"]))
    return {card_id: min(members, key=lambda member: (member[0] != path, member[1]))[1]
            for path, members in groups.items() for _, card_id in members}


def upstream_rows(pack, existing):
    revision=pack.get("revision")
    if not isinstance(revision,str) or not re.fullmatch(r"[a-f0-9]{40}",revision):
        raise ValueError("知识包缺少可核验的 Git 提交号。")
    selected=[]
    for row in pack["entries"]:
        if row.get("source_type")!="primary_pstack":
            continue
        got=PINNED.fullmatch(row.get("source_url",""))
        if not got or got[1]!=revision or not got[2].removeprefix("claude-code/").startswith(ACCEPTED) or ".." in got[2].split("/"):
            raise ValueError("知识包的 pstack 路径与固定版本不一致。")
        path=PurePosixPath(got[2])
        stem=path.parent.name if path.name=="SKILL.md" else path.stem
        expected=LEGACY.get(stem,stem)
        checksum=sha256(str(path).encode()).hexdigest()
        allowed={expected,expected+"-"+checksum[:8],"pstack-"+checksum[:16]}
        current=existing.get(row["id"])
        if row["id"] not in allowed or (current and current["source_type"]=="primary_pstack" and
                current["source_url"].split("/pstack/")[-1]!=got[2]):
            raise ValueError("知识包条目编号与一手文件不对应。")
        if current and current["source_url"]==row["source_url"] and current["sha256"]==row["sha256"]:
            continue
        selected.append((row,got[2],current))
    if not selected:
        return {}
    request=Request("https://codeload.github.com/cursor/plugins/zip/"+revision,
                    headers={"User-Agent":"XvPromptStudio-verified-knowledge/2.0"})
    try:
        opener=build_opener(ProxyHandler({}),NoRedirect())
        with opener.open(request,timeout=28) as response:
            data=response.read(MAX_SIZE+1)
        if len(data)>MAX_SIZE:
            raise ValueError("pstack 源文件压缩包异常。")
        result={}
        with ZipFile(BytesIO(data)) as archive:
            root="plugins-"+revision+"/pstack/"
            license_text=archive.read(root+"LICENSE")
            if b"MIT License" not in license_text or b"Lauren Tan" not in license_text:
                raise ValueError("未核验到适用的 MIT 许可证。")
            for row,path,current in selected:
                raw=archive.read(root+path)
                if sha256(raw).hexdigest()!=row["sha256"] or raw.decode("utf-8")!=row["verbatim_en"]:
                    raise ValueError("知识包的英文原文与官方固定版本不一致。")
                slug=PurePosixPath(path).parent.name if path.endswith("/SKILL.md") else PurePosixPath(path).stem
                kind="principle" if slug.startswith("principle-") or "principles/" in path else (
                    "playbook" if "playbooks/" in path or path.startswith("docs/guide/") else "skill")
                kind_labels={"principle":"原则","playbook":"工作流","skill":"技能"}
                cached=current if current and current["source_type"]=="primary_pstack" else {}
                method=cached.get("core_mechanism") or "此条为已核验的 pstack 原文。请在知识库中阅读使用条件。"
                from db import now
                result[row["id"]]={
                    "id":row["id"],"kind":kind,"category":kind_labels[kind],"title_en":slug,"title_zh":cached.get("title_zh",slug),
                    "triggers":cached.get("triggers",slug),"core_mechanism":method,"zh_explanation":method,
                    "keywords":cached.get("keywords",slug),"zh_summary":method,"verbatim_en":row["verbatim_en"],
                    "source_type":"primary_pstack","source_url":row["source_url"],
                    "verified_at":now(),"sha256":row["sha256"],"revision":revision,
                    "why_it_works":cached.get("why_it_works",""),"when_to_use":cached.get("when_to_use",""),
                    "example_text":cached.get("example_text",""),"anti_pattern":cached.get("anti_pattern",""),
                    "routing":bool(cached) and cached.get("routing",True)
                }
        return result
    except (OSError,BadZipFile,KeyError,UnicodeError):
        raise ValueError("读取官方归档失败。可先离线导入为待核验的索引。") from None
