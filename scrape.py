#!/usr/bin/env python3
"""
Turn a product link into wishlist fields.

    parse_product(url) -> {
        "url", "brand", "name", "color", "price", "currency", "image",
        "images": [...], "source": "shopify" | "page" | "link", "blocked": bool,
        "note": "human-readable status",
    }

Strategy, best first:
  1. Shopify stores expose /products/<handle>.js — clean JSON with title,
     vendor, price and images. Many fashion brands run on Shopify.
  2. The product page's JSON-LD / OpenGraph tags (name, brand, price, image).
  3. If the store blocks us (403/429 etc.), guess brand / name / color from the
     link itself so the form is still mostly filled in.

Everything is best-effort; the UI lets you correct whatever comes back.
"""

import re
import json
import html
import urllib.request
import urllib.error
import urllib.parse
from urllib.parse import urlparse, parse_qs, unquote

import build
from build import fetch_html, _meta, _jsonld_blocks, _currency_from, SSL_CTX, UA, REQUEST_TIMEOUT

# Retailers that sell many brands: their domain is NOT the item's brand.
MULTI_BRAND = {
    "neimanmarcus", "revolve", "goat", "nordstrom", "ssense", "farfetch",
    "mytheresa", "net-a-porter", "saksfifthavenue", "saks", "bergdorfgoodman",
    "shopbop", "fwrd", "amazon", "sephora", "ulta", "yesstyle", "stockx",
    "zappos", "bloomingdales", "macys", "asos", "urbanoutfitters", "lyst",
    "therealreal", "vestiairecollective", "grailed", "depop", "poshmark",
    "ebay", "etsy", "target", "walmart", "dsw", "freepeople", "anthropologie",
    "matchesfashion", "24s", "luisaviaroma", "cettire", "italist", "modaoperandi",
}

COLORS = {
    "black", "white", "cream", "ivory", "beige", "tan", "camel", "brown",
    "chocolate", "espresso", "mocha", "taupe", "grey", "gray", "charcoal",
    "silver", "gold", "red", "burgundy", "wine", "maroon", "pink", "blush",
    "rose", "fuchsia", "purple", "lilac", "lavender", "blue", "navy", "denim",
    "teal", "green", "olive", "sage", "khaki", "yellow", "orange", "coral",
    "nude", "clear", "multi", "leopard", "chalk", "noir", "onyx", "bone",
    "oatmeal", "natural", "stone", "sand", "mint", "cherry", "ecru", "pewter",
}

# Category guesses, matched against the item name + link. The first category
# whose keywords match wins; categories are matched case-insensitively against
# the user's own tab names, so this only picks tabs that exist.
CATEGORY_HINTS = [
    ("shoes", ["shoe", "sneaker", "heel", "pump", "boot", "sandal", "loafer",
               "mule", "slingback", "flat", "trainer", "slipper", "clog", "/sneakers/"]),
    ("perfumes", ["parfum", "eau de", "eau tendre", "toilette", "perfume", "fragrance", "cologne",
                  "edp", "edt", "replica"]),
    ("jewelry", ["ring", "necklace", "earring", "bracelet", "pendant", "anklet",
                 "jewelry", "jewellery", "chain", "hoop", "stud"]),
    ("makeup + skincare", ["lip", "blush", "mascara", "foundation", "concealer",
                           "serum", "face cream", "eye cream", "cleanser", "toner", "sunscreen",
                           "palette", "gloss", "tint", "eyeliner", "moisturizer",
                           "mask", "skincare", "makeup", "pencil", "liner", "brow"]),
    ("miscaccessories", ["sunglass", "bag", "beanie", "hat", "scarf", "belt",
                         "wallet", "glove", "purse", "tote", "clutch", "cap",
                         "hair clip", "keychain"]),
    ("cars", ["car", "porsche", "mercedes", "bmw", "tesla", "audi"]),
    ("Clothing", ["dress", "top", "skirt", "jacket", "coat", "parka", "blazer",
                  "pant", "jean", "short", "shirt", "sweater", "hoodie", "tee",
                  "playsuit", "romper", "cardigan", "vest", "legging", "bodysuit",
                  "crewneck", "henley", "long sleeve", "bustier", "corset", "sweatpant",
                  "jogger", "knit", "cashmere", "turtleneck", "tank", "camisole", "trench",
                  "blouse", "skort", "sweatshirt", "pullover", "jumpsuit", "coat"]),
]


