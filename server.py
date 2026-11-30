#!/usr/bin/env python3
"""
Local wishlist server (stdlib only).

Serves the static page plus a small JSON API:
  POST /api/add      add an item from the UI (link and/or uploaded image)
  POST /api/edit     edit an existing item (stored as an override)
  POST /api/delete   hide an item (stored as an override; sheet is untouched)
  POST /api/parse    read a product link -> brand/name/color/price/photo
  POST /api/add-links  add many links at once (each parsed + auto-categorized)
  POST /api/publish  push the read-only copy to GitHub Pages
  POST /api/suggest  Claude-powered "you might also like"  (optional)
  POST /api/cheaper  Claude-powered "cheaper elsewhere"    (optional)
  GET  /api/fx       live exchange rates
  POST /api/sync     pull changes from the private data repo (see sync.py)

If sync is set up (`python3 sync.py setup`), the server pulls from the private
data repo on start and when the page loads, and pushes after every change, so
links added from your phone show up here and laptop edits reach the Action.

Run it with ./run.sh, or:  python3 server.py [port]
Nothing is exposed beyond localhost.
"""

import os
import re
import sys
import json
import time
import threading
import base64
import datetime
import urllib.request
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import build
import llm
import scrape
import sizes
import add as adder
import publish as publisher
import sync

HERE = Path(__file__).resolve().parent
IMAGES_DIR = HERE / "images"
IMAGES_DIR.mkdir(exist_ok=True)
USER_ITEMS_FILE = HERE / "user_items.json"
OVERRIDES_FILE = HERE / "overrides.json"
DATA_FILE = HERE / "data.json"

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8777


def load_user_items():
    if USER_ITEMS_FILE.exists():
        try:
            return json.loads(USER_ITEMS_FILE.read_text())
        except Exception:
            return []
    return []


def load_overrides():
    if OVERRIDES_FILE.exists():
        try:
            return json.loads(OVERRIDES_FILE.read_text())
        except Exception:
            return {}
    return {}


def save_image(data_url):
    """Decode a base64 data URL to images/ and return the relative path."""
    m = re.match(r"data:image/(\w+);base64,(.+)$", data_url or "", re.S)
    if not m:
        return None
    ext, b64 = m.group(1), m.group(2)
    fname = f"img_{int(time.time()*1000)}.{ext}"
    (IMAGES_DIR / fname).write_bytes(base64.b64decode(b64))
    return f"images/{fname}"


def clean_colors(colors):
    """Normalize the chosen colors list from the UI; save uploaded screenshots."""
    out = []
    for c in colors or []:
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            continue
        img = save_image(c["image_data"]) if c.get("image_data") else (c.get("image") or None)
        out.append({"name": str(c["name"]).strip(), "image": img, "url": c.get("url") or None})
    return out


def load_data():
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text())
    return {"items": []}


# Auto-publish: every add/edit/delete schedules a push of the shared GitHub Pages
# copy. Changes within the wait are batched into one publish. Turn off with
# WISHLIST_AUTOPUBLISH=0.
AUTOPUBLISH = os.environ.get("WISHLIST_AUTOPUBLISH", "1") != "0"
PUBLISH_DELAY = 20  # seconds
_pub_timer = None
_pub_lock = threading.Lock()
PUB_STATE = {"pending": False, "last": None, "error": None}


def _do_publish():
    try:
        with sync.LOCK:  # don't read data files mid-write
            r = publisher.publish(log=lambda *a: None)
        PUB_STATE.update(last=datetime.datetime.now().isoformat(timespec="seconds"),
                         error=None if (r or {}).get("ok", True) else (r or {}).get("error"))
    except Exception as e:
        PUB_STATE["error"] = str(e)
        print(f"[publish] auto-publish failed: {e}", file=sys.stderr)
    finally:
        PUB_STATE["pending"] = False


