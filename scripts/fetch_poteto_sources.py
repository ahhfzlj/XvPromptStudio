"""Fetch approved public material. This is a build script; the app never imports it."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
REVISION = "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
RAW = f"https://raw.githubusercontent.com/cursor/plugins/{REVISION}/pstack/"
BLOB = f"https://github.com/cursor/plugins/blob/{REVISION}/pstack/"
CATALOGS = ("https://poteto.fyi/", "https://poteto.fyi/prompts/")


def get(url):
    request = Request(url, headers={"User-Agent": "XvPromptStudio-source-verifier/1.0"})
    with urlopen(request, timeout=30) as response:
        if not response.geturl().startswith(("https://raw.githubusercontent.com/", "https://poteto.fyi/")):
            raise ValueError("Unexpected source redirect")
        data = response.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("Source exceeds size limit")
    return data.decode("utf-8")


def main():
    today = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    license_text = get(RAW + "LICENSE")
    if "MIT License" not in license_text or "Lauren Tan" not in license_text:
        raise SystemExit("Upstream license could not be verified")

    curriculum = json.loads((ROOT / "scripts/curriculum.json").read_text(encoding="utf-8"))
    entries = []
    for metadata in curriculum:
        source = metadata.pop("source")
        original = get(RAW + source)
        if len(original.strip()) < 70 or original.lstrip().startswith("<"):
            raise SystemExit(f"Unexpected source document: {source}")
        entries.append({
            **metadata, "verbatim_en": original, "source_url": BLOB + source,
            "raw_url": RAW + source, "source_type": "primary_mit",
            "verified_at": today, "revision": REVISION,
            "sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
        })
        print(f"VERIFIED {source} ({len(original)} chars)")

    references = []
    for url in CATALOGS:
        try:
            page = get(url)
            title = re.search(r"<title>(.*?)</title>", page, re.I | re.S)
            references.append({"url": url, "title": title.group(1).strip() if title else url,
                               "source_type": "curated_reference", "checked_at": today})
            print(f"REFERENCE {url} ({len(page)} chars)")
        except (OSError, ValueError) as exc:
            references.append({"url": url, "source_type": "unavailable", "checked_at": today,
                               "error": type(exc).__name__})
            print(f"UNAVAILABLE {url}: {type(exc).__name__}")

    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "PSTACK-LICENSE.txt").write_text(license_text, encoding="utf-8", newline="")
    data = {"schema": 1, "revision": REVISION, "catalogs": references, "entries": entries}
    (assets / "seed_kb.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8", newline="\n")
    print(f"SEED {len(entries)} verified first-party texts")


if __name__ == "__main__":
    main()
