"""Opt-in direct providers. Prompt text never becomes a command argument."""
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import json
import math
import os
import platform
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler

from engine import text
from provider_http import HttpAdapter, result, tokens
from provider_transport import ProviderError, WINDOW_FLAGS, cli_error, cli_lines, decode_object

CLI = ("codex", "antigravity")
PROVIDERS = (*CLI, "deepseek", "openai", "gemini", "claude", "ollama")
KEYS = ("deepseek", "openai", "gemini", "claude")
DEFAULT_ENDPOINTS = {"deepseek":"https://api.deepseek.com","openai":"https://api.openai.com/v1",
                     "gemini":"https://generativelanguage.googleapis.com/v1beta",
                     "claude":"https://api.anthropic.com/v1","ollama":"http://127.0.0.1:11434"}
EFFORTS = {"codex":("minimal","low","medium","high","xhigh"),
           "antigravity":("none","low","medium","high","xhigh","max"),
           "deepseek":("low","high","max")}
CODEX_ARGS = (
    "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
    "-c", "features.shell_tool=false", "-c", "features.hooks=false",
    "exec", "--sandbox", "read-only", "--ignore-user-config", "--ignore-rules",
    "--skip-git-repo-check", "--ephemeral", "--color", "never", "-",
)
class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data, encrypt):
    if os.name != "nt":
        raise ProviderError("此系统不支持 Windows DPAPI。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = DataBlob(len(data), buffer)
    target = DataBlob()
    function = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    pointer = ctypes.POINTER(DataBlob)
    function.argtypes = [pointer, wintypes.LPCWSTR if encrypt else ctypes.c_void_p,
                         pointer, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pointer]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ProviderError("当前 Windows 帐户无法读取或保存此密钥，请重新输入。")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(ctypes.cast(target.data, wintypes.HLOCAL))


class Secrets:
    def __init__(self, directory):
        self.path = Path(directory) / ".secrets.bin"
        self.lock = threading.Lock()

    def _read(self):
        if not self.path.exists():
            return {}
        try:
            return json.loads(dpapi(self.path.read_bytes(), False))
        except (OSError, ValueError):
            raise ProviderError("密钥文件无法读取，可清除后重新输入。") from None

    def get(self, identity):
        with self.lock:
            return self._read().get(identity, "")

    def put(self, identity, key):
        with self.lock:
            values = self._read()
            values[identity] = key
            encrypted = dpapi(json.dumps(values).encode("utf-8"), True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
                tmp.write(encrypted)
            try:
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def clear(self):
        with self.lock:
            self.path.unlink(missing_ok=True)


def safe_endpoint(value, local_only=False):
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("请输入有效的 API 地址。") from None
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if (not parts.hostname or parts.username is not None or parts.password is not None or
            parts.query or parts.fragment or "\\" in value or any(ch.isspace() for ch in value) or
            parts.scheme not in ("https", "http") or (parts.scheme == "http" and not local) or
            (local_only and not local) or (port is not None and not 0 < port <= 65535)):
        raise ValueError("请输入 HTTPS API 地址，或用于本机服务的回环地址。")
    return parts._replace(query="", fragment="").geturl().rstrip("/")


def clean_config(payload):
    provider, enabled = payload.get("provider"), payload.get("enabled")
    if not isinstance(provider,str) or provider not in PROVIDERS:
        raise ValueError("请选择有效的 AI 接入方式。")
    if not isinstance(enabled,bool):
        raise ValueError("AI 开关格式有误。")
    model = text(payload.get("model"),150)
    pattern = r"[A-Za-z0-9][A-Za-z0-9_.-]*" if provider in (*CLI,"gemini") else r"[A-Za-z0-9][A-Za-z0-9_.:/-]*"
    if model and not re.fullmatch(pattern,model):
        raise ValueError("请输入官方接口使用的模型名称。")
    config = {"provider":provider,"model":model,"enabled":enabled}
    effort = text(payload.get("effort"),16)
    if effort and effort not in EFFORTS.get(provider,()):
        raise ValueError("所选服务不支持该推理强度。")
    if effort:
        config["effort"] = effort
    if provider in CLI:
        if provider=="codex":
            network=payload.get("codex_network","auto")
            if network not in ("auto","direct"):
                raise ValueError("请选择有效的 Codex 网络设置。")
            config["codex_network"]=network
        path = text(payload.get("cli_path"),620)
        if path:
            cli_executable(path,provider)
        config["cli_path"] = path
    else:
        address = text(payload.get("endpoint"),500) if provider in ("openai","ollama") else ""
        config["endpoint"] = safe_endpoint(address or DEFAULT_ENDPOINTS[provider],local_only=provider=="ollama")
    if provider=="deepseek":
        thinking = payload.get("thinking","default")
        if thinking not in ("default","enabled","disabled"):
            raise ValueError("请选择有效的 DeepSeek 思考模式。")
        config["thinking"] = thinking
        config["currency"] = payload.get("currency","CNY")
        if config["currency"] not in ("CNY","USD"):
            raise ValueError("请选择人民币或美元作为估算币种。")
        for name in ("input_price","cache_price","output_price"):
            value = payload.get(name)
            if value in (None,""):
                continue
            try:
                amount = float(value)
            except (TypeError,ValueError,OverflowError):
                amount = math.nan
            if not math.isfinite(amount) or not 0<=amount<=1_000_000:
                raise ValueError("请输入有效的每百万 Token 单价。")
            config[name] = amount
    return config


def key_identity(config):
    return config.get("provider","")+"|"+config.get("endpoint","")


def cli_executable(manual="",provider="codex"):
    name = {"codex":"codex","antigravity":"agy"}[provider]
    if os.name=="nt":
        name += ".exe"
    candidates = [Path(manual)] if manual else [
        Path(folder.strip('"')) / name for folder in os.get_exec_path() if folder
    ]
    if not manual and provider=="antigravity" and os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"])/"agy/bin"/name)
    if not manual and provider=="codex" and os.name=="nt":
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        target = "aarch64-pc-windows-msvc" if arch == "arm64" else "x86_64-pc-windows-msvc"
        package = Path("@openai") / ("codex-win32-" + arch) / "vendor" / target / "bin" / name
        npm_roots = [Path(folder.strip('"')) for folder in os.get_exec_path() if folder]
        if os.environ.get("APPDATA"):
            npm_roots.append(Path(os.environ["APPDATA"]) / "npm")
        for root in npm_roots:
            modules = root / "node_modules"
            candidates.extend((modules / package, modules / "@openai/codex/node_modules" / package))
    for candidate in candidates:
        if candidate.is_absolute() and candidate.name.casefold() == name and candidate.is_file():
            return candidate
    raise ValueError(f"找不到 {name}。请安装对应的官方 CLI 或选择其本机原生可执行文件。")


def isolated_cli_environment(provider):
    prefixes = ("OPENAI_", "CODEX_API_", "GEMINI_", "GOOGLE_API_", "GOOGLE_APPLICATION_CREDENTIALS",
                "ANTIGRAVITY_API_", "ANTHROPIC_API_", "CLOUDSDK_AUTH_", "HTTP_PROXY","HTTPS_PROXY","ALL_PROXY")
    return {key:value for key,value in os.environ.items() if not key.upper().startswith(prefixes)}


def codex_environment(config):
    """Honor only an enabled, local Windows HTTP proxy. Never pass credentials."""
    env=isolated_cli_environment("codex")
    if os.name!="nt" or config.get("codex_network")=="direct":
        return env
    from urllib.request import getproxies_registry
    proxy=getproxies_registry().get("https","")
    match=re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/?",proxy,re.I)
    if match and 0<int(match[2])<=65535:
        env.update(HTTPS_PROXY=proxy,HTTP_PROXY=proxy,NO_PROXY="localhost,127.0.0.1,::1,[::1]")
    return env


def metadata(executable, provider, *args, include_stderr=False, config=None):
    with tempfile.TemporaryDirectory(prefix="xv-cli-check-") as directory:
        try:
            result = subprocess.run([str(executable),*args],cwd=directory,shell=False,
                                    stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",
                                    timeout=20,env=codex_environment(config or {}) if provider=="codex" else isolated_cli_environment(provider),creationflags=WINDOW_FLAGS)
        except subprocess.TimeoutExpired:
            raise ProviderError("CLI 状态检查超过 20 秒。请检查登录与网络设置。",code="timeout") from None
        except OSError:
            raise ProviderError(code="network") from None
    if result.returncode:
        raise cli_error(result.stdout+"\n"+result.stderr)
    return result.stdout + ("\n"+result.stderr if include_stderr else "")


def codex_login(config):
    executable = cli_executable(config.get("cli_path",""))
    status = metadata(executable,"codex","login","status",include_stderr=True,config=config)
    if "logged in using chatgpt" not in status.casefold():
        raise ProviderError(code="login")
    return executable


AGY_POLICY = {
    "permissions":{"allow":[],"ask":[],"deny":[
        "read_file(*)","write_file(*)","command(*)","read_url(*)","execute_url(*)","mcp(*)"]},
    "toolPermission":"strict","allowNonWorkspaceAccess":False,"useG1Credits":False,
    "disableSlashCommands":True,"modelProvider":"","historySize":0,
}
AGY_ARGS = ("--print","--input-format","stream-json","--output-format","stream-json",
            "--disable-slash-commands","--mode","plan","--sandbox","--print-timeout","100s")
NO_TOOLS = "Only optimize the user's prompt as text. Never read or write files, run commands, use tools, or delegate.\n\n"


def antigravity_isolated():
    # Google documents hooks and extensions as separate from --settings. Even a
    # pre-invocation hook can run code. Only inspect path metadata, never config contents.
    base = Path.home()/".gemini/config"
    return not any((base/name).exists() for name in ("hooks.json","mcp_config.json","plugins"))


def antigravity_preflight():
    if not antigravity_isolated():
        raise ProviderError("当前 Antigravity 帐户存在全局 Hook、插件或 MCP 配置。"
                            "此版本无法用会话设置禁用这些扩展，Xv 已阻止生成。", code="unsafe")


def antigravity_login(config):
    antigravity_preflight()
    path = cli_executable(config.get("cli_path",""),"antigravity")
    with tempfile.TemporaryDirectory(prefix="xv-agy-login-") as directory:
        try:
            result = subprocess.run([str(path), "login"], cwd=directory, shell=False,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=120, env=isolated_cli_environment("antigravity"), creationflags=WINDOW_FLAGS)
        except subprocess.TimeoutExpired:
            raise ProviderError(code="timeout") from None
        except OSError:
            raise ProviderError(code="login") from None
    if result.returncode:
        raise ProviderError("Google 登录未完成。请重试，或通过本机官方 agy login 登录。", code="login")
    return {"status":"已通过本机官方 Antigravity CLI 登录 Google。"}


class CliAdapter:
    def __init__(self, config, executable=None):
        self.config, self.name, self.executable = config, config["provider"], executable

    def path(self):
        return self.executable or cli_executable(self.config.get("cli_path",""),self.name)

    def detect(self):
        path = self.path()
        version = metadata(path,self.name,"--version").strip()[:80]
        return {"path":str(path),"version":version,"billing":"subscription",
                "isolated":self.name!="antigravity" or antigravity_isolated()}

    def test_connection(self):
        if self.name=="codex":
            path = codex_login(self.config)
            network="Windows 本机代理" if "HTTPS_PROXY" in codex_environment(self.config) else "直连"
            return {"provider":self.name,"path":str(path),"status":f"已确认本机 ChatGPT 登录。网络模式为{network}，未测试在线生成。"}
        path = self.path()
        data = decode_object(metadata(path,self.name,"usage","--json"))
        if str(data.get("status","")).upper()!="SUCCESS":
            raise cli_error(str(data.get("error") or data.get("response","")))
        blocked = not antigravity_isolated()
        return {"provider":self.name,"path":str(path),
                "status":"已读取 Google 帐户额度状态。"+("全局扩展导致生成不可用。" if blocked else "未发送生成请求。"),
                "isolated":not blocked}

    def list_models(self):
        path = self.path()
        if self.name=="antigravity":
            stdout = metadata(path,self.name,"models")
            rows = (line.partition("\t")[::2] for line in stdout.splitlines() if "\t" in line)
            return [{"id":slug,"label":label[:150]} for slug,label in rows
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,149}",slug)]
        catalog = decode_object(metadata(path,self.name,"debug","models",config=self.config))
        return [{"id":row["slug"],"label":row.get("display_name") or row["slug"]}
                for row in catalog.get("models",[]) if isinstance(row,dict) and isinstance(row.get("slug"),str)]

    def generate(self, prompt, *, on_event=None, cancel=None, images=(), resources=None):
        if images and self.name!="codex":
            raise ProviderError("当前 CLI 未确认支持直接看图，请确认仅按文字处理。")
        if cancel and cancel.is_set():
            raise ProviderError(code="cancelled")
        if self.name == "antigravity":
            antigravity_preflight()
            if not self.config.get("model"):
                raise ProviderError("请从官方模型列表选定一个 Antigravity 模型。", code="model")
        path = (self.executable or codex_login(self.config)) if self.name=="codex" else self.path()
        model = self.config.get("model","")
        effort = self.config.get("effort","")
        if model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,149}",model):
            raise ValueError("模型名称格式不正确。")
        if effort and effort not in EFFORTS[self.name]:
            raise ValueError("推理强度格式不正确。")
        args = [str(path)]
        completed = None
        output, usage, actual_model = "", {}, ""
        env = codex_environment(self.config) if self.name=="codex" else isolated_cli_environment(self.name)
        phase="等待会话启动"
        with ExitStack() as stack:
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="xv-model-"))
            root = Path(directory)
            cwd = root/"workspace"
            cwd.mkdir()
            if self.name=="codex":
                if effort:
                    args.extend(("-c",f'model_reasoning_effort="{effort}"'))
                if resources and resources.tools:
                    from agent_tools import mcp_session
                    url,secret = stack.enter_context(mcp_session(resources))
                    env["XV_MCP_TOKEN"] = secret
                    for key,value in {"url":url,"bearer_token_env_var":"XV_MCP_TOKEN","required":True,
                                      "enabled_tools":list(resources.tools)}.items():
                        args.extend(("-c",f"mcp_servers.xv.{key}={json.dumps(value)}"))
                args.extend((*CODEX_ARGS[:-1],"--json"))
                if model:
                    args.extend(("--model",model))
                for index,image in enumerate(images):
                    suffix = {"image/png":"png","image/jpeg":"jpg","image/webp":"webp"}[image.metadata["mime"]]
                    attachment = root/f"image-{index}.{suffix}"
                    attachment.write_bytes(image.content)
                    args.extend(("--image",str(attachment)))
                args.append("-")
                payload = (prompt if resources and resources.tools else NO_TOOLS+prompt).encode("utf-8")
            else:
                restriction = root/"session-settings.json"
                restriction.write_text(json.dumps(AGY_POLICY),encoding="utf-8")
                args.extend((*AGY_ARGS,"--settings",str(restriction),"--model",model))
                if effort:
                    args.extend(("--effort",effort))
                payload = (json.dumps({"event":"user","message":{"content":NO_TOOLS+prompt}},
                                      ensure_ascii=False)+"\n").encode("utf-8")

            def consume(frame, emit):
                nonlocal output, usage, completed, actual_model, phase
                if self.name=="codex":
                    kind = frame.get("type","")
                    item = frame.get("item") or {}
                    tool = item.get("type")
                    if kind in ("thread.started","turn.started"):
                        phase="等待模型首个响应"
                    elif tool=="mcp_tool_call":
                        phase="工具调用后等待结果" if kind=="item.completed" else "读取工具资料"
                    elif tool in ("reasoning","agent_message"):
                        phase="生成回复"
                    if tool=="mcp_tool_call" and (not resources or item.get("server")!="xv"
                            or item.get("tool") not in resources.tools):
                        raise ProviderError(code="unsafe")
                    if tool=="mcp_tool_call" and kind=="item.completed":
                        resources.confirm_mcp(item)
                    if tool in {"command_execution","file_change","web_search","collab_tool_call"}:
                        raise ProviderError(code="unsafe")
                    if kind in ("error","turn.failed"):
                        raise cli_error(json.dumps(frame,ensure_ascii=False))
                    if kind=="item.completed" and tool=="agent_message":
                        output = item.get("text","")
                        emit({"type":"delta","text":output})
                    elif tool=="reasoning":
                        emit({"type":"thinking"})
                    if kind=="turn.completed":
                        usage = tokens(frame.get("usage") or {},{"input_tokens":"input_tokens",
                            "cached_input_tokens":"cache_hit_tokens","output_tokens":"output_tokens"})
                        completed = True
                    return
                flag = frame.get("event")
                if flag=="init":
                    actual_model = (frame.get("init") or {}).get("model","")
                if flag=="step_update":
                    step = frame.get("step_update") or {}
                    kind = step.get("step_type")
                    if kind not in {"user_input","agent_response","thinking","planner_response","system_message","agent_thought"}:
                        raise ProviderError(code="unsafe")
                    if delta := step.get("text_delta"):
                        emit({"type":"delta","text":delta} if kind in ("agent_response","planner_response") else {"type":"thinking"})
                if flag=="result":
                    tail = frame.get("result") or {}
                    status = tail.get("status")
                    if status=="CANCELED":
                        raise ProviderError(code="cancelled")
                    if status!="SUCCESS":
                        raise cli_error(str(tail.get("error","")))
                    if tail.get("num_turns",1)!=1:
                        raise ProviderError(code="response")
                    output = tail.get("response","")
                    usage = tokens(tail.get("usage") or {},{"input_tokens":"input_tokens","output_tokens":"output_tokens",
                        "thinking_tokens":"thinking_tokens","cache_read_tokens":"cache_hit_tokens","total_tokens":"total_tokens"})
                    completed = True

            try:
                cli_lines(args,payload,cwd,env,cancel,on_event,consume,**({"timeout":180} if resources else {}))
            except ProviderError as exc:
                if self.name!="codex" or exc.code!="timeout":
                    raise
                mode="本机代理" if "HTTPS_PROXY" in env else "直连"
                raise ProviderError(f"Codex 响应超时（{phase}，{mode}，本地上限 {180 if resources else 110} 秒）。请检查网络，或切换快速单轮重试。",code="timeout") from None
            if resources and completed:
                resources.deliver(require_confirmation=True)
        if not completed:
            raise ProviderError(code="response")
        return result(self.config,output,usage,actual_model)


