#!/usr/bin/env python3
"""
Wishlist builder.

Reads ../wishlist.xlsx (all tabs), extracts every item plus its real hyperlink
target, then for items that have a URL it best-effort fetches:
  - a product photo (og:image / twitter:image / JSON-LD image)
  - a current price (JSON-LD offers / og:price / common meta tags)

Results are cached in cache.json so re-runs are fast and so we can keep a
per-item price history. Output is written to data.json, which index.html reads.

Everything is best-effort: many sites block simple scrapers or render prices
with JavaScript. When a fetch fails we keep the item and just mark what we
couldn't get, so the page degrades gracefully instead of breaking.

Usage:
    python3 build.py            # incremental: only fetch items not seen recently
    python3 build.py --refresh  # re-fetch every linked item (updates prices)
"""

import json
import re
import ssl
import sys
import time
import html
import gzip
import datetime
import urllib.request
import urllib.error
from pathlib import Path

import openpyxl

from sizes import learn_sizes, apply_my_sizes

try:
    import certifi

    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:  # fall back to unverified if certifi isn't present
    SSL_CTX = ssl.create_default_context()
    SSL_CTX.check_hostname = False
    SSL_CTX.verify_mode = ssl.CERT_NONE

HERE = Path(__file__).resolve().parent
XLSX = HERE / "wishlist.xlsx"
CACHE_FILE = HERE / "cache.json"
DATA_FILE = HERE / "data.json"
USER_ITEMS_FILE = HERE / "user_items.json"  # items added through the web UI
OVERRIDES_FILE = HERE / "overrides.json"    # in-UI edits, keyed by stable row key
MY_SIZES_FILE = HERE / "my_sizes.json"      # your size corrections, win over learned ones
FX_URL = "https://open.er-api.com/v6/latest/USD"  # free, no API key

# Re-fetch a cached URL only if it's older than this many hours (incremental mode).
STALE_HOURS = 20
REQUEST_TIMEOUT = 15
SLEEP_BETWEEN = 1.0  # be polite; avoid hammering sites

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


# --------------------------------------------------------------------------- #
# Spreadsheet reading
# --------------------------------------------------------------------------- #
def _load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            return default
    return default


def _has_name(fields):
    """True if the row has a Name (or Type) — i.e. it's a real item, not a placeholder."""
    for k, v in fields.items():
        if str(k).strip().lower() in ("name", "type") and v is not None and str(v).strip():
            return True
    return False


def is_placeholder(fields, url):
    """Rows with no name and no link are empty placeholders / sheet total rows.

    A row with a link but no name is kept: the link lets us fill in the name.
    """
    return not url and not _has_name(fields)


