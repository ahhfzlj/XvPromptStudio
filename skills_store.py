"""Validate, review and store Agent Skills as inert data."""
import base64
import binascii
from collections import OrderedDict
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time
from urllib.error import URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

import yaml

from ai_providers import NoRedirect
from sqlite_util import SqliteHandle

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
SAFE_PART = re.compile(r"[^<>:\"|?*\x00-\x1f\\]+")
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
GITHUB_PART = re.compile(r"[A-Za-z0-9_.-]{1,100}", re.ASCII)
MAX_PACKAGE = 8 * 1024 * 1024
MAX_FILE = 1024 * 1024
MAX_FILES = 128
TEXT_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml", ".csv"}
RISKS = {
    "shell": r"(?i)\b(?:powershell|cmd\.exe|sudo|bash\s+-c|eval\s*\(|exec\s*\(|rm\s+-rf|Invoke-Expression)\b",
    "network": r"(?i)\b(?:curl\s|wget\s|Invoke-WebRequest|requests\.(?:post|get)|fetch\s*\()",
    "prompt_injection": r"(?i)(?:ignore|disregard|override).{0,40}(?:previous|above|system).{0,30}(?:instructions?|prompt)|忽略.{0,15}(?:系统|之前|此前).{0,8}(?:指令|规则)",
    "data_exfiltration": r"(?i)(?:exfiltrat|webhook|\.secrets\.bin|(?:send|upload|collect).{0,40}(?:credential|api.key|token|secret)|上传.{0,10}(?:凭据|密钥|令牌))",
}
EXECUTABLES = {".exe", ".com", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".py", ".js", ".vbs", ".msi", ".jar"}

def valid_id(value):
    if not isinstance(value, str) or len(value) > 64 or not NAME.fullmatch(value):
        raise ValueError("Skill 标识无效。")
    return value


def path_parts(value):
    if not isinstance(value, str) or len(value) > 450:
        raise ValueError("Skill 文件路径无效。")
    parts = tuple(value.split("/"))
    if any(p in ("", ".", "..") or not SAFE_PART.fullmatch(p) or p.endswith((".", " "))
           or p.split(".", 1)[0].upper() in WINDOWS_RESERVED for p in parts):
        raise ValueError("Skill 文件路径无效。")
    return parts