def guess_category(text, categories, name=None):
    """Pick one of the user's categories from keywords; None if nothing fits.

    The item name is checked first (most reliable), then the full text/link.
    Keywords match whole words, allowing a plural (heel/heels, jean/jeans).
    """
    lower = {c.lower(): c for c in categories}

    def match(t):
        t = f" {t.lower()} "
        for cat, words in CATEGORY_HINTS:
            if cat.lower() not in lower:
                continue
            for w in words:
                if re.search(r"(?<![a-z])" + re.escape(w) + r"(s|es)?(?![a-z])", t):
                    return lower[cat.lower()]
        return None

    return (match(name) if name else None) or match(text)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _host_label(url):
    host = urlparse(url).netloc.lower().split(":")[0]
    parts = [p for p in host.split(".") if p not in ("www", "shop", "us", "en", "store", "m")]
    # drop the TLD(s)
    while len(parts) > 1 and parts[-1] in ("com", "co", "uk", "us", "net", "org", "jp", "ca", "au", "eu", "fr", "it", "de", "io", "shop", "store"):
        parts.pop()
    return parts[-1] if parts else host


def _titleize(s):
    small = {"and", "of", "the", "in", "a", "with", "for", "on", "to", "by"}
    words = s.split()
    out = []
    for i, w in enumerate(words):
        if i and w.lower() in small:
            out.append(w.lower())
        elif re.fullmatch(r"\d+(mm|ml|cm)?", w.lower()):
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def _looks_like_id(seg):
    s = seg.lower()
    if re.fullmatch(r"[\d_\-]+", s):
        return True
    if re.fullmatch(r"(prod|sku|item|p|dp)\d+", s):
        return True
    # product codes like 1183c015_101, K10931A00042595ZJ999, LIOR-WD47
    if re.fullmatch(r"[a-z0-9]{1,6}[-_]?[a-z0-9]*\d[a-z0-9_\-]*", s) and not re.search(r"[a-z]{4,}", s):
        return True
    return False


KNOWN_BRANDS = {"rag-bone": "Rag & Bone", "thenorthface": "The North Face", "charleskeith": "Charles & Keith",
                "samedelman": "Sam Edelman", "onitsukatiger": "Onitsuka Tiger", "palaceskateboards": "Palace",
                "oakandfort": "Oak + Fort", "outcast-clothing": "Outcast", "danielleguiziony": "Danielle Guizio"}


def brand_from_url(url):
    label = _host_label(url)
    if label in MULTI_BRAND:
        return None
    if label in KNOWN_BRANDS:
        return KNOWN_BRANDS[label]
    return _titleize(label.replace("-", " "))


