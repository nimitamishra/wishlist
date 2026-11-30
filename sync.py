#!/usr/bin/env python3
"""
Keep your wishlist data in a private GitHub repo, so the "Add links" GitHub
Action (used from your phone) and this laptop share the same items.

    python3 sync.py setup     # one-time: create the private data repo + Action key
    python3 sync.py clone     # on another laptop: fetch the data repo
    python3 sync.py pull      # get changes (e.g. links added from your phone)
    python3 sync.py push      # send this laptop's changes
    python3 sync.py status

The data repo is checked out in `.data/` (git-ignored). The app keeps working
on the files next to it (wishlist.xlsx, user_items.json, ...): `pull` and
`push` copy them in and out of `.data/`. The local server pulls when it starts
and when the page loads, and pushes after every add / edit / delete, so you
rarely need to run this by hand.

If both sides changed while apart (offline laptop + a phone add), `pull`
merges per item instead of failing: added items from both sides are kept, an
edit made on this laptop wins over a conflicting one, and data.json is rebuilt.

Nothing here runs unless `.data/` exists, so without setup the app is unchanged.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_REPO = HERE / ".data"
BRANCH = "main"
# Personal files that live in the data repo (all git-ignored on main).
DATA_FILES = ["wishlist.xlsx", "user_items.json", "overrides.json", "cache.json",
              "data.json", "my_sizes.json"]
DATA_DIRS = ["images"]
LABEL = "add-links"

# One sync at a time; the server also holds this while it writes data files.
LOCK = threading.RLock()


def _git_bin():
    for c in (shutil.which("git"), "/usr/bin/git", "/opt/homebrew/bin/git"):
        if not c:
            continue
        try:
            subprocess.run([c, "--version"], capture_output=True, check=True)
            return c
        except Exception:
            continue
    raise RuntimeError("couldn't find a working git")


def git(*args, cwd=None, check=True, text=True):
    r = subprocess.run([_git_bin(), *args], cwd=cwd or DATA_REPO, capture_output=True, text=text)
    if check and r.returncode != 0:
        err = r.stderr if text else r.stderr.decode(errors="replace")
        raise RuntimeError(f"git {' '.join(args)} failed: {err.strip()}")
    return r.stdout.strip() if text else r.stdout


def enabled():
    return (DATA_REPO / ".git").exists()


# --------------------------------------------------------------------------- #
# Copy between the app folder and the data repo
# --------------------------------------------------------------------------- #
def _paths(root):
    """Relative paths of the personal data files present under root."""
    out = [f for f in DATA_FILES if (root / f).is_file()]
    for d in DATA_DIRS:
        if (root / d).is_dir():
            out += [str(p.relative_to(root)) for p in sorted((root / d).rglob("*"))
                    if p.is_file() and p.name != ".DS_Store"]
    return out


def _copy(src_root, dst_root):
    changed = []
    for rel in _paths(src_root):
        src, dst = src_root / rel, dst_root / rel
        data = src.read_bytes()
        if dst.is_file() and dst.read_bytes() == data:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        changed.append(rel)
    return changed


def stage():
    """App folder -> .data (never deletes: a missing local file isn't a delete)."""
    return _copy(HERE, DATA_REPO)


def restore():
    """.data -> app folder."""
    return _copy(DATA_REPO, HERE)


def _commit(message, always=False):
    git("add", "-A")
    if not always and not git("status", "--porcelain"):
        return False
    ident = []
    if not git("config", "user.email", check=False):
        ident = ["-c", "user.name=wishlist", "-c", "user.email=wishlist@users.noreply.github.com"]
    git(*ident, "commit", "-q", "-m", message)
    return True


# --------------------------------------------------------------------------- #
# Three-way merge of the data files
# --------------------------------------------------------------------------- #
_MISSING = object()


def _item_key(it):
    if isinstance(it, dict):
        return it.get("url") or it.get("added") or json.dumps(it, sort_keys=True)
    return json.dumps(it, sort_keys=True)


def _merge_values(b, o, t, path):
    if o == t:
        return o
    if o == b:
        return t
    if t == b:
        return o
    # Both changed.
    if path == "cache.json" and isinstance(o, dict) and isinstance(t, dict):
        # A url's cache entry: keep the fresher check, but keep all price history.
        newer = o if str(o.get("checked") or "") >= str(t.get("checked") or "") else t
        hist = []
        for h in (t.get("history") or []) + (o.get("history") or []):
            if h not in hist:
                hist.append(h)
        hist.sort(key=lambda h: json.dumps(h))
        return {**newer, "history": hist}
    if all(isinstance(x, dict) for x in (o, t)) and (b is _MISSING or isinstance(b, dict)):
        return _merge_dicts(b if isinstance(b, dict) else {}, o, t, path)
    return o  # this laptop wins


def _merge_dicts(b, o, t, path):
    out = {}
    for k in list(o) + [k for k in t if k not in o]:
        v = _merge_values(b.get(k, _MISSING), o.get(k, _MISSING), t.get(k, _MISSING), path)
        if v is not _MISSING:
            out[k] = v
    return out


def merge_json(path, base, ours, theirs):
    """3-way merge of one JSON data file. Lists (user_items.json) are merged
    per item, keyed by link (or added-time)."""
    if isinstance(ours, list) or isinstance(theirs, list):
        as_d = lambda xs: {_item_key(x): x for x in (xs or [])} if isinstance(xs, list) else {}
        merged = _merge_dicts(as_d(base), as_d(ours), as_d(theirs), path)
        return list(merged.values())
    return _merge_dicts(base if isinstance(base, dict) else {},
                        ours if isinstance(ours, dict) else {},
                        theirs if isinstance(theirs, dict) else {}, path)


def _blob(rev, path):
    r = subprocess.run([_git_bin(), "show", f"{rev}:{path}"], cwd=DATA_REPO, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def _merge_diverged(remote_ref, log):
    base = git("merge-base", "HEAD", remote_ref)
    names = set()
    for rev in (base, "HEAD", remote_ref):
        names |= set(git("ls-tree", "-r", "--name-only", rev).splitlines())
    # Record the merge with both parents, then write the merged files ourselves.
    git("merge", "-q", "--no-commit", "-s", "ours", remote_ref)
    rebuild = False
    for path in sorted(names):
        b, o, t = _blob(base, path), _blob("HEAD", path), _blob(remote_ref, path)
        if o == t or t == b:
            continue
        if o == b:
            result = t
        elif path == "data.json":
            result, rebuild = t, True  # derived; rebuilt below
        elif path.endswith(".json"):
            load = lambda x: json.loads(x) if x else None
            try:
                merged = merge_json(path, load(b), load(o), load(t))
                result = (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode()
                rebuild = True
            except ValueError:
                result = o
        else:
            result = o  # binary (spreadsheet, photo) changed on both: keep this laptop's
        dst = DATA_REPO / path
        if result is None:
            dst.unlink(missing_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(result)
        log(f"  merged {path}")
    return rebuild


# --------------------------------------------------------------------------- #
# pull / push
# --------------------------------------------------------------------------- #
def _is_ancestor(a, b):
    return subprocess.run([_git_bin(), "merge-base", "--is-ancestor", a, b],
                          cwd=DATA_REPO, capture_output=True).returncode == 0


def pull(log=print, rebuild_fn=None):
    """Bring in remote changes. Local edits are committed first, so nothing is
    lost. Returns True if the app's files changed."""
    if not enabled():
        return False
    with LOCK:
        stage()
        _commit("Laptop edits")
        git("fetch", "-q", "origin", BRANCH)
        remote = f"origin/{BRANCH}"
        if _is_ancestor(remote, "HEAD"):
            return False  # nothing new
        if _is_ancestor("HEAD", remote):
            git("merge", "-q", "--ff-only", remote)
            rebuild = False
        else:
            log("Both sides changed — merging.")
            rebuild = _merge_diverged(remote, log)
            _commit("Merge phone and laptop changes", always=True)  # finishes the merge
        changed = restore()
        if rebuild:
            (rebuild_fn or _rebuild)()
            stage()
            _commit("Rebuild data.json after merge")
        if changed:
            log(f"Pulled: {', '.join(changed)}")
        return bool(changed) or rebuild


def _rebuild():
    import build
    build.main(fetch=False)


def push(message="Update wishlist", log=print):
    """Commit the app's data files and push them. Retries once after pulling
    if the remote moved meanwhile."""
    if not enabled():
        return False
    with LOCK:
        stage()
        _commit(message)
        for attempt in range(3):
            r = subprocess.run([_git_bin(), "push", "-q", "origin", f"HEAD:{BRANCH}"],
                               cwd=DATA_REPO, capture_output=True, text=True)
            if r.returncode == 0:
                log("Pushed data.")
                return True
            if attempt == 2:
                raise RuntimeError(f"push failed: {r.stderr.strip()}")
            pull(log=log)
    return False


def push_async(message="Update wishlist"):
    """Fire-and-forget push for the local server (it shouldn't block the UI)."""
    if not enabled():
        return

    def run():
        try:
            push(message, log=lambda *a: None)
        except Exception as e:
            print(f"[sync] push failed (will retry next change): {e}", file=sys.stderr)

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# setup / clone
# --------------------------------------------------------------------------- #
def _app_repo():
    remote = git("remote", "get-url", "origin", cwd=HERE)
    path = remote.split("github.com")[-1].lstrip(":/").removesuffix(".git")
    return "/".join(path.split("/")[:2])


def _gh(*args, check=True, input=None):
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("needs the GitHub CLI: brew install gh && gh auth login")
    r = subprocess.run([gh, *args], capture_output=True, text=True, input=input)
    if check and r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()}")
    return r


def clone(data_repo=None, log=print):
    app = _app_repo()
    data_repo = data_repo or f"{app.split('/')[0]}/wishlist-data"
    if enabled():
        log(f".data/ already set up.")
    else:
        _gh("repo", "clone", data_repo, str(DATA_REPO))
    with LOCK:
        if git("rev-parse", "--verify", "-q", "HEAD", check=False):
            stage()          # keep anything only this laptop has
            _commit("Laptop edits")
            pull(log=log)
            restore()
    log(f"Data repo {data_repo} is in .data/.")


def setup(data_repo=None, log=print):
    app = _app_repo()
    owner = app.split("/")[0]
    data_repo = data_repo or f"{owner}/wishlist-data"
    log(f"App repo:  {app} (public)\nData repo: {data_repo} (private)")

    # 1. private data repo
    if _gh("repo", "view", data_repo, check=False).returncode != 0:
        _gh("repo", "create", data_repo, "--private",
            "--description", "Personal data for my wishlist app (private)")
        log("  created private repo")
    if not enabled():
        _gh("repo", "clone", data_repo, str(DATA_REPO))
    with LOCK:
        if not git("rev-parse", "--verify", "-q", "HEAD", check=False):
            git("checkout", "-q", "-b", BRANCH, check=False)
            (DATA_REPO / "README.md").write_text(
                f"Private data for https://github.com/{app} — managed by sync.py; "
                "don't make this repo public.\n")
        stage()
        _commit("Wishlist data")
        push(log=log)

    # 2. a deploy key that lets the Action read + write only the data repo
    has_secret = "DATA_DEPLOY_KEY" in _gh("secret", "list", "-R", app, check=False).stdout
    if not has_secret:
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                            f"{app} actions", "-f", str(key)], check=True)
            _gh("repo", "deploy-key", "add", str(key) + ".pub", "-R", data_repo,
                "--allow-write", "--title", f"{app} add-links action")
            _gh("secret", "set", "DATA_DEPLOY_KEY", "-R", app, input=key.read_text())
        log("  added a write deploy key to the data repo and saved it as the "
            "DATA_DEPLOY_KEY Actions secret")
    _gh("variable", "set", "WISHLIST_DATA_REPO", "-R", app, "--body", data_repo)
    _gh("label", "create", LABEL, "-R", app, "--force", "--color", "c8728a",
        "--description", "Add these links to the wishlist (owner only)")
    log("Done. Open your site with #owner at the end once on your phone to show "
        "the Add links button.")


def status(log=print):
    if not enabled():
        log("Sync is off (no .data/). Run: python3 sync.py setup")
        return
    git("fetch", "-q", "origin", BRANCH, check=False)
    ahead_behind = git("rev-list", "--left-right", "--count", f"HEAD...origin/{BRANCH}", check=False)
    local = [p for p in _paths(HERE)
             if not (DATA_REPO / p).is_file() or (DATA_REPO / p).read_bytes() != (HERE / p).read_bytes()]
    a, _, b = ahead_behind.partition("\t")
    log(f"Data repo: {git('remote', 'get-url', 'origin')}")
    log(f"Unsaved local changes: {', '.join(local) or 'none'}")
    log(f"Commits to push: {a or '?'} · to pull: {b or '?'}")


def main(argv):
    cmd = argv[0] if argv else "status"
    rest = argv[1:]
    if cmd == "setup":
        setup(rest[0] if rest else None)
    elif cmd == "clone":
        clone(rest[0] if rest else None)
    elif cmd == "pull":
        pull()
    elif cmd == "push":
        msg = rest[rest.index("-m") + 1] if "-m" in rest else "Update wishlist"
        push(msg)
    elif cmd == "restore":   # CI: data repo checked out by the workflow -> app folder
        restore()
    elif cmd == "status":
        status()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except RuntimeError as e:
        print(f"sync: {e}")
        sys.exit(1)
