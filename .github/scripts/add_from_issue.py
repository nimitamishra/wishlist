#!/usr/bin/env python3
"""
Used by .github/workflows/add-links.yml: read links from an "Add links" issue
(or the workflow_dispatch input), add them with add.py, and write a markdown
summary for the issue comment.

Input comes from environment variables (never interpolated into shell):
  ISSUE_BODY   the issue form body ("### Links\n\nhttps://…\n\n### Category …")
  LINKS / CATEGORY / WANT   workflow_dispatch inputs (used if ISSUE_BODY is empty)
Writes: $SUMMARY_FILE (markdown) and prints a one-line result.
"""

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
NO_RESPONSE = "_no response_"


def form_sections(body):
    """Issue-form markdown -> {heading lower: text}."""
    out, cur = {}, None
    for line in body.splitlines():
        m = re.match(r"^###\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1).strip().lower()
            out[cur] = ""
        elif cur:
            out[cur] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def clean(v):
    v = (v or "").strip()
    return "" if v.lower() == NO_RESPONSE else v


def find_urls(text):
    urls = []
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(").,;]>")
        if u not in urls:
            urls.append(u)
    return urls


def parse_input(env):
    body = env.get("ISSUE_BODY") or ""
    if body.strip():
        sec = form_sections(body)
        links_text = sec.get("links", body) if sec else body
        category = clean(next((v for k, v in sec.items() if k.startswith("category")), ""))
        want = clean(next((v for k, v in sec.items() if k.startswith("want")), ""))
    else:
        links_text, category, want = env.get("LINKS", ""), clean(env.get("CATEGORY")), clean(env.get("WANT"))
    try:
        want = float(re.search(r"\d+(\.\d+)?", want).group()) if want else None
    except AttributeError:
        want = None
    return find_urls(links_text), (category or None), want


def summarize(results, user_items, site_url):
    by_url = {i.get("url"): i for i in user_items}
    lines = []
    for r in results:
        if r.get("ok"):
            f = (by_url.get(r["url"]) or {}).get("fields", {})
            extra = f" · size **{f['Size']}**" if f.get("Size") else ""
            blocked = " _(store blocked reading — guessed from the link; fix it in the app)_" if r.get("blocked") else ""
            lines.append(f"- ✅ **{r.get('label') or r['url']}** → {r.get('category')}{extra}{blocked}")
        else:
            lines.append(f"- ❌ {r['url']} — {r.get('error')}")
    ok = sum(1 for r in results if r.get("ok"))
    head = f"Added **{ok} of {len(results)}** link{'s' if len(results) != 1 else ''}."
    if ok and site_url:
        head += f" The site updates in a minute or two: {site_url}"
    return head + "\n\n" + "\n".join(lines) + "\n"


def main():
    urls, category, want = parse_input(os.environ)
    summary_file = Path(os.environ.get("SUMMARY_FILE", "summary.md"))
    if not urls:
        summary_file.write_text("I couldn't find any links in this issue. "
                                "Paste them under **Links**, one per line.\n")
        print("no links")
        return 2
    import add
    import build
    print(f"Adding {len(urls)} link(s)" + (f" to {category}" if category else ""))
    results = add.add_links(urls, category, want)
    items = build._load_json(build.USER_ITEMS_FILE, [])
    summary_file.write_text(summarize(results, items, os.environ.get("SITE_URL")))
    ok = sum(1 for r in results if r.get("ok"))
    print(f"added {ok} of {len(results)}")
    Path(os.environ.get("ADDED_FILE", "added.txt")).write_text(str(ok))
    return 0


if __name__ == "__main__":
    sys.exit(main())
