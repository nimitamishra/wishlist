#!/usr/bin/env python3
"""
Publish a read-only copy of the wishlist to GitHub Pages.

    python3 publish.py              # build the site and push it to gh-pages
    python3 publish.py --dry-run    # just build .site/ locally to look at

What gets published (to the `gh-pages` branch only — `main` stays free of
personal data):
  - index.html in read-only mode: no add / edit / delete / Claude buttons
  - data.json, trimmed to what the page shows; items marked "Got it?" are left
    out so nobody buys something you already have
  - photos you uploaded (images/...) that published items use
  - suggestions.json

The gh-pages branch is force-pushed as a single commit each time, so old
snapshots don't pile up in its history. Note the site is public to anyone with
the link (GitHub Pages on a public repo).

The local app's "Publish" button runs this too, and so does the "Add links"
GitHub Action after adding links from your phone.
"""

import json
import os
import shutil
import subprocess
import sys
import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE / ".site"
DATA_FILE = HERE / "data.json"
BRANCH = "gh-pages"

KEEP_KEYS = ("id", "category", "fields", "url", "image", "live_price",
             "currency", "history", "colors")
DROP_FIELDS = {"link", "got it?"}  # "Link" is just the cell's display text


def _git_bin():
    """First git on PATH that actually runs (a stale /usr/local/bin/git can be
    the wrong CPU architecture on Apple-silicon Macs)."""
    candidates = [shutil.which("git"), "/usr/bin/git", "/opt/homebrew/bin/git"]
    for c in candidates:
        if not c:
            continue
        try:
            subprocess.run([c, "--version"], capture_output=True, check=True)
            return c
        except Exception:
            continue
    raise RuntimeError("couldn't find a working git")


def git(*args, cwd=HERE, check=True):
    r = subprocess.run([_git_bin(), *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def owned(item):
    for k, v in (item.get("fields") or {}).items():
        if k.strip().lower() == "got it?" and str(v).strip().lower() in ("true", "yes", "1"):
            return True
    return False


def public_data():
    data = json.loads(DATA_FILE.read_text())
    items = []
    for it in data.get("items", []):
        if owned(it):
            continue
        rec = {k: it.get(k) for k in KEEP_KEYS if k in it}
        rec["fields"] = {k: v for k, v in (it.get("fields") or {}).items()
                         if k.strip().lower() not in DROP_FIELDS}
        items.append(rec)
    cats = sorted({i["category"] for i in items})
    return {
        "generated": data.get("generated"),
        "published": datetime.datetime.now().isoformat(timespec="seconds"),
        "items": items,
        "categories": cats,
        "fx": data.get("fx", {}),
        "sizes": data.get("sizes", {}),
    }


def local_images(data):
    paths = set()
    for it in data["items"]:
        for src in [it.get("image")] + [c.get("image") for c in it.get("colors") or []]:
            if isinstance(src, str) and src.startswith("images/"):
                paths.add(src)
    return paths


def build_site(repo=None):
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir()
    data = public_data()
    page = (HERE / "index.html").read_text()
    flags = "window.WISHLIST_READONLY = true;"
    if repo:  # lets the owner's "Add links" button open an issue on this repo
        flags += f" window.WISHLIST_REPO = {json.dumps(repo)};"
    page = page.replace("</head>", f"<script>{flags}</script>\n</head>", 1)
    (SITE / "index.html").write_text(page)
    (SITE / "data.json").write_text(json.dumps(data, ensure_ascii=False))
    if (HERE / "suggestions.json").exists():
        shutil.copy(HERE / "suggestions.json", SITE / "suggestions.json")
    for rel in local_images(data):
        src = HERE / rel
        if src.is_file():
            (SITE / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, SITE / rel)
    (SITE / ".nojekyll").write_text("")
    return data


def pages_url():
    remote = git("remote", "get-url", "origin")
    # git@github.com:owner/repo.git | https://github.com/owner/repo(.git)
    path = remote.split("github.com")[-1].lstrip(":/").removesuffix(".git")
    owner, repo = path.split("/")[:2]
    if repo.lower() == f"{owner.lower()}.github.io":
        return f"https://{owner}.github.io/", owner, repo
    return f"https://{owner}.github.io/{repo}/", owner, repo


def ensure_pages_enabled(owner, repo):
    """Turn on GitHub Pages for the gh-pages branch (one-time). Needs `gh`."""
    gh = shutil.which("gh")
    if not gh:
        return "Enable Pages once: repo Settings → Pages → Branch: gh-pages / (root)."
    r = subprocess.run([gh, "api", f"repos/{owner}/{repo}/pages"], capture_output=True, text=True)
    if r.returncode == 0:
        return None
    r = subprocess.run([gh, "api", "-X", "POST", f"repos/{owner}/{repo}/pages",
                        "-f", f"source[branch]={BRANCH}", "-f", "source[path]=/"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return f"Couldn't enable Pages automatically ({r.stderr.strip()[:120]}). " \
               "Enable it once: repo Settings → Pages → Branch: gh-pages / (root)."
    return None


def publish(dry_run=False, log=print):
    try:
        url, owner, repo = pages_url()
    except Exception:
        url = owner = repo = None
    data = build_site(f"{owner}/{repo}" if owner else None)
    log(f"Built {SITE.name}/ with {len(data['items'])} items.")
    if dry_run:
        return {"ok": True, "url": url, "items": len(data["items"]), "dry_run": True}
    if not owner:
        raise RuntimeError("no GitHub 'origin' remote to publish to")
    # The GitHub Action passes a token URL here (its checkout's credentials
    # don't carry over to the fresh repo in .site/).
    remote = os.environ.get("PUBLISH_REMOTE") or git("remote", "get-url", "origin")
    git("init", "-q", "-b", BRANCH, cwd=SITE)
    git("add", "-A", cwd=SITE)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    git("commit", "-q", "-m", f"Publish wishlist {stamp}", cwd=SITE)
    git("push", "-q", "--force", remote, f"HEAD:{BRANCH}", cwd=SITE)
    log(f"Pushed to {BRANCH}.")
    note = None if os.environ.get("GITHUB_ACTIONS") else ensure_pages_enabled(owner, repo)
    if note:
        log(note)
    log(f"Live in a minute or two at {url}")
    return {"ok": True, "url": url, "items": len(data["items"]), "note": note}


if __name__ == "__main__":
    try:
        publish(dry_run="--dry-run" in sys.argv)
    except Exception as e:
        print(f"Publish failed: {e}")
        sys.exit(1)