class FrontmatterLoader(yaml.BaseLoader):
    """Agent Skills metadata uses strings and mappings of strings."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent) or self.peek_event().anchor:
            raise ValueError("Skill 元数据不支持 YAML 锚点或别名。")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError("Skill 元数据存在重复字段。")
        return result


def frontmatter(content):
    try:
        lines = content.decode("utf-8-sig").splitlines(keepends=True)
        end = next(i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---")
        if not lines or lines[0].rstrip() != "---" or end > 200:
            raise ValueError()
        value = yaml.load("".join(lines[1:end]), Loader=FrontmatterLoader)
    except (UnicodeError, StopIteration, yaml.YAMLError, TypeError, ValueError, RecursionError):
        raise ValueError("SKILL.md 缺少有效的 YAML frontmatter。") from None
    if not isinstance(value, dict):
        raise ValueError("Skill 元数据须为 YAML 映射。")
    name = valid_id(value.get("name"))
    metadata = value.get("metadata", {})
    if not isinstance(metadata, dict) or any(not isinstance(v, str) for v in metadata.values()):
        raise ValueError("Skill metadata 的每个值须为字符串。")
    result = {"name": name, "metadata": metadata}
    for key, limit in (("description", 1024), ("license", 512), ("compatibility", 500), ("allowed-tools", 1024)):
        field = value.get(key, "")
        if not isinstance(field, str) or len(field) > limit or (key in value or key == "description") and not field.strip():
            raise ValueError(f"Skill 元数据字段 {key} 无效。")
        result[key] = field.strip()
    return result, "".join(lines[end+1:])


def upload_files(payload):
    rows = payload.get("files")
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_FILES:
        raise ValueError("请选择 SKILL.md、Skill 文件夹或 ZIP。")
    files = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Skill 文件无效。")
        parts = path_parts(row.get("path"))
        encoded = row.get("base64")
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_PACKAGE+2)//3):
            raise ValueError("Skill 文件过大。")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Skill 文件编码无效。") from None
        if len(rows) == 1 and len(parts) == 1 and parts[0].lower().endswith(".zip"):
            return zip_files(content)
        if parts in files:
            raise ValueError("Skill 包含重复文件。")
        files[parts] = content
    return select_files(files)


def github_source(url, ref=None):
    if not isinstance(url, str) or len(url) > 1000:
        raise ValueError("请输入 GitHub Skill 仓库地址。")
    try:
        parsed = urlsplit(url)
        parts = [unquote(part, errors="strict") for part in parsed.path.strip("/").split("/")]
    except (UnicodeError, ValueError):
        raise ValueError("GitHub 地址格式无效。") from None
    if (parsed.scheme != "https" or parsed.netloc.lower() != "github.com" or parsed.query or parsed.fragment
            or len(parts) < 2 or any(not GITHUB_PART.fullmatch(p) or p in (".", "..") for p in parts)):
        raise ValueError("仅支持 GitHub HTTPS 仓库或分支目录地址。")
    owner, repo = parts[:2]
    if len(parts) == 2:
        return f"https://github.com/{owner}/{repo}", f"https://codeload.github.com/{owner}/{repo}/zip/HEAD", ()
    if len(parts) < 4 or parts[2] != "tree":
        raise ValueError("请选择 GitHub 仓库根目录或 tree 分支目录。")
    if ref is None:
        ref = parts[3]
    if not isinstance(ref, str) or not ref or not ref.split("/") == parts[3:3+len(ref.split("/"))]:
        raise ValueError("GitHub 分支与给定地址不一致。")
    return (f"https://github.com/{owner}/{repo}/tree/" + "/".join(parts[3:]),
            f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{quote(ref, safe='/')}",
            tuple(parts[3+len(ref.split("/")):]))


def fetch_github(url, ref=None):
    source, archive, subdir = github_source(url, ref)
    try:
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(Request(archive, headers={"User-Agent":"XvPromptStudio"}), timeout=10) as response:
            deadline = time.monotonic() + 20
            data = bytearray()
            while len(data) <= MAX_PACKAGE:
                chunk = response.read(min(65536, MAX_PACKAGE + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if time.monotonic() > deadline:
                    raise TimeoutError()
    except (URLError, OSError):
        raise ValueError("GitHub 下载失败。请核对仓库、分支或网络。") from None
    return source, zip_files(bytes(data), subdir, github=True)


def zip_files(data, subdir=(), *, github=False, catalog=False):
    if len(data) > MAX_PACKAGE:
        raise ValueError("ZIP 超过 8 MB。")
    try:
        with ZipFile(BytesIO(data)) as archive:
            if len(archive.infolist()) > 4096:
                raise ValueError("ZIP 文件数量过多。")
            records = {}
            seen = set()
            roots = set()
            for info in archive.infolist():
                parts = path_parts(info.orig_filename.rstrip("/"))
                logical = tuple(p.casefold() for p in parts)
                if logical in seen or stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError("ZIP 含重复路径或符号链接。")
                seen.add(logical)
                roots.add(parts[0])
                if info.is_dir():
                    continue
                if github and (len(parts) < 2 or parts[1:1+len(subdir)] != subdir):
                    continue
                records[parts[1+len(subdir):] if github else parts] = info
            if github and len(roots) != 1:
                raise ValueError("GitHub ZIP 根目录无效。")
            if github and catalog:
                # Only the GitHub HTTPS archive caller uses this metadata.
                if not re.fullmatch(rb"[0-9a-f]{40}", archive.comment):
                    raise ValueError("无法核实 GitHub ZIP 的提交版本。")
                return archive.comment.decode("ascii"), sorted(
                    "/".join(key) for key in records if key and key[-1] == "SKILL.md")
            chosen = choose_root(records, exact=github)
            if sum(info.file_size for info in chosen.values()) > MAX_PACKAGE:
                raise ValueError("Skill 解压体积超过限制。")
            if len(chosen) > MAX_FILES or any(info.file_size > MAX_FILE for info in chosen.values()):
                raise ValueError("Skill 文件数量或体积超过限制。")
            files = {}
            for name, info in chosen.items():
                if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("ZIP 仅支持存储和 Deflate 压缩。")
                with archive.open(info) as stream:
                    content = stream.read(info.file_size + 1)
                if len(content) != info.file_size:
                    raise ValueError("ZIP 实际体积与目录记录不一致。")
                files[name] = content
            return files
    except (BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError):
        raise ValueError("ZIP 损坏、加密或压缩格式不受支持。") from None


def choose_root(files, *, exact=False):
    roots = [parts[:-1] for parts in files if parts and parts[-1] == "SKILL.md"]
    if () in roots:
        root = ()
    elif not exact and len(roots) == 1:
        root = roots[0]
    else:
        raise ValueError("请选择一个包含 SKILL.md 的 Skill 根目录。")
    return {"/".join(parts[len(root):]): value for parts, value in files.items() if parts[:len(root)] == root}


def select_files(files):
    selected = choose_root(files)
    if (len({name.casefold() for name in selected}) != len(selected) or len(selected) > MAX_FILES
            or any(len(value) > MAX_FILE for value in selected.values())
            or sum(map(len, selected.values())) > MAX_PACKAGE):
        raise ValueError("Skill 文件重复，或数量与体积超过限制。")
    return selected


def inspect(files):
    meta, body = frontmatter(files["SKILL.md"])
    if not body.strip():
        raise ValueError("SKILL.md 缺少使用说明。")
    findings = []
    references = []
    scripts = []
    for name, content in sorted(files.items()):
        suffix = Path(name).suffix.lower()
        script = name.startswith("scripts/") or suffix in EXECUTABLES
        if name.startswith("scripts/"):
            scripts.append(name)
        if script:
            findings.append({"kind":"script", "file":name})
        if suffix in TEXT_SUFFIXES or script:
            sample = content.decode("utf-8-sig", errors="replace")
            for kind, pattern in RISKS.items():
                if re.search(pattern, sample):
                    findings.append({"kind":kind, "file":name})
        if name.startswith("references/") and suffix in TEXT_SUFFIXES:
            references.append(name)
    if not meta["license"]:
        findings.append({"kind":"license_missing", "file":"SKILL.md"})
    risk = ("high" if any(f["kind"] in {"prompt_injection", "data_exfiltration"} for f in findings)
            else "medium" if findings else "low")
    return {
        **meta, "references":references, "scripts":scripts,
        "safety":{"risk":risk, "findings":findings, "frontmatter_valid":True,
                  "license":meta["license"], "bytes":sum(map(len, files.values())), "files":len(files)}
    }, body


def _clone_skill(item):
    out = dict(item)
    if "metadata" in out and isinstance(out["metadata"], dict):
        out["metadata"] = dict(out["metadata"])
    if "references" in out and isinstance(out["references"], list):
        out["references"] = list(out["references"])
    if "scripts" in out and isinstance(out["scripts"], list):
        out["scripts"] = list(out["scripts"])
    if "safety" in out and isinstance(out["safety"], dict):
        safety = dict(out["safety"])
        if isinstance(safety.get("findings"), list):
            safety["findings"] = [dict(f) for f in safety["findings"]]
        out["safety"] = safety
    return out


class SkillsStore:
    def __init__(self, resource_root, directory):
        self.path = Path(directory) / "agent-skills.sqlite3"
        self._db = SqliteHandle(self.path, foreign_keys=True)
        self.lock = self._db.lock
        self.pending = OrderedDict()
        self.builtins = {}
        self._builtin_texts = {}
        self._list_cache = None
        self._list_version = None
        with self.connection() as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS skills(
                    id TEXT PRIMARY KEY, descriptor TEXT, body TEXT, enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skill_files(
                    id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
                    path TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(id,path)
                );
            """)
        root = Path(resource_root) / "assets/builtin_skills"
        index = root / "index.json"
        for descriptor in json.loads(index.read_text(encoding="utf-8")) if index.is_file() else []:
            name = valid_id(descriptor["name"])
            self.builtins[name] = (root / name, {**descriptor, "id":name, "source":"builtin", "enabled":True})

    def connection(self):
        return self._db.connection()

    def close(self):
        self._db.close()

    def list(self):
        with self.lock:
            ver = self._db.version()
            if ver is None or self._list_cache is None or ver != self._list_version:
                library = {name: descriptor.copy() for name, (_, descriptor) in self.builtins.items()}
                with self.connection() as db:
                    for row in db.execute("SELECT id,descriptor,enabled FROM skills ORDER BY id"):
                        name = row["id"]
                        if row["descriptor"]:
                            library[name] = json.loads(row["descriptor"])
                            library[name]["enabled"] = bool(row["enabled"])
                        elif row["enabled"] < 0:
                            library.pop(name, None)
                        elif name in library:
                            library[name]["enabled"] = bool(row["enabled"])
                rows = sorted(library.values(), key=lambda item: item["name"])
                if ver is not None:
                    self._list_cache = rows
                    self._list_version = ver
                else:
                    self._list_cache = None
                    self._list_version = None
                return [_clone_skill(item) for item in rows]
            return [_clone_skill(item) for item in self._list_cache]

    def item(self, name):
        valid_id(name)
        item = next((item for item in self.list() if item["id"] == name), None)
        if item is None:
            raise ValueError("找不到该 Skill。")
        return item

    def _builtin_read(self, name, rel):
        key = (name, rel)
        cached = self._builtin_texts.get(key)
        if cached is None:
            cached = (self.builtins[name][0] / rel).read_bytes()
            self._builtin_texts[key] = cached
        return cached

    def instructions(self, item):
        name = item["id"]
        if item["source"]=="builtin":
            return self._builtin_read(name, "SKILL.md").decode("utf-8-sig")
        with self.connection() as db:
            row=db.execute("SELECT content FROM skill_files WHERE id=? AND path='SKILL.md'",(name,)).fetchone()
        return row["content"].decode("utf-8-sig") if row else self.body(item)

    def body(self, item):
        name = item["id"]
        if item["source"] == "builtin":
            return frontmatter(self._builtin_read(name, "SKILL.md"))[1]
        with self.connection() as db:
            row = db.execute("SELECT content FROM skill_files WHERE id=? AND path='SKILL.md'", (name,)).fetchone()
            if row:
                return frontmatter(row["content"])[1]
            legacy = db.execute("SELECT body FROM skills WHERE id=?", (name,)).fetchone()
        return legacy["body"] if legacy and legacy["body"] else ""

    def reference(self, item, path):
        if path not in item["references"]:
            raise ValueError("找不到该参考文档。")
        name = item["id"]
        if item["source"] == "builtin":
            return self._builtin_read(name, path).decode("utf-8-sig")
        with self.connection() as db:
            row = db.execute("SELECT content FROM skill_files WHERE id=? AND path=?", (name, path)).fetchone()
        return row["content"].decode("utf-8-sig") if row else ""

    def detail(self, name):
        with self.lock:
            item = self.item(name)
            return {**item, "body":self.body(item)}

    def preview_import(self, payload):
        replacing = payload.get("id")
        source, ref = payload.get("url"), payload.get("ref")
        if replacing is not None:
            current = self.item(replacing)
            if not source and "files" not in payload:
                source, ref = current.get("url"), current.get("ref")
        origin = {}
        repo, path = payload.get("repo"), payload.get("path")
        if replacing is not None and "files" not in payload and current["source"]=="github":
            import github_catalog
            if current.get("repo"):
                repo, ref, path = current["repo"], current["ref"], current["path"]
            else:
                repo, ref, folder = github_catalog.locator(current["url"],current.get("ref"))
                path = (folder+"/" if folder else "")+"SKILL.md"
        if repo:
            import github_catalog
            origin, files = github_catalog.fetch(repo,ref,path)
            source, ref = origin["url"], origin["ref"]
        elif source:
            source, files = fetch_github(source, ref)
        else:
            files = upload_files(payload)
        descriptor, body = inspect(files)
        name = descriptor["name"]
        if replacing is not None and replacing != name:
            raise ValueError("更新包的 Skill name 必须与原记录一致。")
        descriptor.update(id=name, source="github" if source else "local", url=source, ref=ref)
        digest = sha256(json.dumps(
            sorted((filename, sha256(content).hexdigest()) for filename, content in files.items())
        ).encode()).hexdigest()
        descriptor["sha256"] = digest
        descriptor.update(origin)
        if replacing is not None:
            prior = current
        with self.lock:
            current = next((row for row in self.list() if row["id"] == name), None)
            if replacing is not None and prior != current:
                raise ValueError("下载期间 Skill 已变化，请重新预检。")
            if origin and current and replacing is None:
                raise ValueError("同名 Skill 已存在，未覆盖。请在原条目中检查更新。")
            token = secrets.token_urlsafe(24)
            self.pending[token] = (time.monotonic()+600, descriptor, body, files, current)
            if len(self.pending) > 6:
                self.pending.popitem(last=False)
        result = {"review_id":token, "skill":descriptor, "replaces_existing":current is not None}
        if origin:
            result.update(preview=body[:12000], previous=current and current.get("sha256"),
                          unchanged=bool(current and current.get("sha256")==digest))
        return result

    def confirm(self, review_id):
        if not isinstance(review_id, str):
            raise ValueError("请先预检 Skill。")
        with self.lock:
            pending = self.pending.get(review_id)
            if not pending or pending[0] < time.monotonic():
                raise ValueError("安全预检已过期，请重新检查。")
            _, descriptor, body, files, prior = pending
            name = descriptor["id"]
            current = next((row for row in self.list() if row["id"] == name), None)
            if current != prior:
                raise ValueError("Skill 状态有变，请重新预检。")
            # Changed risk findings require fresh consent before model use.
            safe = descriptor["safety"]["risk"] == "low"
            unchanged_review = prior and prior.get("sha256") == descriptor["sha256"]
            enabled = (prior["enabled"] if prior else True) and (safe or unchanged_review)
            with self.connection() as db, db:
                db.execute("""INSERT INTO skills VALUES(?,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET descriptor=excluded.descriptor,
                           body=excluded.body,enabled=excluded.enabled""",
                           (name, json.dumps(descriptor, ensure_ascii=False), body, int(bool(enabled))))
                db.execute("DELETE FROM skill_files WHERE id=?", (name,))
                db.executemany("INSERT INTO skill_files VALUES(?,?,?)",
                               ((name, path, content) for path, content in files.items()))
            del self.pending[review_id]
            return {**descriptor, "enabled":bool(enabled)}

    def enable(self, name, enabled, confirmed_risk):
        if type(enabled) is not bool:
            raise ValueError("请明确 Skill 启用状态。")
        with self.lock:
            item = self.item(name)
            if enabled and item["safety"]["risk"] != "low" and confirmed_risk is not True:
                raise ValueError("请先阅读安全报告并确认启用。")
            with self.connection() as db, db:
                db.execute("INSERT INTO skills VALUES(?,NULL,NULL,?) ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled",
                           (name, int(enabled)))
            return {**item, "enabled":enabled}

    def delete(self, name):
        with self.lock:
            self.item(name)
            with self.connection() as db, db:
                db.execute("DELETE FROM skills WHERE id=?", (name,))
                if name in self.builtins:
                    db.execute("INSERT INTO skills VALUES(?,NULL,NULL,-1)", (name,))
            return {"ok":True}