def guess_from_url(url):
    """Best-effort brand / name / color from a product URL alone."""
    p = urlparse(url)
    segs = [unquote(s) for s in p.path.split("/") if s]
    best = ""
    for seg in segs:
        seg = re.sub(r"\.(html?|php|aspx?)$", "", seg, flags=re.I)
        if _looks_like_id(seg) or seg.lower() in ("products", "product", "p", "dp", "en", "us", "en-us", "en-gl", "jp", "collections", "sale", "women", "womens", "men", "mens"):
            continue
        words = re.split(r"[-_+]+", seg)
        letters = [w for w in words if re.search(r"[a-zA-Z]", w)]
        if len(letters) >= 2 and len(seg) > len(best):
            best = seg
    words = [w for w in re.split(r"[-_+]+", best) if w and not _looks_like_id(w)]
    # Trailing product code chunks (e.g. "...-black-K109") dropped above.
    color = None
    if words and words[-1].lower() in COLORS:
        color = words[-1].lower()
        # "chocolate patent leather" — keep multi-word colors simple: last word only
        words = words[:-1]
    if len(words) > 2 and words[-1].lower() == "in" :
        words = words[:-1]
    # strip "in" before a trailing color: "original-sin-dress-in-onyx"
    if words and words[-1].lower() == "in":
        words = words[:-1]
    brand = brand_from_url(url)
    name_words = words
    # Multi-brand retailers often lead the slug with the brand ("miu-miu-metal-...")
    # — we can't reliably split that, so leave it in the name.
    if brand:
        bw = brand.lower().split()
        if [w.lower() for w in name_words[: len(bw)]] == bw:
            name_words = name_words[len(bw):]
    name = _titleize(" ".join(name_words)) if name_words else None
    # Color sometimes lives in the query string (?color=..)
    q = parse_qs(p.query)
    if not color and q.get("color") and re.search(r"[a-z]", q["color"][0], re.I):
        color = q["color"][0]
    return {
        "brand": brand,
        "name": name,
        "color": _titleize(color) if color else None,
    }


def _fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=SSL_CTX) as r:
        return json.loads(r.read().decode("utf-8"))


def _abs(img, base):
    if not img:
        return None
    if isinstance(img, dict):
        img = img.get("url") or img.get("src")
    if not isinstance(img, str):
        return None
    if img.startswith("//"):
        return "https:" + img
    if img.startswith("/"):
        p = urlparse(base)
        return f"{p.scheme}://{p.netloc}{img}"
    return img


def _price_num(v):
    if v is None:
        return None
    m = re.search(r"\d+(?:\.\d+)?", str(v).replace(",", ""))
    return float(m.group(0)) if m else None


# --------------------------------------------------------------------------- #
# 1. Shopify
# --------------------------------------------------------------------------- #
def shopify_product(url):
    """Return the raw Shopify product JSON for a /products/<handle> URL, or None."""
    p = urlparse(url)
    m = re.search(r"/products/([^/?#]+)", p.path)
    if not m:
        return None
    handle = m.group(1)
    prefix = p.path[: m.start()]
    # Keep locale prefixes like /en-us; drop /collections/<x>
    prefix = re.sub(r"/collections/[^/]+", "", prefix)
    api = f"{p.scheme}://{p.netloc}{prefix}/products/{handle}.js"
    try:
        data = _fetch_json(api)
    except Exception:
        return None
    if not isinstance(data, dict) or "variants" not in data:
        return None
    return data


def _color_option_index(prod):
    opts = prod.get("options") or []
    for i, o in enumerate(opts):
        name = (o.get("name") if isinstance(o, dict) else str(o)).lower()
        if any(k in name for k in ("color", "colour", "shade", "finish")):
            return i
    return None


def from_shopify(url, prod):
    p = urlparse(url)
    q = parse_qs(p.query)
    variants = prod.get("variants") or []
    selected = None
    if q.get("variant"):
        selected = next((v for v in variants if str(v.get("id")) == q["variant"][0]), None)
    selected = selected or (variants[0] if variants else {})
    ci = _color_option_index(prod)
    color = None
    if ci is not None and selected:
        color = selected.get(f"option{ci + 1}")
    price = selected.get("price", prod.get("price"))
    price = price / 100.0 if isinstance(price, (int, float)) else _price_num(price)
    img = None
    if selected and selected.get("featured_image"):
        img = selected["featured_image"].get("src")
    img = _abs(img or prod.get("featured_image") or (prod.get("images") or [None])[0], url)
    vendor = prod.get("vendor") or ""
    if not vendor or re.search(r"\d", vendor) and ("_" in vendor or vendor.lower() == (prod.get("handle") or "").lower()):
        vendor = brand_from_url(url)   # some stores put the SKU in "vendor"
    return {
        "brand": vendor,
        "name": html.unescape(prod.get("title") or "") or None,
        "color": color,
        "price": price,
        "currency": None,  # filled from the page if available; Shopify .js prices are in store currency
        "image": img,
        "images": [_abs(i, url) for i in (prod.get("images") or [])][:12],
        "source": "shopify",
    }