def codex_call(config, prompt, *, executable=None, cancel=None, on_event=None):
    return CliAdapter({**config,"provider":"codex"},executable).generate(prompt,cancel=cancel,on_event=on_event)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "Redirect rejected", headers, fp)


def adapter(config, vault):
    name = config["provider"]
    if name in CLI:
        return CliAdapter(config)
    key = vault.get(key_identity(config)) if name in KEYS else ""
    return HttpAdapter(config,key)


def connect_provider(config, vault):
    return adapter(config,vault).test_connection()


def generate(config, secrets, prompt, *, cancel=None, on_event=None, images=(), resources=None):
    if config.get("enabled") is not True:
        raise ProviderError("AI 当前关闭。可以在设置中启用，或复制离线元提示词。")
    if isinstance(prompt,str) and len(prompt)>400000:
        raise ValueError("上下文过大，请缩小本次请求范围。")
    prompt = text(prompt,400000)
    if not prompt:
        raise ValueError("请先填写需求。")
    client = adapter(clean_config(config),secrets)
    if resources and resources.tools:
        return client.generate(prompt,cancel=cancel,on_event=on_event,images=images,resources=resources)
    if images:
        return client.generate(prompt,cancel=cancel,on_event=on_event,images=images)
    return client.generate(prompt,cancel=cancel,on_event=on_event)


def deepen(config, secrets, prompt):
    return generate(config,secrets,prompt)["text"]
