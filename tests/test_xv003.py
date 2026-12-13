"""Wire-level regression tests for XV-003, using synthetic requests only."""
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ai_providers import CliAdapter, ProviderError, clean_config
from db import Store
from provider_http import HttpAdapter
from provider_transport import cli_lines, http_call, read_json


def sse(*frames, done=False):
    value = b"".join(b"data: "+json.dumps(frame).encode()+b"\n\n" for frame in frames)
    return value+(b"data: [DONE]\n\n" if done else b"")


@contextmanager
def peer(status=200, response=b"{}", hold=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def transfer(self):
            payload = self.rfile.read(int(self.headers.get("Content-Length","0")))
            calls.append((self.command,self.path,dict(self.headers),json.loads(payload) if payload else None))
            self.send_response(status)
            if hold is None:
                self.send_header("Content-Length",str(len(response)))
            self.end_headers()
            with suppress(OSError):
                self.wfile.write(response)
                self.wfile.flush()
                if hold:
                    self.connection.settimeout(3)
                    hold.set()
                    if self.connection.recv(1)==b"":
                        hold.closed.set()

        do_GET = do_POST = transfer

        def log_message(self,*_):
            pass

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}",calls
        finally:
            server.shutdown()
            thread.join(3)


def local_adapter(name,url,**values):
    config = clean_config({"enabled":True,"provider":name,"model":"fixture-model",**values})
    return HttpAdapter({**config,"endpoint":url},"fixture-key")