def read_items():
    """Return a list of item dicts, one per real item across all tabs.

    Skips blank rows, placeholder rows (no name + no link) and items deleted
    in the UI (overrides[key]["deleted"]).
    """
    wb = openpyxl.load_workbook(XLSX, data_only=True)
    overrides = _load_json(OVERRIDES_FILE, {})  # {key: {fields, url, image}}
    items = []
    uid = 0
    for ws in wb.worksheets:
        rows = list(ws.iter_rows())
        if not rows:
            continue
        header = [(c.value if c.value is not None else "") for c in rows[0]]
        link_idx = next(
            (i for i, h in enumerate(header) if h and "link" in str(h).lower()), None
        )
        for rownum, r in enumerate(rows[1:], start=2):
            cells = list(r)
            values = [c.value for c in cells]
            if not any(v is not None for v in values):
                continue  # skip fully blank rows

            # Pull the real URL: prefer the hyperlink target over the cell text.
            url = None
            if link_idx is not None and link_idx < len(cells):
                cell = cells[link_idx]
                if cell.hyperlink and cell.hyperlink.target:
                    url = cell.hyperlink.target
                elif isinstance(cell.value, str) and cell.value.startswith("http"):
                    url = cell.value

            fields = {}
            for i, h in enumerate(header):
                if not h or i >= len(values):
                    continue
                v = values[i]
                if v is None:
                    continue
                fields[str(h)] = v

            # Apply any in-UI edits for this row (stable key = sheet#rownum).
            key = f"{ws.title}#{rownum}"
            ov = overrides.get(key)
            user_image = None
            if ov:
                if ov.get("deleted"):
                    continue
                fields.update(ov.get("fields", {}))
                if ov.get("url"):
                    url = ov["url"]
                user_image = ov.get("image") or None
                colors = ov.get("colors")
            else:
                colors = None
            if is_placeholder(fields, url):
                continue

            uid += 1
            items.append(
                {
                    "id": uid,
                    "key": key,
                    "category": (ov or {}).get("category") or ws.title,
                    "fields": fields,
                    "url": url,
                    "user_image": user_image,
                    "colors": colors or [],
                    "link_manual": (ov or {}).get("link_status"),
                }
            )

    # Merge in items the user added through the web UI.
    extra = _load_json(USER_ITEMS_FILE, [])
    for idx, e in enumerate(extra):
        fields = dict(e.get("fields", {}))
        url = e.get("url") or None
        image = e.get("image") or None
        colors = e.get("colors") or []
        key = f"user#{idx}"
        ov = overrides.get(key)
        if ov:
            if ov.get("deleted"):
                continue
            fields.update(ov.get("fields", {}))
            if ov.get("url"):
                url = ov["url"]
            if ov.get("image"):
                image = ov["image"]
            if "colors" in ov:
                colors = ov["colors"]
        uid += 1
        items.append(
            {
                "id": uid,
                "key": key,
                "category": (ov or {}).get("category") or e.get("category", "added"),
                "fields": fields,
                "url": url,
                "user_added": True,
                "user_image": image,
                "colors": colors,
                "link_manual": (ov or {}).get("link_status"),
            }
        )
    return items


def sheet_categories():
    try:
        return [ws.title for ws in openpyxl.load_workbook(XLSX, read_only=True).worksheets]
    except Exception:
        return []


def fetch_fx():
    """USD-based exchange rates from a free endpoint. Returns {} on failure."""
    try:
        req = urllib.request.Request(FX_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(
            req, timeout=REQUEST_TIMEOUT, context=SSL_CTX
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("result") == "success":
            return {
                "base": "USD",
                "rates": data["rates"],  # 1 USD = rates[CUR] of CUR
                "updated": data.get("time_last_update_utc"),
            }
    except Exception as e:
        print(f"  FX fetch failed ({type(e).__name__}); prices stay in native currency")
    return {}


# --------------------------------------------------------------------------- #
# Page fetching + extraction
# --------------------------------------------------------------------------- #
LAST_FINAL_URL = {}   # url -> where it ended up after redirects (set by fetch_html)


def redirected_away(orig, final):
    """True if the link redirected to a different page (home/category), which
    is how many stores handle discontinued products."""
    from urllib.parse import urlparse
    if not final:
        return False
    po, pf = urlparse(orig).path.rstrip("/").lower(), urlparse(final).path.rstrip("/").lower()
    if po == pf:
        return False
    last = po.split("/")[-1]
    return not (last and last in pf)


def fetch_html(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=SSL_CTX) as resp:
        LAST_FINAL_URL[url] = resp.geturl()
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def _meta(content, *names):
    """Find the content of the first matching <meta property|name=...> tag."""
    for n in names:
        m = re.search(
            r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]+content=["\']([^"\']+)["\']'
            % re.escape(n),
            content,
            re.I,
        )
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']%s["\']'
                % re.escape(n),
                content,
                re.I,
            )
        if m:
            return html.unescape(m.group(1).strip())
    return None


def _jsonld_blocks(content):
    for m in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        content,
        re.I | re.S,
    ):
        block = m.group(1).strip()
        try:
            yield json.loads(block)
        except Exception:
            continue


