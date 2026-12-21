"""Windows desktop entry point for Xv Prompt Studio."""
import argparse
from contextlib import contextmanager
import ctypes
import hashlib
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import webbrowser

from paths import data_root, resource_root
from server import XvServer


TITLE = "Xv 提示词工作台"
BROWSER_ARGS = ("--disable-background-networking", "--disable-component-update",
                "--disable-sync", "--no-first-run", "--no-default-browser-check",
                "--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE localhost,EXCLUDE 127.0.0.1")


@contextmanager
def single_window(directory):
    if os.name != "nt":
        yield True
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    location=hashlib.sha256(str(directory.resolve()).casefold().encode()).hexdigest()[:32]
    handle = kernel.CreateMutexW(None, False, "Local\\XvPromptStudio-" + location)
    error = ctypes.get_last_error()
    if not handle:
        raise OSError(error, "Could not create Windows mutex")
    try:
        yield error != 183
    finally:
        kernel.CloseHandle(handle)


def notify(message):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x00000040)
    elif sys.stderr:
        print(message, file=sys.stderr)


def smoke_result(browser, result_file, started, model=False, initial_only=False):
    deadline = time.monotonic() + 12
    result = {"passed":False, "renderer":"edgechromium"}
    result_path = Path(result_file)

    def wait_for(script, seconds):
        stop = time.monotonic() + seconds
        while time.monotonic() < stop:
            value = browser.run_js(script)
            if value:
                return value
            time.sleep(0.14)
        return None

    try:
        ready = wait_for("window.xvReady === true", max(0, deadline-time.monotonic()))
        if ready:
            value = browser.run_js("JSON.stringify({title:document.title, userAgent:navigator.userAgent, "
                                   "ready:window.xvReady, hasRefine:!!document.querySelector('#refine-form')})")
            result.update(json.loads(value))
            result["elapsed_ms"] = round((time.monotonic()-started)*1000)
            browser.run_js("document.querySelector('#example').click(); true")
            if model:
                browser.run_js("document.querySelector('#generate').click(); true")
                generated = wait_for("document.querySelector('#compiled-prompt').textContent", 118)
                result["compiled"] = generated
                if generated:
                    result["input"] = browser.run_js("document.querySelector('#requirement').value")
                    receipt = browser.run_js("JSON.stringify({metrics:state.result.provider_usage, ids:state.result.selected_kb_ids,"
                                             "rejected_ids:state.result.rejected_ids,model_ms:state.result.model_ms})")
                    result["initial"] = json.loads(receipt)
                if generated and not initial_only:
                    browser.run_js("document.querySelector('#refine-input').value='精简到两三句话，保留刷新后不丢数据的验证'; "
                                   "document.querySelector('#refine-submit').click(); true")
                    expected = json.dumps(generated,ensure_ascii=False)
                    result["refined"] = wait_for("(() => { const x=document.querySelector('#compiled-prompt').textContent; "
                                                 f"return x!=={expected} ? x : ''; }})()", 118)
                result["example_generated"] = bool(generated if initial_only else result.get("refined"))
            else:
                browser.run_js(
                    "fetch('/api/bridge',{method:'POST',headers:{'Content-Type':'application/json','X-Xv-Token':"
                    "document.querySelector('meta[name=xv-token]').content},"
                    "body:JSON.stringify({requirement:document.querySelector('#requirement').value,target:'generic'})})"
                    ".then(r=>r.json()).then(data=>{window.xvSmokeBridge=data.text}); true")
                result["example_generated"] = bool(wait_for(
                    "window.xvSmokeBridge && window.xvSmokeBridge.includes('刷新别丢')", 6))
            result["passed"] = result["ready"] and result["hasRefine"] and result["example_generated"]
        result["status"] = browser.run_js("document.querySelector('#generation-state')?.textContent || ''")
        result.setdefault("elapsed_ms",round((time.monotonic()-started)*1000))
        result_path.write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8")
    finally:
        browser.destroy()


