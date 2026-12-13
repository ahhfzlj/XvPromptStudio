"""Native regression against a separate copy of the V2 executable."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
PROOF=ROOT/"build/.proof"
FILENAME="XvPromptStudio.exe"


def check(folder,name,model=False,proof_prefix="v2-native",initial_only=False):
    executable=folder/FILENAME
    output=PROOF/f"{proof_prefix}-{name}.json"
    output.unlink(missing_ok=True)
    start=time.perf_counter()
    args=[str(executable),"--smoke-file",str(output)]
    if model:
        args.append("--smoke-model")
        if initial_only:
            args.append("--smoke-initial-only")
    process=subprocess.Popen(args,cwd=folder)
    try:
        code=process.wait(timeout=254 if model else 22)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
        raise RuntimeError("EXE did not exit: "+name) from None
    pixels=json.loads(output.read_text(encoding="utf-8"))
    pixels.update(exit_code=code,wall_ms=round((time.perf_counter()-start)*1000),sha256=hashlib.sha256(executable.read_bytes()).hexdigest())
    with closing(sqlite3.connect(folder/"data/xv.sqlite3")) as conn:
        pixels["compiled_runs"]=conn.execute("SELECT count(*) FROM compile_runs").fetchone()[0]
    output.write_text(json.dumps(pixels,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    assert code==0 and pixels.get("passed") and pixels["elapsed_ms"]<=5000,pixels.get("status",pixels)
    assert pixels["compiled_runs"]==((1 if initial_only else 2) if model else 0),pixels
    print(f"PASS {name}: WebView2 {pixels['elapsed_ms']} ms, compiled_runs {pixels['compiled_runs']}, exit {code}",flush=True)
    return pixels


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--bundle",type=Path,default=ROOT/"build/.stage/XvPromptStudio")
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--initial-only",action="store_true")
    parser.add_argument("--proof-prefix",default="v2-native")
    args=parser.parse_args()
    PROOF.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xv-v2-native-",dir=PROOF) as folder:
        base=Path(folder)
        scenarios=[("default",base/"XvPromptStudio"),("unicode",base/"含中文 与空格"/"XvPromptStudio")]
        if args.live:
            scenarios.append(("codex",base/"live"/"XvPromptStudio"))
        for name,path in scenarios:
            shutil.copytree(args.bundle,path,ignore=shutil.ignore_patterns("data"))
            check(path,name,model=name=="codex",proof_prefix=args.proof_prefix,initial_only=args.initial_only)
    return 0

if __name__=="__main__":
    raise SystemExit(main())
