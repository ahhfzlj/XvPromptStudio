"""Opt-in: start one synthetic, real Codex optimization and cancel its live process."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from server import XvServer

PROOF = ROOT/"build/.proof"
OPENER = build_opener(ProxyHandler({}))


def run():
    native = json.loads((PROOF/"xv003-native-codex.json").read_text(encoding="utf8"))
    with tempfile.TemporaryDirectory(prefix="xv003-live-cancel-") as directory, XvServer(ROOT,directory) as server:
        server.store.set_settings({"provider":"codex","enabled":True})
        server.start()
        operation = "2"*32
        measured = {}
        popen = subprocess.Popen
        helper = None
        actual = None

        def request(path, body=None):
            headers = {"X-Xv-Token":server.token}
            if body is not None:
                headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode() if body is not None else None
            return OPENER.open(Request(server.origin+path,data=data,headers=headers),timeout=25)

        def cancel_active():
            nonlocal actual
            try:
                measured["active_before_cancel"] = actual.poll() is None
                measured["cancel_at"] = time.perf_counter()
                with request("/api/cancel",{"operation":operation}) as response:
                    measured["cancel_ack"] = json.load(response)["ok"]
            except (ValueError,OSError) as exc:
                measured["cancel_failure"] = type(exc).__name__

        def capture(args,**kwargs):
            nonlocal helper, actual
            process = popen(args,**kwargs)
            if Path(args[0]).name.casefold()=="codex.exe" and "exec" in args and "--json" in args:
                actual = process
                helper = threading.Timer(1.0,cancel_active)
                helper.start()
            return process

        try:
            frames = []
            with patch("provider_transport.subprocess.Popen",side_effect=capture):
                with request("/api/compile/stream",{
                    "operation":operation,"provider":"codex","confirmed":True,
                    "requirement":native["input"],"target":"generic"}) as response:
                    for line in response:
                        if line.startswith(b"data: "):
                            frames.append(json.loads(line[6:]))
            if helper:
                helper.join(4)
            with request("/api/library?kind=history") as response:
                history = json.load(response)["items"]
            assert measured.get("active_before_cancel") and measured.get("cancel_ack")
            assert frames[-1]["type"]=="error" and frames[-1]["code"]=="cancelled"
            assert actual is not None and actual.poll() is not None
            assert not history
            return {"active_before_cancel":True,"cancel_ack":True,
                    "exit_code":actual.returncode,"history_entries":len(history),
                    "error":frames[-1]["code"],"cancel_to_stream_end_ms":round(
                        (time.perf_counter()-measured["cancel_at"])*1000),
                    "published_events":[frame["type"] for frame in frames]}
        finally:
            server.shutdown()


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm",action="store_true",help="Permit one real subscription model attempt.")
    args = parser.parse_args()
    if not args.confirm:
        parser.error("This test needs --confirm and an authorized logged-in Codex subscription.")
    result = run()
    (PROOF/"xv003-live-cancel.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")
    print(json.dumps(result))

