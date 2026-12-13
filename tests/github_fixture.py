"""Serve the real Xv UI/store against deterministic GitHub responses only."""
from argparse import ArgumentParser
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import github_catalog
import server

SKILL = "skills/example/SKILL.md"
REPO = "owner/repo"
revisions = {}
downloaded = set()


def get(path):
    if path.startswith("/search/repositories?"):
        return {"items": [{"full_name": name, "private": False, "default_branch": "main",
                           "description": "Offline example", "html_url": "https://github.com/" + name}
                          for name in ("different/repo", REPO)]}
    if path == "/repos/" + REPO:
        return {"full_name": REPO, "private": False, "default_branch": "main"}
    n = min(2, len(downloaded) + 1)
    sha = ("a" if n == 1 else "b") * 40
    tree = ("c" if n == 1 else "d") * 40
    if path == f"/repos/{REPO}/commits/main":
        return {"sha": sha, "commit": {"tree": {"sha": tree}}}
    if path == f"/repos/{REPO}/git/trees/main?recursive=1":
        revisions[sha] = (f"---\nname: github-ui-example\nlicense: MIT\ndescription: Fixture revision {n}\n"
                          f"---\n\nShow sample number {n}.\n").encode()
        return {"sha": tree, "truncated": False,
                "tree": [{"type": "blob", "mode": "100644", "size": len(revisions[sha]),
                          "path": p} for p in ("skills/other/SKILL.md", SKILL)]}
    raise AssertionError("Unexpected GitHub API request: " + path)


def raw(repo, sha, path):
    if (repo, path) != (REPO, SKILL):
        raise AssertionError("Unexpected skill or repository")
    downloaded.add(sha)
    return revisions[sha]


def offline(*args, **kwargs):
    raise AssertionError("No outbound connections or model calls in this fixture")


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    directory = Path(parser.parse_args().data_dir).resolve()
    if directory.exists() or not directory.parent.name.startswith("github-edge-"):
        raise ValueError("Expected fresh disposable profile")
    github_catalog.get = get
    github_catalog.raw = raw
    server.generate = offline
    socket.create_connection = offline
    with server.XvServer(ROOT, directory) as app:
        print(app.url, flush=True)
        app.serve_forever()