def _walk_for_offer(obj):
    """Recursively search JSON-LD for a price and image."""
    price = image = None
    if isinstance(obj, dict):
        if "offers" in obj:
            offers = obj["offers"]
            offers = offers if isinstance(offers, list) else [offers]
            for off in offers:
                if isinstance(off, dict):
                    p = off.get("price") or off.get("lowPrice")
                    if p and not price:
                        price = p
        if not image and obj.get("image"):
            img = obj["image"]
            if isinstance(img, list):
                img = img[0]
            if isinstance(img, dict):
                img = img.get("url")
            image = img
        for v in obj.values():
            if price and image:
                break
            sp, si = _walk_for_offer(v)
            price = price or sp
            image = image or si
    elif isinstance(obj, list):
        for v in obj:
            if price and image:
                break
            sp, si = _walk_for_offer(v)
            price = price or sp
            image = image or si
    return price, image


def _currency_from(content):
    cur = _meta(content, "og:price:currency", "product:price:currency")
    if cur:
        return cur.upper()
    m = re.search(r'"priceCurrency"\s*:\s*"([A-Z]{3})"', content)
    if m:
        return m.group(1).upper()
    return None


def extract(content, base_url):
    image = _meta(content, "og:image", "twitter:image", "twitter:image:src")
    price = _meta(
        content,
        "og:price:amount",
        "product:price:amount",
        "twitter:data1",
    )
    if not price or not image:
        for block in _jsonld_blocks(content):
            p, img = _walk_for_offer(block)
            price = price or (str(p) if p is not None else None)
            image = image or img
            if price and image:
                break

    currency = _currency_from(content)
    # Heuristic fallback: Onitsuka's JP store reports yen with no currency meta.
    if not currency and "onitsukatiger.com/jp" in base_url:
        currency = "JPY"

    # Normalize price -> float if possible
    price_val = None
    if price:
        m = re.search(r"[\d,]+\.?\d*", str(price).replace(",", ""))
        if m:
            try:
                price_val = float(m.group(0))
            except ValueError:
                price_val = None

    # Make image absolute
    if image and image.startswith("//"):
        image = "https:" + image
    elif image and image.startswith("/"):
        from urllib.parse import urlparse

        p = urlparse(base_url)
        image = f"{p.scheme}://{p.netloc}{image}"

    return image, price_val, (currency or "USD")


def known_image(url):
    """Photo URL we can build from the link alone, for stores that block page
    reads but serve their product images publicly (loaded by the viewer's
    browser, not fetched here)."""
    if not url:
        return None
    from urllib.parse import urlparse, parse_qs
    p = urlparse(url)
    host = p.netloc.lower()
    q = parse_qs(p.query)
    if "sephora.com" in host and q.get("skuId"):
        return f"https://www.sephora.com/productimages/sku/s{q['skuId'][0]}-main-zoom.jpg"
    return None


def looks_like_product(page):
    """Does this HTML look like a product page (vs. a home/category page we
    were redirected to because the product is gone)?"""
    if re.search(r'"@type"\s*:\s*"(Product|ProductGroup)"', page):
        return True
    og_type = (_meta(page, "og:type") or "").lower()
    if og_type.startswith("product"):
        return True
    if _meta(page, "og:price:amount", "product:price:amount"):
        return True
    return False


def shopify_gone(url):
    """For Shopify /products/<handle> links: True if the product no longer
    exists (its .js endpoint 404s), None if not Shopify / can't tell."""
    from urllib.parse import urlparse
    p = urlparse(url)
    if "/products/" not in p.path:
        return None
    api = f"{p.scheme}://{p.netloc}{p.path.rstrip('/')}.js"
    try:
        req = urllib.request.Request(api, headers={"User-Agent": UA})
        urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=SSL_CTX).close()
        return False
    except urllib.error.HTTPError as e:
        return True if e.code == 404 else None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Cache + orchestration
# --------------------------------------------------------------------------- #
def load_cache():
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text())
    return {}


def save_cache(cache):
    CACHE_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False))


def is_stale(entry):
    if not entry.get("checked"):
        return True
    try:
        last = datetime.datetime.fromisoformat(entry["checked"])
    except Exception:
        return True
    age = datetime.datetime.now() - last
    return age > datetime.timedelta(hours=STALE_HOURS)


