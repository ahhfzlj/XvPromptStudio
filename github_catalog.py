"""Read-only public GitHub catalog. No credentials, redirects, clones or executable files on disk."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import re
import time
from threading import Lock
from collections import OrderedDict
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, ProxyHandler, build_opener

from ai_providers import NoRedirect
from skills_store import (GITHUB_PART, MAX_FILE, MAX_FILES, MAX_PACKAGE, github_source,
                          path_parts, select_files, zip_files)


class CoreExhausted(ValueError):
    """Only a confirmed exhausted REST core quota allows archive fallback."""


_lock = Lock()
_pending = OrderedDict()
_core_until = 0


def _remember(repo, ref, snapshot):
    # A short handoff from path selection to review, not an update cache.
    with _lock:
        _pending[repo, ref] = time.monotonic()+90, snapshot
        _pending.move_to_end((repo, ref))
        if len(_pending) > 2:
            _pending.popitem(last=False)


def _take(repo, ref):
    with _lock:
        until, snapshot = _pending.pop((repo, ref), (0, None))
    return snapshot if until > time.monotonic() else None


def _reset_text(reset):
    return time.strftime("（本机时间 %H:%M:%S 后再试）", time.localtime(reset)) if reset else ""


def read(url, limit):
    global _core_until
    core = url.startswith("https://api.github.com/repos/")
    if core and _core_until > time.time():
        raise CoreExhausted("GitHub API 额度已用尽"+_reset_text(_core_until))
    try:
        req = Request(url, headers={"User-Agent": "XvPromptStudio"})
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=12) as response:
            data = response.read(limit+1)
            if len(data) > limit:
                raise ValueError("GitHub 响应超过限制。请选择更小的项目。")
            return data
    except HTTPError as exc:
        if exc.code in (403, 429):
            headers = exc.headers or {}
            reset = headers.get("X-RateLimit-Reset", "")
            reset = int(reset) if re.fullmatch("[0-9]{1,10}", reset) else 0
            if not time.time() < reset <= time.time()+86400:
                reset = 0
            if headers.get("Retry-After"):
                raise ValueError("GitHub 要求暂停请求，请稍后重试。"+_reset_text(reset)) from None
            if headers.get("X-RateLimit-Remaining") == "0":
                if core and headers.get("X-RateLimit-Resource","core") == "core":
                    _core_until = reset
                    raise CoreExhausted("GitHub API 额度已用尽"+_reset_text(reset)) from None
                raise ValueError("GitHub 查询额度已用尽"+_reset_text(reset)+"，请直接填写作者/项目名或完整链接。") from None
            raise ValueError(f"GitHub 拒绝请求或暂时限流（{exc.code}），请稍后再试。") from None
        if exc.code == 404:
            raise ValueError("找不到该公开项目、分支或文件。请核对名称。") from None
        raise ValueError(f"GitHub 服务返回 {exc.code}，请稍后再试。") from None
    except (OSError, HTTPException):
        raise ValueError("无法连接 GitHub，请检查网络后重试。") from None


def get(path):
    try:
        obj = json.loads(read("https://api.github.com"+path, MAX_PACKAGE))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("GitHub 响应格式异常。") from None
    if not isinstance(obj, dict):
        raise ValueError("GitHub 响应格式异常。")
    return obj


def raw(repo, sha, path):
    return read(f"https://raw.githubusercontent.com/{repo}/{sha}/"+quote(path), MAX_FILE)


def locator(query, ref=None):
    if not isinstance(query, str) or len(query)>1000:
        raise ValueError("请输入公开项目名或 GitHub 地址。")
    query = query.strip().rstrip("/")
    if not query.startswith("https://"):
        query = "https://github.com/"+query
    if query.endswith(".git") and query.count("/") == 4:
        query = query[:-4]
    if "/blob/" in query and query.endswith("/SKILL.md"):
        query = query.replace("/blob/", "/tree/", 1)[:-9]
    source, _, folder = github_source(query, ref)
    parts = source.split("/")[3:]
    repo = "/".join(parts[:2])
    ref = ref or (parts[3] if len(parts)>2 else None)
    if ref is not None and (not isinstance(ref,str) or not ref or len(ref)>200 or
            any(not GITHUB_PART.fullmatch(p) or p in (".","..") for p in ref.split("/"))):
        raise ValueError("分支名无效。")
    return repo, ref, "/".join(folder)


def projects(query, ref=None):
    if not isinstance(query,str) or not query.strip():
        raise ValueError("请输入项目名。")
    query = query.strip()
    if "/" in query:
        repo, ref, folder = locator(query, ref)
        return [{"repo":repo, "ref":ref, "folder":folder}]
    if not GITHUB_PART.fullmatch(query) or query in (".",".."):
        raise ValueError("请输入项目名、作者/项目名或 GitHub 地址。")
    data = get("/search/repositories?"+urlencode({"q":query+" in:name is:public","per_page":30}))
    rows = []
    for item in data.get("items", []):
        if not isinstance(item,dict) or item.get("private") or not item.get("full_name"):
            continue
        repo, branch, folder = locator(item["full_name"], ref or item.get("default_branch"))
        rows.append({"repo":repo,"ref":branch,"folder":folder})
    if not rows:
        raise ValueError("没有找到公开项目。可尝试输入作者/项目名。")
    return sorted(rows,key=lambda x:x["repo"].split("/")[-1].lower()!=query.lower())


def tree(repo, ref):
    repo, ref, _ = locator(repo, ref)
    if not ref:
        ref = get("/repos/"+repo).get("default_branch")
        if not ref:
            raise ValueError("未找到默认分支。")
        locator(repo, ref)
    obj = get("/repos/"+repo+"/git/trees/"+quote(ref, safe="")+"?recursive=1")
    if obj.get("truncated") or not isinstance(obj.get("tree"),list):
        raise ValueError("仓库文件目录不完整，请改用本地文件夹导入。")
    sha = obj.get("sha","")
    if not re.fullmatch("[a-f0-9]{40}",sha):
        raise ValueError("GitHub 目录版本无效。")
    return ref, sha, obj["tree"]


def _archive(repo, ref, reason):
    # repo and ref have already passed locator(). Never follow redirects.
    target = "HEAD" if not ref or ref=="HEAD" else (
        ref if re.fullmatch("[0-9a-f]{40}",ref) else "refs/heads/"+quote(ref,safe="/"))
    try:
        data = read(f"https://codeload.github.com/{repo}/zip/{target}", MAX_PACKAGE)
        sha, paths = zip_files(data, github=True, catalog=True)
        if target == sha or not re.fullmatch("[0-9a-f]{40}",target):
            return sha, paths, data
        raise ValueError("GitHub ZIP 与所选提交不一致。")
    except ValueError as exc:
        raise ValueError(f"{reason}。官方 ZIP 读取失败：{exc} 可改用本地技能文件夹导入。") from None


def _from_zip(repo, ref, path, snapshot):
    sha, paths, data = snapshot
    if path not in paths:
        raise ValueError("原位置已没有 SKILL.md；未修改本地技能。")
    folder = path_parts(path)[:-1]
    files = zip_files(data, folder, github=True)
    branch = ref or "HEAD"
    return {"repo":repo,"ref":branch,"path":path,"commit":sha,
            "url":f"https://github.com/{repo}/tree/{sha}/"+quote("/".join(folder))},files


def choices(query, ref, folder):
    repo, ref, _ = locator(query, ref)
    prefix = "/".join(path_parts(folder))+"/" if folder else ""
    try:
        ref, version, rows = tree(repo, ref)
    except CoreExhausted as reason:
        snapshot = _archive(repo, ref, reason)
        paths = [p for p in snapshot[1] if p.startswith(prefix)]
        if not paths:
            raise ValueError("这个位置没有找到 SKILL.md，请检查项目或分支。")
        ref = ref or "HEAD"
        _remember(repo, ref, ("zip",snapshot))
        return {"repo":repo,"ref":ref,"paths":paths,"archive":True,"notice":str(reason)}
    _remember(repo, ref, ("api",(ref,version,rows)))
    paths = [r["path"] for r in rows if r.get("type")=="blob" and
             r.get("mode") in ("100644","100755") and r["path"].startswith(prefix)
             and r["path"].split("/")[-1]=="SKILL.md"]
    if not paths:
        raise ValueError("这个位置没有找到 SKILL.md，请检查项目或分支。")
    return {"repo":repo,"ref":ref,"paths":sorted(paths)}


def fetch(query, ref, path):
    repo, ref, _ = locator(query, ref)
    parts = path_parts(path)
    if parts[-1]!="SKILL.md":
        raise ValueError("请选择 SKILL.md。")
    prefix = path[:-8]
    cached = _take(repo, ref) or (None if ref else _take(repo, "HEAD"))
    if cached and cached[0]=="zip":
        return _from_zip(repo,ref,path,cached[1])
    try:
        ref, version, rows = cached[1] if cached else tree(repo,ref)
    except CoreExhausted as reason:
        return _from_zip(repo,ref,path,_archive(repo,ref,reason))
    entries = []
    for row in rows:
        name = row["path"]
        if not name.startswith(prefix) or row.get("type")=="tree":
            continue
        if row.get("type")!="blob" or row.get("mode") not in ("100644","100755"):
            raise ValueError("技能目录包含链接或子模块，已停止导入。")
        key = path_parts(name[len(prefix):])
        size = row.get("size")
        if type(size)!=int or not 0<=size<=MAX_FILE:
            raise ValueError("技能目录含超过 1 MB 的文件或未知大小的文件："+name)
        entries.append((key,name,size))
    if not any(name==path for _,name,_ in entries):
        raise ValueError("原位置已没有 SKILL.md；未修改本地技能。")
    if len(entries)>MAX_FILES or sum(e[2] for e in entries)>MAX_PACKAGE:
        raise ValueError("所选技能目录超过 128 个文件或 8 MB；可改为本地导入。")
    if len(set(name.casefold() for _,name,_ in entries))!=len(entries):
        raise ValueError("技能目录含重复文件。")
    # GitHub may echo a commit SHA for a tree requested by branch. Resolve it
    # and require the matching root tree before reading any raw blobs.
    try:
        commit = get("/repos/"+repo+"/commits/"+quote(ref,safe=""))
    except CoreExhausted as reason:
        return _from_zip(repo,ref,path,_archive(repo,ref,reason))
    sha = commit.get("sha","")
    if (not re.fullmatch("[a-f0-9]{40}",sha) or
            version not in (sha,commit.get("commit",{}).get("tree",{}).get("sha"))):
        raise ValueError("预览期间分支已变化，请重试。")
    deadline = time.monotonic()+65

    def load(entry):
        key, name, size = entry
        if time.monotonic()>deadline:
            raise ValueError("GitHub 下载超时，请稍后再试。")
        content = raw(repo,sha,name)
        if len(content)!=size:
            raise ValueError("GitHub 文件长度不符，请重试。")
        return key,content

    with ThreadPoolExecutor(max_workers=5) as pool:
        files = select_files(dict(pool.map(load,entries)))
    return {"repo":repo,"ref":ref,"path":path,"commit":sha,
            "url":f"https://github.com/{repo}/tree/{ref}/"+quote(prefix.rstrip("/"))},files
