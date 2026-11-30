#!/usr/bin/env python3
"""
Add items to the wishlist from product links — no spreadsheet editing.

    python3 add.py URL [URL ...]                 # category guessed per item
    python3 add.py --category shoes URL ...      # force a category
    python3 add.py --want 5 URL ...              # set "How Badly Do I Want It?"
    python3 add.py < links.txt                   # one link per line

Each link is read with scrape.parse_product (brand, name, color, price, photo),
appended to user_items.json, and data.json is rebuilt. Fix anything in the UI
afterwards with ✎ Edit.
"""

import re
import sys
import json
import datetime

import build
import scrape
import sync
import sizes


def existing_urls():
    data = build._load_json(build.DATA_FILE, {"items": []})
    return {i.get("url") for i in data.get("items", []) if i.get("url")}


def make_entry(parsed, category=None, want=None, categories=(), learned=None):
    fields = {}
    if parsed.get("brand"):
        fields["Brand"] = parsed["brand"]
    if parsed.get("name"):
        fields["Name"] = parsed["name"]
    if parsed.get("color"):
        fields["Color"] = parsed["color"]
    # Sheet "Price" is USD; only store it when the store priced in USD.
    if parsed.get("price") is not None and parsed.get("currency", "USD") == "USD":
        fields["Price"] = parsed["price"]
    if want not in (None, ""):
        fields["How Badly Do I Want It?"] = want
    if not category:
        text = " ".join(str(x) for x in (parsed.get("name"), parsed.get("url")) if x)
        category = scrape.guess_category(text, categories, parsed.get("name")) or "added"
    # Pre-fill your usual size for this kind of item (learned from the list).
    if learned and "Size" not in fields:
        guess = sizes.size_for(learned, category, parsed.get("name") or "")
        if guess:
            fields["Size"] = guess
    return {
        "category": category,
        "fields": fields,
        "url": parsed["url"],
        "image": parsed.get("image"),
        # Bulk add keeps only the color the link points at; pick more in Edit.
        "colors": ([{"name": parsed["color"], "image": parsed.get("image"), "url": parsed["url"]}]
                   if parsed.get("color") else []),
        "added": datetime.datetime.now().isoformat(timespec="seconds"),
    }


def add_links(urls, category=None, want=None, rebuild=True, log=print):
    """Parse + append each link. Returns a list of per-link results."""
    data = build._load_json(build.DATA_FILE, {})
    categories = data.get("categories") or build.sheet_categories()
    have = existing_urls()
    items = build._load_json(build.USER_ITEMS_FILE, [])
    results = []
    for url in urls:
        url = url.strip()
        if not url:
            continue
        if url in have:
            results.append({"url": url, "ok": False, "error": "already on your wishlist"})
            log(f"  skip (already added): {url[:80]}")
            continue
        parsed = scrape.parse_product(url)
        if not parsed.get("ok"):
            results.append({"url": url, "ok": False, "error": parsed.get("error")})
            log(f"  skip ({parsed.get('error')}): {url[:80]}")
            continue
        entry = make_entry(parsed, category, want, categories, data.get("sizes") or {})
        items.append(entry)
        have.add(url)
        label = " ".join(filter(None, [entry["fields"].get("Brand"), entry["fields"].get("Name")]))
        results.append({"url": url, "ok": True, "label": label, "category": entry["category"],
                        "blocked": parsed.get("blocked")})
        log(f"  + [{entry['category']}] {label or url[:60]}"
            + (f"  size {entry['fields']['Size']}" if entry["fields"].get("Size") else "")
            + ("  (store blocked reading — guessed from link)" if parsed.get("blocked") else ""))
        # save as we go so a crash halfway doesn't lose earlier links
        build.USER_ITEMS_FILE.write_text(json.dumps(items, indent=2, ensure_ascii=False))
    if rebuild and any(r["ok"] for r in results):
        build.main(only_urls={r["url"] for r in results if r["ok"]})
    return results


def main(argv):
    category = want = None
    urls = []
    it = iter(argv)
    for a in it:
        if a == "--category":
            category = next(it, None)
        elif a == "--want":
            want = next(it, None)
            want = float(want) if want else None
        else:
            urls.append(a)
    if not urls and not sys.stdin.isatty():
        urls = re.findall(r"https?://\S+", sys.stdin.read())
    if not urls:
        print(__doc__)
        return 1
    sync.pull()  # no-op unless the private data repo is set up
    res = add_links(urls, category, want)
    ok = sum(r["ok"] for r in res)
    print(f"Added {ok} of {len(res)} links.")
    if ok:
        sync.push(f"Add {ok} links")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
