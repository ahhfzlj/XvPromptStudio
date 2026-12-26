"""Authenticated loopback HTTP used only by the packaged user interface."""
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from ai_providers import (CLI, KEYS, PROVIDERS, CliAdapter, ProviderError, Secrets, adapter,
                          clean_config, deepen, generate, key_identity, connect_provider, antigravity_login)
from compiler import TARGETS, bridge, checked_input, compile_request, normalize_target
from retriever import Knowledge, VALID_ID
from db import Store
from optimizer_context import DOMAINS, FlowReference, options as optimization_options, preview as preview_skills
from skills_store import SkillsStore
from visual_feedback import Preferences, visual_request, VISUAL_PROVIDERS
from engine import build_prompt, options, text

MAX_BODY = 32 * 1024 * 1024
STATIC = {"/web/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/web/style.css": ("style.css", "text/css; charset=utf-8")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'")


class XvServer(ThreadingHTTPServer):
    daemon_threads = True
    offline_check = False

    def __init__(self, resources, directory):
        directory = Path(directory)
        resources = Path(resources)
        self.web = resources / "web"
        seed = resources / "assets/seed_kb.json"
        license_file = resources / "assets/PSTACK-LICENSE.txt"
        self.kb = json.loads(seed.read_text(encoding="utf-8")) if seed.is_file() else {"entries":[],"catalogs":[]}
        self.license = license_file.read_text(encoding="utf-8") if license_file.is_file() else ""
        self.store = Store(directory)
        self.knowledge = Knowledge(self.kb,directory)
        self.skills = SkillsStore(resources,directory)
        from semantic import SemanticIndex
        self.skills.semantic=SemanticIndex(Path(directory).parent/"models"/"bge-m3",directory)
        self.flow = FlowReference(resources,directory)
        self.preferences = Preferences(directory)
        self.operations = {}
        self.operations_lock = threading.Lock()
        self.privacy = Secrets(directory)
        self.token = secrets.token_urlsafe(32)
        self.heartbeat = time.monotonic()
        self.backup_lock = threading.Lock()
        self.ai_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host
        self.app_route = "/app/" + self.token + "/"
        self.url = self.origin + self.app_route

    def start(self):
        thread = threading.Thread(target=self.serve_forever, name="xv-loopback", daemon=True)
        thread.start()
        return thread

    def server_close(self):
        self.skills.semantic.close()
        for resource in (self.store, self.skills, self.preferences):
            resource.close()
        try:
            self.knowledge.db.close()
        except Exception:
            pass
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(12)
        super().setup()

    def log_message(self, format, *args):
        pass

    def payload(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("请求格式须为 JSON。")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
        except (ValueError, OSError, RecursionError):
            raise ValueError("请求太大、数据不完整或 JSON 已损坏。") from None
        if not isinstance(data, dict):
            raise ValueError("请求数据格式有误。")
        return data

    def content_headers(self, code, mime, length=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        if length is not None:
            self.send_header("Content-Length",str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def send_content(self, code, body, mime):
        self.content_headers(code,mime,len(body))
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, status, message):
        self.send_content(status, json.dumps(message, ensure_ascii=False).encode("utf-8"),
                          "application/json; charset=utf-8")

    def allowed_host(self):
        return self.headers.get_all("Host") == [self.server.host]

    def authorized(self):
        supplied = self.headers.get("X-Xv-Token", "")
        origin = self.headers.get("Origin")
        return (supplied.isascii() and hmac.compare_digest(supplied, self.server.token) and
                (origin is None or origin == self.server.origin) and
                self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"))

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        try:
            if not self.allowed_host():
                self.json(403, {"error": "访问被拒绝。"})
                return
            parts = urlsplit(self.path)
            route = parts.path
            if method == "GET" and route == self.server.app_route:
                if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                    self.json(403, {"error": "访问被拒绝。"})
                    return
                page = (self.server.web / "index.html").read_bytes().replace(
                    b"%%XV_TOKEN%%", self.server.token.encode("ascii")
                )
                self.send_content(200, page, "text/html; charset=utf-8")
                return
            if method == "GET" and route in STATIC:
                name, mime = STATIC[route]
                self.send_content(200, (self.server.web / name).read_bytes(), mime)
                return
            if method == "GET" and route == "/favicon.ico":
                self.send_content(204, b"", "image/x-icon")
                return
            if not route.startswith("/api/"):
                self.json(404, {"error": "页面不存在。"})
                return
            if not self.authorized():
                self.json(403, {"error": "会话已过期，请重新打开应用。"})
                return
            if self.server.offline_check and method=="POST" and route not in (
                    "/api/bridge","/api/skills/preview","/api/heartbeat"):
                self.json(403, {"error":"离线验收已禁止此操作。"})
                return
            if method=="POST" and route=="/api/compile/stream":
                self.stream_compile(self.payload())
                return
            if method == "GET":
                result = self.read_api(route, parse_qs(parts.query, max_num_fields=12))
            else:
                result = self.write_api(route, self.payload())
            if result is None:
                self.json(404, {"error": "接口不存在。"})
            else:
                self.json(200, result)
        except ValueError as exc:
            message = str(exc)
            self.json(400, {"error": message if any("\u4e00" <= ch <= "\u9fff" for ch in message) else "请求数据格式有误。"})
        except ProviderError as exc:
            self.json(409, {"error": str(exc),"code":exc.code})
        except Exception as exc:
            logging.getLogger("xv").error("Local request failed: %s", type(exc).__name__)
            self.json(500, {"error": "操作未完成。请检查数据目录权限，或重新打开应用。"})

    def read_api(self, route, query):
        srv = self.server
        if route == "/api/preferences":
            return srv.preferences.read()
        if route == "/api/options":
            return options()
        if route == "/api/skills":
            return {"skills":srv.skills.list()}
        if route == "/api/skills/detail":
            return srv.skills.detail(query.get("id",[""])[0])
        if route == "/api/platform-ref/google_flow":
            return srv.flow.read()
        if route == "/api/kb":
            offset=max(0,min(5000,int(query.get("offset",["0"])[0])))
            page=srv.knowledge.page(query.get("q",[""])[0][:200],query.get("category",[""])[0],offset)
            return {**page,"notes":srv.store.notes(),"catalogs":srv.kb["catalogs"],"license":srv.license}
        if route == "/api/kb/item":
            item=srv.knowledge.get(query.get("id",[""])[0])
            if item is None:
                raise ValueError("找不到该知识条目。")
            return {"item":item,"note":srv.store.notes().get(item["id"],{}),
                    "catalogs":srv.kb["catalogs"],"license":srv.license}
        if route == "/api/kb/bookmarks":
            notes=srv.store.notes()
            tokens=query.get("q",[""])[0][:200].casefold().split()
            items=[]
            for key,note in notes.items():
                item=srv.knowledge.get(key)
                if item and (note.get("note") or note.get("bookmarked")) and all(
                    token in (item["title_zh"]+" "+item["keywords"]+" "+note["note"]).casefold() for token in tokens
                ):
                    items.append(item)
            return {"entries":items,"notes":notes}
        if route == "/api/revision":
            result=srv.store.compile_run(query.get("id",[""])[0])
            if result is None:
                raise ValueError("这条优化记录只保留了提示词正文。")
            return {**result,"target":normalize_target(result.get("target")) or "generic"}
        if route == "/api/providers":
            return {"targets":TARGETS,"optimization_domains":DOMAINS}
        if route == "/api/library":
            offset = max(0, min(50000, int(query.get("offset", ["0"])[0])))
            return srv.store.list(query.get("kind", [""])[0], query.get("q", [""])[0], offset)
        if route == "/api/backup":
            return srv.store.backup()
        if route == "/api/settings":
            settings = srv.store.settings_profiles()
            active = settings["active_provider"]
            config = {"provider":active,"enabled":settings["enabled"],**settings["profiles"].get(active,{})}
            keys = {}
            for name in KEYS:
                stored = settings["profiles"].get(name)
                try:
                    keys[name] = bool(stored and srv.privacy.get(key_identity({"provider":name,**stored})))
                except ProviderError:
                    keys[name] = False
            return {**settings,**config,"has_key":keys.get(active,False),"key_status":keys,
                    "vision_transport":active in VISUAL_PROVIDERS,
                    "config_version":self.config_version(config)}
        return None

    @staticmethod
    def config_version(config):
        return sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()

    @staticmethod
    def ensure_destination(data,config):
        expected=(config.get("provider"),config.get("endpoint",""),config.get("model",""))
        if ((data.get("provider"),data.get("endpoint",""),data.get("model",""))!=expected
                or ("config_version" in data and data["config_version"]!=Handler.config_version(config))):
            raise ValueError("接收方或模型设置有变，请重新确认本次发送。")

    def stream_compile(self,data):
        self.content_headers(200,"text/event-stream; charset=utf-8")
        self.close_connection = True

        def send(event):
            payload = json.dumps(event,ensure_ascii=False).encode("utf-8")
            self.wfile.write(b"data: "+payload+b"\n\n")
            self.wfile.flush()

        try:
            send({"type":"connected"})
            send({"type":"result","value":self.optimize(data,send)})
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            return
        except (ProviderError,ValueError) as exc:
            try:
                send({"type":"error","error":str(exc),"code":getattr(exc,"code","invalid")})
            except OSError:
                return
        except Exception as exc:
            logging.getLogger("xv").error("Streaming request failed: %s",type(exc).__name__)
            try:
                send({"type":"error","error":"优化未完成，请重试。","code":"internal"})
            except OSError:
                return

    def optimize(self,data,on_event=None):
        srv=self.server
        if data.get("confirmed") is not True:
            raise ValueError("请先确认向所选模型发送这次需求。")
        operation=data.get("operation")
        if not isinstance(operation,str) or not VALID_ID.fullmatch(operation):
            raise ValueError("无效的优化请求编号。")
        config=srv.store.settings()
        if config.get("enabled") is not True:
            raise ProviderError("请先配置模型，或使用离线元提示词。")
        self.ensure_destination(data,config)
        if not srv.ai_lock.acquire(blocking=False):
            raise ProviderError("已有一个模型请求在运行。")
        cancel=threading.Event()
        with srv.operations_lock:
            srv.operations[operation]=cancel
        try:
            parent_id=data.get("revision_id")
            previous=srv.store.compile_run(parent_id) if parent_id else None
            if parent_id and not previous:
                raise ValueError("找不到要续改的优化版本。")
            raw=previous["requirement"] if previous else checked_input(data.get("requirement"),6500)
            target=normalize_target(previous["target"] if previous else data.get("target","generic"))
            if target is None:
                raise ValueError("请填写需求并选择有效的优化参数。")
            change=checked_input(data.get("instruction"),1600)
            feedback = data.get("mode")=="feedback"
            if data.get("mode","compile") not in ("compile","feedback"):
                raise ValueError("不支持的优化模式。")
            if feedback and (not previous or (previous["result"].get("domain")!="image" and target!="google_flow")):
                raise ValueError("请先选择一次图像优化结果。")
            visual,files = visual_request(data,config["provider"],feedback)
            sent = files if visual.get("vision")=="attached" else []
            if cancel.is_set():
                raise ProviderError(code="cancelled")
            if previous and not change:
                raise ValueError("请输入希望继续修改的地方。")
            if on_event:
                on_event({"type":"started"})
            def call(prompt,*,resources):
                if cancel.is_set():
                    raise ProviderError(code="cancelled")
                if sent:
                    try:
                        return generate(config,srv.privacy,prompt,cancel=cancel,on_event=on_event,images=sent,resources=resources)
                    except ProviderError as error:
                        if error.code=="cancelled":
                            raise
                        raise ProviderError(f"图片请求未完成。{error} 可切换视觉模型，或勾选仅按文字处理。",
                                            code=error.code) from error
                return generate(config,srv.privacy,prompt,cancel=cancel,on_event=on_event,resources=resources)

            def phase(name):
                if on_event:
                    on_event({"type":"phase","phase":name})

            result=compile_request(srv.knowledge,call,raw,target,previous["result"] if previous else None,change,
                                   optimization={key:data[key] for key in optimization_options() if key in data},
                                   skills=srv.skills,flow=srv.flow,on_phase=phase,
                                   visual=visual,preferences=srv.preferences,provider=config["provider"],cancel=cancel,
                                   tools_disabled=data.get("tools_disabled",False))
            if files:
                result["images"] = [dict(file.metadata) for file in files]
                if not sent:
                    for metadata in result["images"]:
                        metadata.pop("sent_sha256")
                result["trace"]["visual_input"] = {**visual,"count":len(files),"sent_count":len(sent)}
                for record in result["trace"]["calls"]:
                    record["images_sent"] = len(sent)
            with srv.operations_lock:
                if cancel.is_set():
                    raise ProviderError(code="cancelled")
                entry_id=srv.store.save_compile(raw,target,result,parent_id)
                srv.operations.pop(operation,None)
            return {**result,"id":entry_id,"requirement":raw,"target":target}
        finally:
            with srv.operations_lock:
                srv.operations.pop(operation,None)
            srv.ai_lock.release()


    def write_api(self, route, data):
        srv = self.server
        if route == "/api/preferences":
            return srv.preferences.change(data)
        if route in ("/api/skills/github/projects", "/api/skills/github/paths"):
            if data.get("confirmed") is not True:
                raise ValueError("请确认查询公开项目。")
            import github_catalog
            if route.endswith("/projects"):
                return {"projects":github_catalog.projects(data.get("query"),data.get("ref"))}
            return github_catalog.choices(data.get("repo"),data.get("ref"),data.get("folder"))
        if route == "/api/skills/install-model":
            if data.get("confirmed") is not True:
                raise ValueError("请确认下载模型包。")
            srv.skills.semantic.install([row for row in srv.skills.list() if row["enabled"]])
            return {"state":srv.skills.semantic.state}
        if route == "/api/skills/preview":
            target = normalize_target(data.get("target","generic"))
            if target is None:
                raise ValueError("请选择有效的目标平台。")
            return preview_skills(srv.skills,text(data.get("requirement"),6500),target,optimization_options(data))
        if route in ("/api/skills/preflight","/api/skills/update"):
            if route.endswith("/update") and not data.get("id"):
                raise ValueError("请选择要更新的 Skill。")
            if (data.get("url") or data.get("repo") or route.endswith("/update") and "files" not in data) and data.get("confirmed") is not True:
                raise ValueError("请确认从 GitHub 下载 Skill。")
            return srv.skills.preview_import(data)
        if route == "/api/skills/import":
            if data.get("confirmed") is not True:
                raise ValueError("请先确认导入预检过的 Skill。")
            return srv.skills.confirm(data.get("review_id"))
        if route == "/api/skills/enable":
            return srv.skills.enable(data.get("id"),data.get("enabled"),data.get("confirmed_risk"))
        if route == "/api/skills/delete":
            if data.get("confirmed") is not True:
                raise ValueError("请先确认删除 Skill。")
            return srv.skills.delete(data.get("id"))
        if route == "/api/platform-ref/google_flow":
            if data.get("confirmed") is not True:
                raise ValueError("请确认更新 Flow 参考知识。")
            return srv.flow.update(data.get("reference"))
        if route == "/api/kb/import":
            pack=data.get("pack",data)
            with srv.backup_lock:
                return {"added":srv.knowledge.import_pack(pack,verify=data.get("verify") is True)}
        if route == "/api/model/detect":
            name = data.get("provider","codex")
            if name not in CLI:
                raise ValueError("请选择本机官方 CLI。")
            config = clean_config({"provider":name,"enabled":False,"cli_path":data.get("cli_path")})
            return CliAdapter(config).detect()
        if route == "/api/model/antigravity-login":
            if data.get("confirmed") is not True:
                raise ValueError("请确认通过官方 Antigravity CLI 登录 Google。")
            if not srv.ai_lock.acquire(blocking=False):
                raise ProviderError("已有一个模型请求在运行。")
            try:
                config = srv.store.settings()
                self.ensure_destination(data,config)
                if config.get("provider") != "antigravity":
                    raise ValueError("请先保存 Antigravity 接入设置。")
                return antigravity_login(clean_config(config))
            finally:
                srv.ai_lock.release()
        if route in ("/api/model/test","/api/model/list"):
            if data.get("confirmed") is not True:
                raise ValueError("请确认发送测试消息。")
            if not srv.ai_lock.acquire(blocking=False):
                raise ProviderError("已有一个模型请求在运行。")
            try:
                config=srv.store.settings()
                self.ensure_destination(data,config)
                prepared = clean_config(config)
                if route=="/api/model/list":
                    return {"models":adapter(prepared,srv.privacy).list_models()}
                return connect_provider(prepared,srv.privacy)
            finally:
                srv.ai_lock.release()
        if route == "/api/bridge":
            return {"text":bridge(srv.knowledge,data.get("requirement"),data.get("target","generic"),
                                  optimization=data,skills=srv.skills,flow=srv.flow)}
        if route == "/api/compile":
            return self.optimize(data)
        if route == "/api/cancel":
            operation=data.get("operation")
            if isinstance(operation,str):
                with srv.operations_lock:
                    cancel=srv.operations.get(operation)
                    if cancel is not None:
                        cancel.set()
            return {"ok":True}
        if route == "/api/generate":
            result = build_prompt(data)
            if data.get("save") is True:
                draft = result["input"]
                title = draft["requirement"].splitlines()[0][:100]
                srv.store.save({"kind": "history", "title": title,
                                "body": result["prompt"], "draft": draft})
            return result
        if route == "/api/save":
            if data.get("kind") not in ("favorite", "template"):
                raise ValueError("只能编辑收藏和模板。")
            return srv.store.save(data)
        if route == "/api/delete":
            srv.store.delete(data.get("id"))
            return {"ok": True}
        if route == "/api/note":
            source_id = data.get("source_id")
            if srv.knowledge.get(source_id) is None:
                raise ValueError("未找到这条知识。")
            srv.store.set_note(source_id, data.get("note"), data.get("bookmarked"))
            return {"ok": True}
        if route == "/api/import":
            with srv.backup_lock:
                return {"added": srv.store.import_backup(data)}
        if route == "/api/settings":
            config = clean_config(data)
            key = text(data.get("key"), 8192)
            if key:
                if config["provider"] not in KEYS or any(not 33<=ord(char)<=126 for char in key):
                    raise ValueError("当前接入方式不接受此密钥格式。")
                srv.privacy.put(key_identity(config), key)
            srv.store.set_settings(config)
            return {"ok": True}
        if route == "/api/secrets/clear":
            srv.privacy.clear()
            return {"ok": True}
        if route == "/api/deepen":
            if data.get("confirmed") is not True:
                raise ValueError("请先确认本次提交的文本。")
            if not srv.ai_lock.acquire(blocking=False):
                raise ProviderError("本机已有一次 AI 深化在运行。")
            try:
                config = srv.store.settings()
                if config.get("enabled") and (data.get("provider"), data.get("endpoint", "")) != (
                        config.get("provider"), config.get("endpoint", "")):
                    raise ValueError("AI 接收方已改变，请重新确认本次文本。")
                response = deepen(config, srv.privacy, data.get("prompt"))
                srv.store.save({"kind": "history", "title": "AI 深化结果", "body": response,
                                "draft": data.get("draft")})
                return {"text": response}
            finally:
                srv.ai_lock.release()
        if route == "/api/heartbeat":
            srv.heartbeat = time.monotonic()
            return {"ok": True}
        return None