def _variant_image(prod, variant, color):
    fi = variant.get("featured_image")
    if fi and fi.get("src"):
        return _abs(fi["src"], "https://x")
    # Fall back to an image whose alt text or filename mentions the color.
    c = (color or "").lower().replace(" ", "")
    for m in prod.get("media") or []:
        alt = (m.get("alt") or "").lower().replace(" ", "")
        src = (m.get("src") or (m.get("preview_image") or {}).get("src") or "")
        if c and (c in alt or c in src.lower().replace("-", "").replace("_", "")):
            return _abs(src, "https://x")
    return None


def shopify_color_variants(prod, url):
    """Colors offered inside one Shopify product (e.g. a coat in 7 colors)."""
    ci = _color_option_index(prod)
    if ci is None:
        return []
    out, seen = [], set()
    for v in prod.get("variants") or []:
        color = v.get(f"option{ci + 1}")
        if not color or color.lower() in seen:
            continue
        seen.add(color.lower())
        base = url.split("?")[0]
        price = v.get("price")
        out.append({
            "color": _tidy(color),
            "image": _variant_image(prod, v, color),
            "url": f"{base}?variant={v.get('id')}",
            "price": price / 100.0 if isinstance(price, (int, float)) else _price_num(price),
            "available": bool(v.get("available")),
        })
    # If any color has no photo of its own, give it the product photo so the
    # swatch isn't blank (the user can replace it with a screenshot).
    return out


_GENDER = re.compile(r"^(women'?s|womens|men'?s|mens|unisex|kids'?)\s+", re.I)


def _base_title(title):
    t = html.unescape(title or "").strip()
    t = re.split(r"\s+[-–|]\s+", t)[0]          # "TOVE MINI DRESS - WHITE POLKA DOT"
    t = _GENDER.sub("", t)
    words = t.split()
    while len(words) > 1 and words[-1].lower() in COLORS:   # "PIP BLAZER BROWN"
        words.pop()
    return " ".join(words).lower()


def shopify_sibling_colors(url, prod, limit=12):
    """Colors sold as separate products under the same name.

    Many stores give every color its own page (tove-mini-dress-black-polka-dot,
    tove-mini-dress-white-polka-dot, ...). Shopify's storefront search finds
    them; we keep results whose base name matches and read each one's color.
    """
    p = urlparse(url)
    base = _base_title(prod.get("title"))
    if not base:
        return []
    q = urllib.parse.quote(base)
    api = (f"{p.scheme}://{p.netloc}/search/suggest.json?q={q}"
           f"&resources[type]=product&resources[limit]=10")
    try:
        res = _fetch_json(api)["resources"]["results"]["products"]
    except Exception:
        return []
    out = []
    for r in res[:limit]:
        if _base_title(r.get("title")) != base or r.get("handle") == prod.get("handle"):
            continue
        sib_url = f"{p.scheme}://{p.netloc}/products/{r['handle']}"
        color = None
        sib = None
        try:
            sib = _fetch_json(sib_url + ".js")
            ci = _color_option_index(sib)
            if ci is not None and sib.get("variants"):
                color = sib["variants"][0].get(f"option{ci + 1}")
        except Exception:
            pass
        if not color:
            # Title suffix ("- BLACK POLKA DOT") or handle tail beyond the base name.
            parts = re.split(r"\s+[-–|]\s+", html.unescape(r.get("title") or ""), maxsplit=1)
            if len(parts) > 1:
                color = parts[1]
            else:
                base_slug = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
                tail = r["handle"].split(base_slug, 1)[-1].strip("-")
                tail = re.sub(r"-?\d+$", "", tail)
                color = tail.replace("-", " ") if tail and tail != r["handle"] else None
        price = (sib or {}).get("price") if sib else r.get("price")
        out.append({
            "color": (_tidy(color) if color.isupper() else _titleize(color)) if color else "Other version",
            "image": _abs((sib or {}).get("featured_image") or r.get("image"), url),
            "url": sib_url,
            "price": price / 100.0 if isinstance(price, (int, float)) else _price_num(price),
            "available": bool((sib or r).get("available", True)),
        })
    return out