def publish_soon():
    global _pub_timer
    if not AUTOPUBLISH:
        return
    with _pub_lock:
        if _pub_timer:
            _pub_timer.cancel()
        PUB_STATE["pending"] = True
        _pub_timer = threading.Timer(PUBLISH_DELAY, _do_publish)
        _pub_timer.daemon = True
        _pub_timer.start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quieter console
        pass

    # ---- helpers ---------------------------------------------------------- #
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0))
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _serve_file(self, path):
        # Confine to the app directory.
        rel = path.lstrip("/") or "index.html"
        target = (HERE / rel).resolve()
        if not str(target).startswith(str(HERE)) or not target.is_file():
            self.send_error(404)
            return
        ctype = {
            ".html": "text/html", ".js": "text/javascript", ".css": "text/css",
            ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
            ".svg": "image/svg+xml",
        }.get(target.suffix.lower(), "application/octet-stream")
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---- routes ----------------------------------------------------------- #
    def do_GET(self):
        if self.path.startswith("/api/fx"):
            self._json(build.fetch_fx() or {"available": False})
            return
        if self.path.startswith("/api/status"):
            self._json({"llm": llm.available(), "autopublish": AUTOPUBLISH, "publish": PUB_STATE})
            return
        self._serve_file(self.path.split("?")[0])

    # Routes that change data files: run one at a time with sync, then push.
    MUTATING = {"/api/add": "Add item", "/api/edit": "Edit item",
                "/api/delete": "Delete item", "/api/add-links": "Add links"}

    def do_POST(self):
        body = self._read_body()
        path = self.path.split("?")[0].rstrip("/")
        if path == "/api/sync":
            try:
                self._json({"ok": True, "enabled": sync.enabled(),
                            "changed": sync.pull(log=lambda *a: None)})
            except Exception as e:
                self._json({"ok": False, "enabled": True, "error": str(e)})
            return
        if path in self.MUTATING:
            with sync.LOCK:
                self._route(path, body)
            sync.push_async(self.MUTATING[path])
            publish_soon()
            return
        self._route(path, body)

    def _route(self, path, body):
        if path == "/api/add":
            self._add_item(body)
        elif path == "/api/edit":
            self._edit_item(body)
        elif path == "/api/delete":
            self._delete_item(body)
        elif path == "/api/parse":
            r = scrape.parse_product(body.get("url"))
            if r.get("ok"):
                data = load_data()
                text = " ".join(str(x) for x in (r.get("name"), r.get("url")) if x)
                r["category_guess"] = scrape.guess_category(text, data.get("categories", []), r.get("name"))
                r["size_guess"] = sizes.size_for(data.get("sizes") or {}, r["category_guess"] or "", r.get("name") or "")
            self._json(r)
        elif path == "/api/add-links":
            urls = body.get("urls") or []
            if isinstance(urls, str):
                urls = re.findall(r"https?://\S+", urls)
            try:
                res = adder.add_links(urls, body.get("category") or None,
                                      body.get("want") or None, log=lambda *a: None)
                self._json({"ok": True, "results": res})
            except Exception as e:
                self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        elif path == "/api/publish":
            try:
                self._json(publisher.publish(log=lambda *a: None))
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
        elif path == "/api/suggest":
            data = load_data()
            self._json(llm.suggest(data.get("items", []), body.get("category")))
        elif path == "/api/cheaper":
            data = load_data()
            item = next(
                (i for i in data.get("items", []) if str(i.get("id")) == str(body.get("id"))),
                None,
            )
            self._json(llm.cheaper(item) if item else {"available": False, "error": "not found"})
        else:
            self.send_error(404)

    def _add_item(self, body):
        fields = {}
        for k in ("Brand", "Name", "Type", "Color", "Size", "Price",
                  "How Badly Do I Want It?"):
            v = body.get(k)
            if v not in (None, ""):
                fields[k] = v
        image_path = None
        if body.get("image_data"):          # uploaded file (base64 data URL)
            image_path = save_image(body["image_data"])
        elif body.get("image_url"):          # pasted image URL
            image_path = body["image_url"]

        # Added with just Brand + Name (e.g. from a suggestion)? Look it up so it
        # arrives with a real link, photo, price and color options.
        if not body.get("url") and not image_path and fields.get("Brand") and fields.get("Name"):
            try:
                found = scrape.find_product(fields["Brand"], fields["Name"], body.get("category"))
            except Exception:
                found = None
            if found:
                if "wikipedia.org" not in (found.get("url") or ""):
                    body["url"] = found.get("url")
                image_path = found.get("image") or image_path
                # (Price + currency come from the normal fetch of the new link below.)

        entry = {
            "category": (body.get("category") or "added").strip(),
            "fields": fields,
            "url": body.get("url") or None,
            "image": image_path,
            "colors": clean_colors(body.get("colors")),
            "added": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        items = load_user_items()
        items.append(entry)
        USER_ITEMS_FILE.write_text(json.dumps(items, indent=2, ensure_ascii=False))

        # Rebuild data.json so the new item appears (also fetches its photo/price
        # if it has a link, and refreshes FX). Only the new link is fetched.
        try:
            build.main(only_urls={entry["url"]} if entry["url"] else set())
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def _edit_item(self, body):
        """Store an edit for an existing item, keyed by its stable row key."""
        key = body.get("key")
        if not key:
            self._json({"ok": False, "error": "missing key"}, 400)
            return
        overrides = load_overrides()
        ov = overrides.get(key, {"fields": {}})
        ov.setdefault("fields", {})
        for k in ("Brand", "Name", "Type", "Color", "Size", "Price",
                  "How Badly Do I Want It?", "Got it?"):
            if k in body:                      # present (even if cleared) -> apply
                v = body.get(k)
                if v in (None, ""):
                    ov["fields"].pop(k, None)  # clearing a field removes the override
                else:
                    ov["fields"][k] = v
        if "url" in body:
            ov["url"] = body.get("url") or None
        if body.get("category"):
            ov["category"] = body["category"].strip()
        if "colors" in body:
            ov["colors"] = clean_colors(body.get("colors"))
        if "link_status" in body:          # "gone" / "ok" / null (= auto-detect)
            if body["link_status"] in ("gone", "ok"):
                ov["link_status"] = body["link_status"]
            else:
                ov.pop("link_status", None)
        if body.get("image_data"):
            ov["image"] = save_image(body["image_data"])
        elif body.get("image_url"):
            ov["image"] = body["image_url"]

        overrides[key] = ov
        OVERRIDES_FILE.write_text(json.dumps(overrides, indent=2, ensure_ascii=False))
        try:
            build.main(only_urls={ov["url"]} if ov.get("url") else set())
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)


    def _delete_item(self, body):
        """Mark an item deleted. Works for sheet rows and UI-added items alike;
        the original spreadsheet is never modified."""
        key = body.get("key")
        if not key:
            self._json({"ok": False, "error": "missing key"}, 400)
            return
        overrides = load_overrides()
        overrides.setdefault(key, {"fields": {}})["deleted"] = True
        OVERRIDES_FILE.write_text(json.dumps(overrides, indent=2, ensure_ascii=False))
        try:
            build.main(fetch=False)
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)


def main():
    if sync.enabled():
        try:
            sync.pull()
        except Exception as e:
            print(f"Sync: couldn't pull ({e}); working offline.")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Wishlist running at http://localhost:{PORT}  (Ctrl+C to stop)")
    print(f"Claude features: {'ON' if llm.available() else 'off (set ANTHROPIC_API_KEY to enable)'}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
