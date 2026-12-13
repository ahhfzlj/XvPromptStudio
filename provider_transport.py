"""Bounded, cancellable I/O shared by the model adapters."""
from contextlib import suppress
import http.client
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

MAX_RESPONSE = 2_000_000
WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ERRORS = {
    "login": "请在官方 CLI 中确认订阅帐户已登录。",
    "credentials": "服务拒绝了凭据。请检查 API Key 与模型权限。",
    "quota": "服务额度不足或达到请求限速。",
    "model": "所选模型或接口不可用，请刷新模型列表。",
    "cancelled": "本次请求已取消。",
    "timeout": "模型响应超时。",
    "network": "模型连接中断或无法建立。",
    "response": "模型返回了格式异常或不完整的响应。",
    "unsafe": "本次调用的工具权限不满足 Xv 的要求，已停止。",
}


class ProviderError(Exception):
    def __init__(self, message=None, code="response"):
        super().__init__(message or ERRORS[code])
        self.code = code


def classify(status):
    if status in (401, 403):
        return "credentials"
    if status in (402, 429):
        return "quota"
    if status == 404:
        return "model"
    if status in (408, 504):
        return "timeout"
    return "network" if status >= 500 else "response"


def cli_error(value):
    value = value.casefold()
    groups = (
        ("quota", ("429", "quota", "rate limit", "resource_exhausted", "credits exhausted")),
        ("login", ("401", "unauthenticated", "not logged in", "login required", "sign in", "authentication")),
        ("model", ("404", "invalid model", "unknown model", "not recognized as a known model")),
        ("timeout", ("timeout", "timed out", "deadline exceeded")),
        ("network", ("connection reset", "unavailable", "failed to connect", "connection refused")),
    )
    return ProviderError(code=next((code for code, terms in groups if any(term in value for term in terms)), "response"))


class Relay:
    """The caller can stop waiting and abort the active I/O independently of a blocked read."""
    def __init__(self, cancel):
        self.cancel = cancel
        self.stopped = threading.Event()
        self.queue = Queue(maxsize=64)
        self.lock = threading.Lock()
        self.abort = None

    def attach(self, abort):
        with self.lock:
            if self.stopped.is_set() or (self.cancel and self.cancel.is_set()):
                abort()
                raise ProviderError(code="cancelled")
            self.abort = abort

    def publish(self, kind, value):
        while not self.stopped.is_set():
            try:
                self.queue.put((kind, value), timeout=.05)
                return
            except Full:
                continue

    def run(self, work, on_event, timeout):
        if self.cancel and self.cancel.is_set():
            raise ProviderError(code="cancelled")

        def worker():
            try:
                self.publish("result", work(self, lambda event: self.publish("event", event)))
            except Exception as exc:
                self.publish("error", exc)

        threading.Thread(target=worker, daemon=True, name="xv-provider-io").start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                if self.cancel and self.cancel.is_set():
                    raise ProviderError(code="cancelled")
                if time.monotonic() >= deadline:
                    raise ProviderError(code="timeout")
                try:
                    kind, value = self.queue.get(timeout=.05)
                except Empty:
                    continue
                if kind == "event":
                    if on_event:
                        on_event(value)
                elif kind == "error":
                    raise value
                else:
                    return value
        finally:
            self.stopped.set()
            with self.lock:
                if self.abort:
                    self.abort()


def finish_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        command = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([str(command), "/PID", str(process.pid), "/T", "/F"], shell=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=WINDOW_FLAGS, timeout=1)
    else:
        import signal
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        with suppress(OSError):
            process.kill()


def cli_lines(args, payload, cwd, env, cancel, on_event, consume, timeout=110):
    def work(relay, emit):
        try:
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=cwd, env=env, shell=False, creationflags=WINDOW_FLAGS,
                                  start_new_session=os.name != "nt") as process:
                relay.attach(lambda: finish_process(process))
                errors = bytearray()

                def drain():
                    with suppress(OSError):
                        while chunk := process.stderr.read1(4096):
                            if len(errors) < 64000:
                                errors.extend(chunk)

                def feed():
                    with suppress(OSError):
                        process.stdin.write(payload)
                        process.stdin.close()

                stderr = threading.Thread(target=drain, daemon=True)
                stderr.start()
                writer = threading.Thread(target=feed, daemon=True)
                writer.start()
                consumed = 0
                try:
                    while line := process.stdout.readline(MAX_RESPONSE + 1):
                        consumed += len(line)
                        if consumed > MAX_RESPONSE:
                            raise ProviderError(code="response")
                        consume(decode_object(line),emit)
                    status = process.wait()
                    stderr.join(timeout=.3)
                finally:
                    finish_process(process)
                    writer.join(timeout=.3)
                if status:
                    raise cli_error(errors.decode("utf-8", errors="replace"))
        except OSError:
            raise ProviderError(code="network") from None
    return Relay(cancel).run(work, on_event, timeout)


def decode_object(raw):
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, RecursionError):
        raise ProviderError(code="response") from None


def sse(response):
    parts, total = [], 0
    while line := response.readline(MAX_RESPONSE + 1):
        total += len(line)
        if total > MAX_RESPONSE:
            raise ProviderError(code="response")
        if line.startswith(b"data:"):
            parts.append(line[5:].strip())
        elif not line.strip() and parts:
            payload = b"\n".join(parts)
            parts.clear()
            if payload == b"[DONE]":
                yield None
                return
            yield decode_object(payload)
    if parts:
        raise ProviderError(code="response")


def ndjson(response):
    total = 0
    while line := response.readline(MAX_RESPONSE + 1):
        total += len(line)
        if total > MAX_RESPONSE:
            raise ProviderError(code="response")
        if line.strip():
            yield decode_object(line)


def http_call(url, headers, body, consume, *, cancel=None, on_event=None, timeout=110):
    parts = urlsplit(url)
    conn_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection

    def work(relay, emit):
        connection = conn_type(parts.hostname, parts.port, timeout=min(8, timeout))
        try:
            # Connect first. If DNS/TLS finished after cancellation, attach refuses to send.
            connection.connect()
            stream_socket = connection.sock

            def abort():
                with suppress(OSError):
                    stream_socket.shutdown(socket.SHUT_RDWR)

            relay.attach(abort)
            if relay.stopped.is_set() or (cancel and cancel.is_set()):
                raise ProviderError(code="cancelled")
            stream_socket.settimeout(timeout)
            connection.request("POST" if body is not None else "GET",
                               (parts.path or "/") + ("?" + parts.query if parts.query else ""),
                               json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                               headers=headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise ProviderError(code=classify(response.status))
                return consume(response, emit)
        except TimeoutError:
            raise ProviderError(code="timeout") from None
        except (http.client.HTTPException, OSError):
            raise ProviderError(code="network") from None
        finally:
            connection.close()

    return Relay(cancel).run(work, on_event, timeout)


def read_json(response, _emit=None):
    raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ProviderError(code="response")
    return decode_object(raw)