def ld_color_variants(page, url):
    """Colors from a JSON-LD ProductGroup (hasVariant) on non-Shopify sites."""
    for block in _jsonld_blocks(page):
        ld = _find_product_ld(block)
        if not ld or not ld.get("hasVariant"):
            continue
        out, seen = [], set()
        for v in ld["hasVariant"]:
            if not isinstance(v, dict):
                continue
            color = v.get("color")
            if not isinstance(color, str) or color.lower() in seen:
                continue
            seen.add(color.lower())
            img = v.get("image")
            img = img[0] if isinstance(img, list) and img else img
            off = v.get("offers") or {}
            off = off[0] if isinstance(off, list) and off else off
            out.append({
                "color": _tidy(color),
                "image": _abs(img, url),
                "url": (off.get("url") if isinstance(off, dict) else None) or v.get("url") or url,
                "price": _price_num(off.get("price")) if isinstance(off, dict) else None,
                "available": "InStock" in str(off.get("availability", "InStock")) if isinstance(off, dict) else True,
            })
        if out:
            return out
    return []


def merge_variants(*lists, current=None):
    out, seen = [], set()
    for lst in lists:
        for v in lst:
            key = (v.get("color") or "").lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(v)
    # Put the color the link points at first.
    if current:
        out.sort(key=lambda v: (v["color"] or "").lower() != current.lower())
    return out


# --------------------------------------------------------------------------- #
# 2. Product page (JSON-LD / OpenGraph)
# --------------------------------------------------------------------------- #
def _find_product_ld(obj):
    if isinstance(obj, list):
        for o in obj:
            r = _find_product_ld(o)
            if r:
                return r
    elif isinstance(obj, dict):
        t = obj.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(x in ("Product", "ProductGroup") for x in types if isinstance(x, str)):
            return obj
        if "@graph" in obj:
            return _find_product_ld(obj["@graph"])
    return None


def _clean_title(t, brand=None):
    if not t:
        return None
    t = html.unescape(t).strip()
    # "Name | Store" / "Name - Store" / "Name – Brand"
    t = re.split(r"\s+[|–—]\s+|\s+-\s+(?=[A-Z][\w&' ]{1,30}$)", t)[0].strip()
    if brand and t.lower().startswith(brand.lower() + " "):
        t = t[len(brand) + 1:].strip()
    return t or None


_GENERIC = re.compile(r"official (online )?(site|store)|online store|^shop |^home$|® official", re.I)


def _tidy(s):
    """De-shout ALL-CAPS names/brands from stores that use them."""
    if isinstance(s, str) and s.isupper() and len(s) > 3:
        return _titleize(s.lower())
    return s