def main(fetch=True, only_urls=None):
    """Rebuild data.json.

    fetch=False skips all network calls (used after a delete, where nothing new
    needs scraping) and keeps the previous FX rates.
    only_urls: if given, fetch just these links (used after adding/editing an
    item, so saving doesn't wait on re-checking every other price).
    """
    refresh = "--refresh" in sys.argv
    items = read_items()
    cache = load_cache()
    today = datetime.date.today().isoformat()

    linked = [it for it in items if it["url"]]
    print(f"Read {len(items)} items ({len(linked)} with links) from {XLSX.name}")

    fetched = 0
    for it in (linked if fetch else []):
        url = it["url"]
        if only_urls is not None and url not in only_urls:
            continue
        entry = cache.get(url, {"history": []})
        if not refresh and not is_stale(entry):
            continue  # fresh enough; skip network

        print(f"  fetching: {url[:80]}")
        # link_status: "ok" (opens the product), "gone" (404/410 or redirected
        # away from the product), "blocked" (store refuses automated checks).
        try:
            page = fetch_html(url)
            image, price, currency = extract(page, url)
            # Gone = Shopify says the product doesn't exist, or the store
            # redirected us away from the product. A page that merely looks
            # empty (JavaScript-built, e.g. Stradivarius) is not proof.
            gone = shopify_gone(url)
            if gone is True or (gone is None and redirected_away(url, LAST_FINAL_URL.get(url))):
                entry["link_status"] = "gone"
            elif gone is False or looks_like_product(page) or price is not None:
                entry["link_status"] = "ok"
            else:
                entry["link_status"] = "unverified"
            entry["image"] = image or entry.get("image")
            entry["currency"] = currency
            entry["error"] = None
            if price is not None:
                # Append to history only when price actually changed.
                hist = entry.setdefault("history", [])
                if not hist or hist[-1]["price"] != price:
                    hist.append({"date": today, "price": price})
                entry["price"] = price
        except urllib.error.HTTPError as e:
            entry["error"] = f"HTTP {e.code}"
            entry["link_status"] = "gone" if e.code in (404, 410) else "blocked"
        except Exception as e:
            entry["error"] = type(e).__name__
            entry["link_status"] = "blocked"
        entry["checked"] = datetime.datetime.now().isoformat(timespec="seconds")
        cache[url] = entry
        fetched += 1
        save_cache(cache)  # save as we go so a crash doesn't lose progress
        time.sleep(SLEEP_BETWEEN)

    # Merge cache into items for output
    out = []
    for it in items:
        rec = dict(it)
        c = cache.get(it["url"]) if it["url"] else None
        # A UI-added image takes priority; otherwise use the scraped one.
        rec["image"] = it.get("user_image") or (c.get("image") if c else None) or known_image(it["url"])
        manual = it.get("link_manual")
        rec["link_status"] = manual or ((c.get("link_status") if c else None) if it["url"] else None)
        rec["live_price"] = c.get("price") if c else None
        rec["currency"] = (c.get("currency") if c else None) or "USD"
        rec["history"] = c.get("history", []) if c else []
        rec["fetch_error"] = c.get("error") if c else None
        out.append(rec)

    fx = fetch_fx() if fetch else _load_json(DATA_FILE, {}).get("fx", {})
    payload = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "items": out,
        # Every sheet tab + UI categories, even ones with no items yet, so the
        # add form can still offer them. The page hides empty tabs.
        "categories": sorted({it["category"] for it in items} | set(sheet_categories())),
        "fx": fx,
        # Your usual sizes per category, learned from the items (sizes.py).
        "sizes": apply_my_sizes(learn_sizes(out), _load_json(MY_SIZES_FILE, {})),
    }
    DATA_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"Fetched/updated {fetched} pages. Wrote {DATA_FILE.name} "
          f"({len(out)} items). FX: {'ok' if fx else 'unavailable'}.")


if __name__ == "__main__":
    main()