class StreamingHttpTests(unittest.TestCase):
    def test_deepseek_real_sse_lines_and_cost(self):
        response = sse(
            {"choices":[{"delta":{"reasoning_content":"private reasoning"}}]},
            {"model":"fixture-model","choices":[{"delta":{"content":"结果"}}]},
            {"choices":[{"finish_reason":"stop"}],"usage":{"prompt_tokens":100,
                "completion_tokens":25,"prompt_cache_hit_tokens":80,"prompt_cache_miss_tokens":20}},done=True)
        with peer(response=response) as (url,calls):
            with_events=[]
            result=local_adapter("deepseek",url,thinking="enabled",effort="low",input_price=4,cache_price=1,output_price=8
                                 ).generate("一段测试输入",on_event=with_events.append)
        method,path,headers,body=calls[0]
        self.assertEqual((method,path),("POST","/chat/completions"))
        self.assertEqual(headers["Authorization"],"Bearer fixture-key")
        self.assertEqual(body["thinking"],{"type":"enabled"})
        self.assertEqual(body["reasoning_effort"],"low")
        self.assertEqual(body["stream_options"],{"include_usage":True})
        self.assertNotIn("temperature",body)
        self.assertNotIn("tools",body)
        self.assertEqual(result["text"],"结果")
        self.assertEqual(result["billing"],"api")
        self.assertEqual(result["usage"]["cache_hit_tokens"],80)
        self.assertEqual(result["usage"]["cache_miss_tokens"],20)
        self.assertAlmostEqual(result["estimate"]["amount"],.00036)
        self.assertEqual(with_events,[{"type":"thinking"},{"type":"delta","text":"结果"}])

    def test_model_listing_and_pinned_official_destination(self):
        response=json.dumps({"data":[{"id":"new-model","name":"动态模型",
                                      "effort":{"supported_levels":["low","max"]}}]}).encode()
        with peer(response=response) as (url,calls):
            models=local_adapter("deepseek",url).list_models()
        self.assertEqual(calls[0][:2],("GET","/models"))
        self.assertEqual(models,[{"id":"new-model","label":"动态模型","efforts":["low","max"]}])
        profile=clean_config({"enabled":True,"provider":"deepseek","endpoint":"https://other.example",
                              "thinking":"disabled","effort":"high","model":"new-model"})
        self.assertEqual(profile["endpoint"],"https://api.deepseek.com")
        body=HttpAdapter(profile,"key").request("sample")[1]
        self.assertEqual(body["thinking"],{"type":"disabled"})
        self.assertNotIn("reasoning_effort",body)

    def test_supported_legacy_protocols(self):
        variants={
            "openai":("/chat/completions",sse({"choices":[{"delta":{"content":"reply"}}]},done=True)),
            "gemini":("/models/fixture-model:streamGenerateContent?alt=sse",sse(
                {"candidates":[{"content":{"parts":[{"text":"reply"}]},"finishReason":"STOP"}]})),
            "claude":("/messages",sse({"type":"content_block_delta","delta":{"type":"text_delta","text":"reply"}},
                                     {"type":"message_stop"})),
            "ollama":("/api/generate",b'{"response":"reply","done":false}\n{"done":true,"eval_count":2}\n')}
        for name,(path,response) in variants.items():
            with self.subTest(name=name),peer(response=response) as (url,calls):
                value=local_adapter(name,url).generate("sample")
                self.assertEqual(value["text"],"reply")
                self.assertEqual(calls[0][1],path)
                self.assertEqual(value["billing"],"local" if name=="ollama" else "api")
                self.assertIsNone(value["estimate"])

    def test_classifies_status_interruption_and_truncated_stream(self):
        for status,code in ((401,"credentials"),(403,"credentials"),(404,"model"),(429,"quota"),(503,"network")):
            with self.subTest(status=status),peer(status) as (url,_):
                with self.assertRaises(ProviderError) as err:
                    local_adapter("deepseek",url).generate("sample")
                self.assertEqual(err.exception.code,code)
        for data in (b"data: {broken}\n\n",sse({"choices":[{"delta":{"content":"unterminated"}}]})):
            with peer(response=data) as (url,_):
                with self.assertRaises(ProviderError) as err:
                    local_adapter("deepseek",url).generate("sample")
                self.assertEqual(err.exception.code,"response")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
            with self.assertRaises(ProviderError) as err:
                http_call(f"http://127.0.0.1:{port}/",{},None,read_json)
            self.assertEqual(err.exception.code,"network")

    def test_cancel_closes_tcp_and_timeout_while_waiting(self):
        for timeout,code in ((10,"cancelled"),(.30,"timeout")):
            hold=threading.Event()
            hold.closed=threading.Event()
            cancel=threading.Event()
            with self.subTest(code=code),peer(response=b"",hold=hold) as (url,_):
                def stop():
                    if hold.wait(2):
                        cancel.set()
                if code=="cancelled":
                    threading.Thread(target=stop,daemon=True).start()
                start=time.monotonic()
                with self.assertRaises(ProviderError) as err:
                    http_call(url,{},None,read_json,cancel=cancel,timeout=timeout)
                self.assertEqual(err.exception.code,code)
                self.assertLess(time.monotonic()-start,1.5)
                self.assertTrue(hold.closed.wait(2))


