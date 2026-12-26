"""Package only a clean Full candidate. Never read files from an installation."""
from hashlib import file_digest
from pathlib import Path
import re
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from semantic import TOKENIZER, WEIGHTS

FILES = {"XvPromptStudio.exe", "ONNX-LICENSE.txt", "PSTACK-LICENSE.txt",
         "ThirdPartyNotices.txt", "使用说明.txt", "智能调度说明.txt", "周报002落地记录.md"}
MODEL = {"models/bge-m3/" + name for name in ("tokenizer.json", "model_int8.onnx", "BGE-LICENSE.txt")}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def manifest(folder):
    files = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if (path.is_symlink() or path.is_junction() or path.name.casefold() == "data"
                or path.name.startswith(".") or re.search(r"\.(sqlite\d*|db|log|pem|key|bin)(-|$)", path.name, re.I)):
            raise ValueError(f"Unsafe release entry: {relative}")
        if path.is_dir():
            continue
        if relative not in FILES | MODEL and not relative.startswith(("_internal/", "numpy-licenses/")):
            raise ValueError(f"Unknown release file: {relative}")
        files[relative] = path
    required = FILES | MODEL | {"_internal/web/app.js", "_internal/assets/seed_kb.json"}
    if missing := required - files.keys():
        raise ValueError(f"Incomplete release: {missing}")
    for name, expected in (("tokenizer.json", TOKENIZER), ("model_int8.onnx", WEIGHTS)):
        if digest(files["models/bge-m3/" + name]) != expected:
            raise ValueError(f"Model checksum mismatch: {name}")
    return files


def package(candidate, version):
    if not re.fullmatch(r"[A-Za-z0-9-]+", candidate) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid candidate or version")
    stage = ROOT / "build/.stage"
    folder = stage / candidate / "XvPromptStudio"
    if folder.resolve() != folder or folder.is_junction():
        raise ValueError("Unexpected release directory")
    files = manifest(folder)
    if not files["使用说明.txt"].read_text("utf-8-sig").startswith("XvPromptStudio " + version + " "):
        raise ValueError("Version mismatch")
    out = ROOT / "dist" / ("release-" + version)
    out.mkdir(parents=True, exist_ok=False)
    checks = []
    for edition in ("Lite", "Full"):
        target = out / f"XvPromptStudio-v{version}-{edition}.zip"
        with ZipFile(target, "x", ZIP_DEFLATED, compresslevel=3) as archive:
            for name, source in files.items():
                if edition == "Full" or name not in MODEL:
                    archive.write(source, "XvPromptStudio/" + name)
        with ZipFile(target) as archive:
            if damaged := archive.testzip():
                raise ValueError(f"Damaged entry: {damaged}")
        checks.append(f"{digest(target)}  {target.name}\n")
        print(checks[-1], flush=True)
    (out / "SHA256SUMS.txt").write_text("".join(checks), encoding="ascii")


if __name__ == "__main__":
    package(*sys.argv[1:])