def start_desktop(server, smoke, started, model=False, initial_only=False):
    import webview

    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(
        '"{}"'.format(arg) if " " in arg else arg for arg in BROWSER_ARGS
    )
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window(TITLE, server.url, width=1280, height=850,
                                   min_size=(850, 620), text_select=True)
    if smoke:
        window.events.loaded += lambda: smoke_result(window, smoke, started, model, initial_only)
    def finish_requests():
        with server.operations_lock:
            for operation in server.operations.values():
                operation.set()
        if not server.ai_lock.acquire(timeout=2):
            return False
        server.ai_lock.release()
        return True

    window.events.closing += finish_requests
    with tempfile.TemporaryDirectory(prefix="xv-webview2-", ignore_cleanup_errors=True) as user_data:
        webview.start(gui="edgechromium", debug=False, private_mode=True, storage_path=user_data)


def edge_path():
    candidates = [Path(os.environ.get(name, "")) / "Microsoft/Edge/Application/msedge.exe"
                  for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
                  if os.environ.get(name)]
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def fallback_browser(server):
    edge = edge_path()
    if edge:
        with tempfile.TemporaryDirectory(prefix="xv-edge-", ignore_cleanup_errors=True) as profile:
            command = [str(edge), *BROWSER_ARGS, f"--user-data-dir={profile}", f"--app={server.url}"]
            try:
                process = subprocess.Popen(command, shell=False, creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                process = None
            if process:
                process.wait()
                while server.ai_lock.locked():
                    time.sleep(0.25)
                return
    if not webbrowser.open(server.url):
        raise RuntimeError("No browser available")
    while time.monotonic() - server.heartbeat < 22 or server.ai_lock.locked():
        time.sleep(0.25)


def main():
    started = time.monotonic()
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-embedding", action="store_true")
    parser.add_argument("--smoke-file")
    parser.add_argument("--smoke-model", action="store_true")
    parser.add_argument("--smoke-initial-only", action="store_true")
    if not getattr(sys, "frozen", False):
        parser.add_argument("--serve", action="store_true")
        parser.add_argument("--data-dir")
    args = parser.parse_args()
    if args.check_embedding:
        from semantic import Encoder
        from paths import install_root
        import numpy as np
        enc=Encoder(install_root()/"models"/"bge-m3")
        x=enc.encode("程序启动耗时太长")
        return 0 if x.size==1024 and np.dot(x,enc.encode("slow startup"))>np.dot(x,enc.encode("garden flowers")) else 1
    serve = getattr(args, "serve", False)
    directory = Path(args.data_dir).resolve() if getattr(args, "data_dir", None) else data_root()
    if serve:
        with XvServer(resource_root(), directory) as server:
            print(server.url, flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0
    try:
        with single_window(directory) as acquired:
            if not acquired:
                notify("Xv 已经打开，请回到现有窗口。")
                return 2
            if args.smoke_model and (not args.smoke_file or directory.exists()):
                raise ValueError('Live validation requires a fresh isolated test installation')
            with XvServer(resource_root(), directory) as server:
                if args.smoke_model:
                    server.store.set_settings({'enabled':True,'provider':'codex'})
                server.start()
                try:
                    try:
                        start_desktop(server, args.smoke_file, started, args.smoke_model, args.smoke_initial_only)
                    except Exception as exc:
                        if args.smoke_file:
                            raise
                        logging.getLogger("xv").warning("WebView2 fallback: %s", type(exc).__name__)
                        fallback_browser(server)
                finally:
                    server.shutdown()
        return 0
    except Exception as exc:
        if args.smoke_file:
            Path(args.smoke_file).write_text(json.dumps({"passed": False, "error": type(exc).__name__, "detail": str(exc)}),
                                            encoding="utf-8")
        else:
            notify("无法启动 Xv。请把完整应用文件夹放到可写位置，并确认已安装 Edge WebView2。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