class AntigravityTests(unittest.TestCase):
    def test_locked_arguments_actual_ndjson_transport_and_unicode(self):
        executable=Path("C:/Fixtures/agy.exe")
        seen=[]
        def run_fixture(args,payload,cwd,env,cancel,on_event,consume):
            self.assertEqual(list(cwd.iterdir()),[])
            self.assertEqual(args[0],str(executable))
            self.assertIn("--sandbox",args)
            self.assertIn("--disable-slash-commands",args)
            self.assertNotIn("--dangerously-skip-permissions",args)
            self.assertEqual(args[args.index("--mode")+1],"plan")
            self.assertEqual(args[args.index("--effort")+1],"low")
            policy=json.loads(Path(args[args.index("--settings")+1]).read_text())
            self.assertEqual(set(policy["permissions"]["deny"]),
                             {"read_file(*)","write_file(*)","command(*)","read_url(*)","execute_url(*)","mcp(*)"})
            self.assertFalse(policy["useG1Credits"])
            self.assertFalse(policy["permissions"]["allow"])
            self.assertNotIn("GEMINI_API_KEY",env)
            self.assertIn("你好\n第二行",json.loads(payload)["message"]["content"])
            frames=[
                {"event":"init","init":{"model":"fixture-model"}},
                {"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"结果"}},
                {"event":"result","result":{"response":"结果","status":"SUCCESS","num_turns":1,"usage":{"input_tokens":4}}}]
            script="import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write("+repr(
                b"".join(json.dumps(frame).encode()+b"\n" for frame in frames))+")"
            cli_lines([sys.executable,"-c",script],payload,cwd,env,cancel,on_event,consume)
        with patch("ai_providers.antigravity_isolated",return_value=True),patch("ai_providers.cli_lines",side_effect=run_fixture),\
                patch.dict("os.environ",{"GEMINI_API_KEY":"fixture-key"}):
            result=CliAdapter({"provider":"antigravity","model":"fixture-model","effort":"low"},executable
                              ).generate("你好\n第二行",on_event=seen.append)
        self.assertEqual(result["text"],"结果")
        self.assertEqual(result["billing"],"subscription")
        self.assertEqual(result["usage"],{"input_tokens":4})
        self.assertEqual(seen,[{"type":"delta","text":"结果"}])

    def test_global_extensions_fail_closed_and_never_start(self):
        client=CliAdapter({"provider":"antigravity","model":"fixture-model"},Path("agy.exe"))
        with patch("ai_providers.antigravity_isolated",return_value=False),patch("ai_providers.cli_lines") as start:
            with self.assertRaises(ProviderError) as err:
                client.generate("sample")
            self.assertEqual(err.exception.code,"unsafe")
            start.assert_not_called()

    def test_unexpected_tool_event_is_rejected(self):
        def run(_args,_payload,_cwd,_env,_cancel,_on_event,consume):
            consume({"event":"step_update","step_update":{"step_type":"run_command"}},lambda _:None)
        with patch("ai_providers.antigravity_isolated",return_value=True),patch("ai_providers.cli_lines",side_effect=run):
            with self.assertRaises(ProviderError) as err:
                CliAdapter({"provider":"antigravity","model":"fixture-model"},Path("agy.exe")).generate("sample")
            self.assertEqual(err.exception.code,"unsafe")

    def test_cli_cancel_and_targeted_classification(self):
        with tempfile.TemporaryDirectory() as folder:
            active,cancel=threading.Event(),threading.Event()
            def see(*_):
                active.set()
                cancel.set()
            script='import time; print("{\\"event\\":\\"init\\"}",flush=True); time.sleep(20)'
            with self.assertRaises(ProviderError) as err:
                cli_lines([sys.executable,"-c",script],b"",folder,None,cancel,None,see,timeout=4)
            self.assertTrue(active.is_set())
            self.assertEqual(err.exception.code,"cancelled")
            error='import sys; print("429 quota",file=sys.stderr); sys.exit(1)'
            with self.assertRaises(ProviderError) as err:
                cli_lines([sys.executable,"-c",error],b"",folder,None,None,None,see,timeout=4)
            self.assertEqual(err.exception.code,"quota")


class ProfilesTests(unittest.TestCase):
    def test_flat_settings_migrate_and_survive_switching_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(folder)
            legacy={"provider":"claude","enabled":True,"model":"prior-model",
                    "endpoint":"https://api.anthropic.com/v1"}
            with store.connection() as conn:
                conn.execute("INSERT INTO settings VALUES ('ai',?)",(json.dumps(legacy),))
            self.assertEqual(store.settings(),legacy)
            store.set_settings(clean_config({"provider":"deepseek","enabled":True,"model":"new","thinking":"enabled",
                                             "effort":"low","input_price":1,"output_price":3}))
            store.set_settings(clean_config({"provider":"codex","enabled":False,"model":"test","effort":"high"}))
            data=Store(folder).settings_profiles()
            self.assertEqual(data["active_provider"],"codex")
            self.assertEqual(data["profiles"]["deepseek"]["effort"],"low")
            self.assertEqual(data["profiles"]["deepseek"]["output_price"],3)
            self.assertEqual(data["profiles"]["claude"]["model"],"prior-model")
            self.assertNotIn("settings",store.backup())

