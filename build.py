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

The wishlist source can be any .xlsx/.xlsm/.csv file with any filename: pass a
path explicitly, set WISHLIST_FILE, or drop a single such file in this folder and
it's auto-discovered (the committed wishlist.sample.* files are ignored).

Usage:
    python3 build.py                 # incremental: only fetch items not seen recently
    python3 build.py --refresh       # re-fetch every linked item (updates prices)
    python3 build.py path/to/file.csv   # use an explicit source file
"""

import csv
import json
import os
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

try:
    import certifi

    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:  # fall back to unverified if certifi isn't present
    SSL_CTX = ssl.create_default_context()
    SSL_CTX.check_hostname = False
    SSL_CTX.verify_mode = ssl.CERT_NONE

HERE = Path(__file__).resolve().parent
SAMPLE_XLSX = HERE / "wishlist.sample.xlsx"
SUPPORTED_EXTS = (".xlsx", ".xlsm", ".csv")
CACHE_FILE = HERE / "cache.json"
DATA_FILE = HERE / "data.json"
USER_ITEMS_FILE = HERE / "user_items.json"  # items added through the web UI
OVERRIDES_FILE = HERE / "overrides.json"    # in-UI edits, keyed by stable row key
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


def find_wishlist_file(path=None):
    """Resolve which wishlist file to read, in priority order.

    1. An explicit `path` (or the WISHLIST_FILE env var) pointing to a real file.
    2. Auto-discovery: a single .xlsx/.xlsm/.csv in HERE (samples excluded). If
       several match, prefer one whose stem is exactly "wishlist", else error.
    3. Fall back to the committed wishlist.sample.xlsx so a fresh clone still runs.
    """
    explicit = path or os.environ.get("WISHLIST_FILE")
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = (HERE / p) if not p.exists() else p
        if p.exists():
            return p.resolve()
        raise FileNotFoundError(f"Wishlist file not found: {explicit}")

    def _is_sample(p):
        name = p.name.lower()
        return (
            name in ("wishlist.sample.xlsx", "wishlist.sample.csv")
            or name.startswith("sample")
            or ".sample." in name
        )

    candidates = sorted(
        p
        for ext in SUPPORTED_EXTS
        for p in HERE.glob(f"*{ext}")
        if p.is_file() and not _is_sample(p)
    )
    if len(candidates) == 1:
        return candidates[0].resolve()
    if len(candidates) > 1:
        preferred = [p for p in candidates if p.stem == "wishlist"]
        if len(preferred) == 1:
            return preferred[0].resolve()
        names = ", ".join(p.name for p in candidates)
        raise RuntimeError(
            f"Multiple wishlist files found ({names}). Pass the path explicitly, "
            f"e.g. `python3 build.py {candidates[0].name}` or set WISHLIST_FILE."
        )
    if SAMPLE_XLSX.exists():
        print("No wishlist file found; using wishlist.sample.xlsx (sample data).")
        return SAMPLE_XLSX.resolve()
    raise FileNotFoundError(
        "No wishlist file found. Add a .xlsx/.xlsm/.csv file here, pass a path, "
        "or set WISHLIST_FILE."
    )


def _read_rows_xlsx(source):
    """Yield (category, rownum, header, get_url, values) tuples from an xlsx/xlsm.

    Mirrors the original openpyxl behaviour: one category per worksheet, real
    URLs pulled from Excel hyperlink targets (falling back to http cell text).
    """
    wb = openpyxl.load_workbook(source, data_only=True)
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

            url = None
            if link_idx is not None and link_idx < len(cells):
                cell = cells[link_idx]
                if cell.hyperlink and cell.hyperlink.target:
                    url = cell.hyperlink.target
                elif isinstance(cell.value, str) and cell.value.startswith("http"):
                    url = cell.value
            yield ws.title, rownum, header, url, values


def _read_rows_csv(source):
    """Yield (category, rownum, header, url, values) tuples from a CSV file.

    No tabs: the category is the value of a `Category` column (case-insensitive)
    when present, else the file's stem. Links are read as plain strings from a
    header containing "link". rownum is the 1-based data-row index in the file.
    """
    with open(source, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            return
        cat_idx = next(
            (i for i, h in enumerate(header) if h and str(h).strip().lower() == "category"),
            None,
        )
        link_idx = next(
            (i for i, h in enumerate(header) if h and "link" in str(h).lower()), None
        )
        default_cat = Path(source).stem
        for rownum, values in enumerate(reader, start=1):
            cells = [(v if v != "" else None) for v in values]
            if not any(v is not None for v in cells):
                continue  # skip fully blank rows
            category = default_cat
            if cat_idx is not None and cat_idx < len(cells) and cells[cat_idx]:
                category = str(cells[cat_idx])
            url = None
            if link_idx is not None and link_idx < len(cells):
                v = cells[link_idx]
                if isinstance(v, str) and v.startswith("http"):
                    url = v
            yield category, rownum, header, url, cells


def read_items(source):
    """Return a list of item dicts, one per non-empty data row in `source`."""
    ext = Path(source).suffix.lower()
    if ext == ".csv":
        rows = _read_rows_csv(source)
    else:
        rows = _read_rows_xlsx(source)

    overrides = _load_json(OVERRIDES_FILE, {})  # {key: {fields, url, image}}
    items = []
    uid = 0
    for category, rownum, header, url, values in rows:
        fields = {}
        for i, h in enumerate(header):
            if not h or i >= len(values):
                continue
            v = values[i]
            if v is None:
                continue
            fields[str(h)] = v

        # Apply any in-UI edits for this row (stable key = category#rownum).
        key = f"{category}#{rownum}"
        ov = overrides.get(key)
        user_image = None
        if ov:
            fields.update(ov.get("fields", {}))
            if ov.get("url"):
                url = ov["url"]
            user_image = ov.get("image") or None

        uid += 1
        items.append(
            {
                "id": uid,
                "key": key,
                "category": category,
                "fields": fields,
                "url": url,
                "user_image": user_image,
            }
        )

    # Merge in items the user added through the web UI.
    extra = _load_json(USER_ITEMS_FILE, [])
    for idx, e in enumerate(extra):
        fields = dict(e.get("fields", {}))
        url = e.get("url") or None
        image = e.get("image") or None
        key = f"user#{idx}"
        ov = overrides.get(key)
        if ov:
            fields.update(ov.get("fields", {}))
            if ov.get("url"):
                url = ov["url"]
            if ov.get("image"):
                image = ov["image"]
        uid += 1
        items.append(
            {
                "id": uid,
                "key": key,
                "category": e.get("category", "added"),
                "fields": fields,
                "url": url,
                "user_added": True,
                "user_image": image,
            }
        )
    return items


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


def main(path=None, refresh=False):
    source = find_wishlist_file(path)
    print(f"Using wishlist file: {source}")
    items = read_items(source)
    cache = load_cache()
    today = datetime.date.today().isoformat()

    linked = [it for it in items if it["url"]]
    print(f"Read {len(items)} items ({len(linked)} with links) from {source.name}")

    fetched = 0
    for it in linked:
        url = it["url"]
        entry = cache.get(url, {"history": []})
        if not refresh and not is_stale(entry):
            continue  # fresh enough; skip network

        print(f"  fetching: {url[:80]}")
        try:
            page = fetch_html(url)
            image, price, currency = extract(page, url)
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
        except Exception as e:
            entry["error"] = type(e).__name__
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
        rec["image"] = it.get("user_image") or (c.get("image") if c else None)
        rec["live_price"] = c.get("price") if c else None
        rec["currency"] = (c.get("currency") if c else None) or "USD"
        rec["history"] = c.get("history", []) if c else []
        rec["fetch_error"] = c.get("error") if c else None
        out.append(rec)

    fx = fetch_fx()
    payload = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "items": out,
        "categories": sorted({it["category"] for it in items}),
        "fx": fx,
    }
    DATA_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"Fetched/updated {fetched} pages. Wrote {DATA_FILE.name} "
          f"({len(out)} items). FX: {'ok' if fx else 'unavailable'}.")


if __name__ == "__main__":
    # Parse argv here (NOT inside main) so server.py can call main() cleanly.
    cli_refresh = "--refresh" in sys.argv
    cli_path = next(
        (a for a in sys.argv[1:] if not a.startswith("-")), None
    )
    main(cli_path, cli_refresh)