def from_page(url, page):
    ld = None
    for block in _jsonld_blocks(page):
        ld = _find_product_ld(block)
        if ld:
            break
    brand = name = color = price = img = None
    images = []
    if ld:
        b = ld.get("brand")
        if isinstance(b, list):
            b = b[0] if b else None
        brand = (b.get("name") if isinstance(b, dict) else b) or None
        name = ld.get("name")
        color = ld.get("color")
        offers = ld.get("offers")
        if isinstance(offers, dict) and "offers" in offers:  # AggregateOffer
            offers = offers.get("offers") or offers
        offers = offers if isinstance(offers, list) else [offers]
        for o in offers:
            if isinstance(o, dict):
                price = _price_num(o.get("price") or o.get("lowPrice"))
                if price is not None:
                    break
        ims = ld.get("image")
        ims = ims if isinstance(ims, list) else [ims]
        images = [x for x in (_abs(i, url) for i in ims) if x]
        img = images[0] if images else None
    brand = brand or _meta(page, "product:brand", "og:brand") or None
    name = name or _meta(page, "og:title", "twitter:title")
    if not name:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        name = m.group(1) if m else None
    if price is None:
        price = _price_num(_meta(page, "og:price:amount", "product:price:amount"))
    img = img or _abs(_meta(page, "og:image", "twitter:image", "twitter:image:src"), url)
    if not brand:
        brand = brand_from_url(url)
        site = _meta(page, "og:site_name")
        if site and brand_from_url(url):
            brand = html.unescape(site)
    name = _clean_title(name, brand if isinstance(brand, str) else None)
    # Not a product page (we got redirected to a home/category page, or the
    # title is the store's own name) -> the name is junk; let the URL guess win.
    is_product = bool(ld) or (_meta(page, "og:type") or "").lower().startswith("product")
    if name and (not is_product or _GENERIC.search(name)):
        name = None
    return {
        "brand": html.unescape(brand) if isinstance(brand, str) else brand,
        "name": name,
        "color": color if isinstance(color, str) else None,
        "price": price,
        "currency": _currency_from(page),
        "image": img,
        "images": images[:12],
        "source": "page",
    }


# --------------------------------------------------------------------------- #
# Photo from another store selling the same item
# --------------------------------------------------------------------------- #
# Stores with a public product search (Shopify storefront search). Searched
# when an item's own link gives no photo (blocked, gone, or no link at all).
PHOTO_SOURCES = ["www.italist.com"]

GENERIC_WORDS = {
    "the", "a", "and", "with", "in", "of", "for", "womens", "women", "mens", "men", "new",
    "jacket", "coat", "down", "short", "long", "hooded", "hood", "parka", "dress", "mini", "top",
    "skirt", "pants", "pant", "shorts", "jeans", "jean", "shoes", "shoe", "sneakers", "pumps", "pump",
    "heels", "heel", "slingback", "sandals", "boots", "sunglasses", "glasses", "beanie", "hat", "bag",
    "leather", "patent", "suede", "cotton", "wool", "knit", "oval", "rectangular", "square", "round",
    "logo", "print", "metal", "acetate", "quilted", "relaxed", "fit", "high", "low", "rise", "mm",
    "eau", "de", "parfum", "toilette", "perfume", "fragrance", "black", "white", "brown", "red",
}


def _tokens(s):
    return [t for t in re.findall(r"[a-z0-9]+", (s or "").lower().replace("&", " "))]


def title_matches(brand, name, title):
    """Strict check that a store's product title is the same item.

    Every distinctive word of the name (model names like 'Igelle', 'Iriza',
    'DiorPacific', numbers like '85' or '540') must appear in the title, and
    the brand must too. Names made only of generic words need nearly all of
    them to match.
    """
    tt = set(_tokens(title))
    bt = [t for t in _tokens(brand) if t not in ("the",)]
    if bt and not all(t in tt or "".join(bt) in tt for t in bt):
        return False
    nt = [t for t in _tokens(name) if t not in bt]
    distinct = [t for t in nt if t not in GENERIC_WORDS and len(t) > 1]
    if distinct:
        return all(t in tt for t in distinct)
    if not nt:
        return False
    return sum(t in tt for t in nt) / len(nt) >= 0.85


def find_photo_elsewhere(brand, name, sources=None):
    """Look the item up at other stores; return {"image", "source", "title"} or None."""
    if not brand or not name:
        return None
    q = urllib.parse.quote(f"{brand} {name}")
    for host in sources or PHOTO_SOURCES:
        api = f"https://{host}/search/suggest.json?q={q}&resources[type]=product&resources[limit]=10"
        try:
            res = _fetch_json(api)["resources"]["results"]["products"]
        except Exception:
            continue
        for r in res:
            if r.get("image") and title_matches(brand, name, r.get("title")):
                return {"image": _abs(r["image"], f"https://{host}/"),
                        "source": f"https://{host}{r.get('url', '').split('?')[0]}",
                        "title": html.unescape(r.get("title") or "")}
    return None


# Brand stores worth trying when we only know "Brand + Name" (e.g. a suggestion).
BRAND_SITES = {
    "rare beauty": ["www.rarebeauty.com"], "phlur": ["phlur.com"], "glossier": ["www.glossier.com"],
    "kayali": ["kayali.com"], "summer fridays": ["summerfridays.com"], "ellis brooklyn": ["ellisbrooklyn.com"],
    "beauty of joseon": ["beautyofjoseon.com"], "rom&nd": ["romand.us"], "round lab": ["roundlab.us"],
    "laneige": ["us.laneige.com"], "house of cb": ["app.houseofcb.com", "www.houseofcb.com"],
    "edikted": ["edikted.com"], "oak + fort": ["oakandfort.com"], "outcast": ["outcast-clothing.us"],
    "princess polly": ["us.princesspolly.com"], "tiger mist": ["tigermist.com"], "peppermayo": ["us.peppermayo.com"],
    "babaton": [], "aritzia": [], "skims": ["skims.com"], "brandy melville": ["us.brandymelville.com"],
    "jenni kayne": ["www.jennikayne.com"], "agolde": ["agolde.com"], "reformation": [],
    "le labo": [], "byredo": [], "diptyque": [], "jacquemus": [],
    "mach & mach": ["www.machandmach.com"], "amina muaddi": ["aminamuaddi.com"],
}


def _slug(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _shop_search(host, query):
    q = urllib.parse.quote(query)
    api = f"https://{host}/search/suggest.json?q={q}&resources[type]=product&resources[limit]=10"
    try:
        return _fetch_json(api)["resources"]["results"]["products"] or []
    except Exception:
        return []


def find_product(brand, name, category=None):
    """Find a real product page for "Brand + Name" and parse it (price, photo, colors).

    Tries the brand's own Shopify store (known list, then a brandname.com guess),
    then multi-brand Shopify stores, then Wikipedia for cars. Returns a
    parse_product()-style dict with "url", or None.
    """
    if not brand or not name:
        return None
    if (category or "").lower() == "cars":
        return wiki_product(brand, name)
    key = (brand or "").lower().strip()
    hosts = list(BRAND_SITES.get(key, []))
    if key not in BRAND_SITES:
        hosts += [f"{_slug(brand)}.com", f"www.{_slug(brand)}.com"]
    for host in hosts:                       # brand store: titles usually skip the brand
        for r in _shop_search(host, name):
            if title_matches("", name, r.get("title")):
                url = f"https://{host}{(r.get('url') or '').split('?')[0]}"
                got = parse_product(url)
                if got.get("ok") and not got.get("blocked"):
                    got["brand"] = got.get("brand") or brand
                    return got
    # (Multi-brand stores matched the wrong things too often — e.g. a belt for a
    # bag — so suggestions only take exact hits from the brand's own store.)
    return None


def _wiki_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "wishlist-app/1.0 (personal wishlist)"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=SSL_CTX) as r:
        return json.loads(r.read().decode("utf-8"))


def wiki_product(brand, name):
    """Photo + link for things best found on Wikipedia (cars)."""
    try:
        hits = _wiki_json("https://en.wikipedia.org/w/rest.php/v1/search/title?limit=5&q="
                           + urllib.parse.quote(f"{brand} {name}"))["pages"]
        ok = [h for h in hits if title_matches(brand, name, h.get("title"))]
        # Prefer the newest generation, e.g. "Aston Martin Vantage (2018)".
        yr = lambda h: int((re.search(r"\((\d{4})\)", h.get("title") or "") or [0, 0])[1])
        page = max(ok, key=yr) if ok else None
        if not page:
            return None
        d = _wiki_json("https://en.wikipedia.org/api/rest_v1/page/summary/"
                        + urllib.parse.quote(page["key"]))
    except Exception:
        return None
    img = (d.get("originalimage") or d.get("thumbnail") or {}).get("source")
    if img:
        img = re.sub(r"/\d+px-", "/1280px-", img.split("?")[0])
    url = ((d.get("content_urls") or {}).get("desktop") or {}).get("page")
    if not img and not url:
        return None
    return {"ok": True, "brand": brand, "name": name, "image": img, "url": url, "variants": [], "price": None}


# --------------------------------------------------------------------------- #
# public entry point
# --------------------------------------------------------------------------- #
def parse_product(url):
    url = (url or "").strip()
    if not re.match(r"https?://", url):
        return {"ok": False, "error": "That doesn't look like a link (needs http…)"}

    guess = guess_from_url(url)
    result = None
    page = None
    blocked = None

    prod = shopify_product(url)
    if prod:
        result = from_shopify(url, prod)

    try:
        page = fetch_html(url)
    except urllib.error.HTTPError as e:
        blocked = f"HTTP {e.code}"
    except Exception as e:
        blocked = type(e).__name__

    if page:
        pr = from_page(url, page)
        if result:
            # Shopify JSON is cleaner; fill gaps (currency, color) from the page.
            for k, v in pr.items():
                if k != "source" and not result.get(k) and v:
                    result[k] = v
        else:
            result = pr
        if prod is None and _host_label(url) == "onitsukatiger" and "/jp/" in url and not result.get("currency"):
            result["currency"] = "JPY"

    if not result:
        result = {"brand": None, "name": None, "color": None, "price": None,
                  "currency": None, "image": None, "images": [], "source": "link"}

    # Every color this item comes in, with a photo per color where we can get one.
    variants = []
    if prod:
        variants = merge_variants(shopify_color_variants(prod, url),
                                  shopify_sibling_colors(url, prod))
    elif page:
        variants = ld_color_variants(page, url)
    cur_color = result.get("color")
    if cur_color and not any((v["color"] or "").lower() == cur_color.lower() for v in variants) and variants:
        variants.insert(0, {"color": _tidy(cur_color), "image": result.get("image"),
                            "url": url, "price": result.get("price"), "available": True})
    for v in variants:
        if not v.get("image") and cur_color and (v.get("color") or "").lower() == cur_color.lower():
            v["image"] = result.get("image")
        if v.get("price") is not None:
            v["price"] = round(v["price"], 2)
    result["variants"] = merge_variants(variants, current=cur_color)

    if not result.get("image"):
        result["image"] = build.known_image(url)

    # Fill anything still missing from the URL guess.
    for k in ("brand", "name", "color"):
        if not result.get(k) and guess.get(k):
            result[k] = guess[k]
    result["currency"] = (result.get("currency") or "USD").upper()
    for k in ("brand", "name", "color"):
        result[k] = _tidy(result.get(k))
    # "Tove Mini Dress - White Polka Dot" -> "Tove Mini Dress" when the suffix is the color
    n, c = result.get("name"), result.get("color")
    if n and c:
        m = re.match(r"(.+?)\s+[-–|]\s+(.+)$", n)
        if m and m.group(2).strip().lower() == c.strip().lower():
            result["name"] = m.group(1).strip()
    if result.get("price") is not None:
        result["price"] = round(result["price"], 2)

    result.update({"ok": True, "url": url, "blocked": bool(blocked and not prod)})
    if result["blocked"]:
        result["note"] = (f"This store blocks automatic reading ({blocked}). "
                          "I guessed what I could from the link — fill in the rest.")
    elif result["source"] == "shopify":
        result["note"] = "Read from the store."
    else:
        result["note"] = "Read from the product page — double-check the details."
    return result


if __name__ == "__main__":
    import sys
    for u in sys.argv[1:]:
        print(json.dumps(parse_product(u), indent=2, ensure_ascii=False))
