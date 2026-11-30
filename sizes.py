#!/usr/bin/env python3
"""
Learn your sizes from what's already on the wishlist.

    learn_sizes(items) -> {category: [{"kind", "label", "value"}, ...]}
    size_for(sizes, category, name) -> best size string for a new item, or None

Sizes in the sheet look like "XXS", "0", "23" (jeans), "6.5", "36",
"6.5B/36EU", "womens 6.5, mens 5". We split them into kinds — letter sizes,
US numeric, jeans waist, EU shoe, sneaker (women's/men's) — and keep the most
common value of each kind per category. If two neighbouring values are both
common (shoes in 6 and 6.5), the label shows the range.
"""

import re
from collections import Counter, defaultdict

LETTERS = ["XXXS", "XXS", "XS", "S", "M", "L", "XL", "XXL"]
JEANS_WORDS = re.compile(r"\b(jeans?|denim)\b", re.I)
SNEAKER_WORDS = re.compile(r"\b(sneakers?|trainers?|samba|club c|mexico|gazelle|dunk|air force|runner)\b", re.I)
KIND_LABEL = {"letter": "", "num": "size", "waist": "jeans", "us": "US", "eu": "EU", "sneaker": "sneakers"}
KIND_ORDER = ["letter", "num", "waist", "us", "eu", "sneaker"]


def _name(it):
    f = it.get("fields", {})
    return " ".join(str(f.get(k) or "") for k in ("Name", "Type"))


def _size_text(it):
    for k, v in (it.get("fields") or {}).items():
        if k.strip().lower() == "size" and v not in (None, ""):
            return str(v).strip()
    return None


def classify(size, category, name):
    """Yield (kind, value) pairs found in one size string."""
    s = size.strip()
    low = s.lower()
    if low in ("os", "one size", "o/s", "n/a"):
        return
    # Sneaker sizing: "womens 6.5, mens 5", "mens 5, unisex 23.5"
    w = re.search(r"\bwom[ae]n'?s?\s*(\d+(?:\.\d)?)", low)
    m = re.search(r"(?<![a-z])men'?s?\s*(\d+(?:\.\d)?)", low)
    if w or m:
        if w:
            yield "sneaker_w", w.group(1)
        if m:
            yield "sneaker_m", m.group(1)
        return
    for part in re.split(r"[,/]", s):
        p = part.strip().upper()
        if not p:
            continue
        if p in LETTERS:
            yield "letter", p
            continue
        m = re.fullmatch(r"(\d+(?:\.\d)?)\s*([A-Z]{0,2})", p)
        if not m:
            continue
        n, suffix = float(m.group(1)), m.group(2)
        val = m.group(1)
        is_shoes = "shoe" in category.lower()
        if suffix == "EU" or (is_shoes and 34 <= n <= 46):
            yield "eu", val
        elif is_shoes and n <= 15:
            yield "us", val
        elif not is_shoes and JEANS_WORDS.search(name) and 22 <= n <= 36:
            yield "waist", val
        elif not is_shoes and n <= 20:
            yield "num", val


def _label(kind, counts):
    (top, c1), *rest = counts.most_common()
    value = top
    # Neighbouring half-size that's nearly as common -> show a range (6–6.5).
    if rest and kind in ("us", "num"):
        nxt, c2 = rest[0]
        try:
            a, b = float(top), float(nxt)
            if abs(a - b) <= 0.5 and c2 >= max(2, c1 * 0.5):
                lo, hi = sorted([top, nxt], key=float)
                value = f"{lo}–{hi}"
        except ValueError:
            pass
    prefix = KIND_LABEL[kind]
    return value, (f"{prefix} {value}".strip())


def learn_sizes(items):
    by = defaultdict(lambda: defaultdict(Counter))
    for it in items:
        s = _size_text(it)
        if not s:
            continue
        cat = it.get("category", "")
        for kind, val in classify(s, cat, _name(it)):
            by[cat][kind][val] += 1
    out = {}
    for cat, kinds in by.items():
        # Women's + men's sneaker sizes become one "W 6.5 / M 5" row.
        sw, sm = kinds.pop("sneaker_w", None), kinds.pop("sneaker_m", None)
        if sw or sm:
            parts = []
            if sw:
                parts.append("W " + sw.most_common(1)[0][0])
            if sm:
                parts.append("M " + sm.most_common(1)[0][0])
            kinds["sneaker"] = Counter({" / ".join(parts): 1})
        rows = []
        for kind in KIND_ORDER:
            if kind in kinds:
                value, label = _label(kind, kinds[kind])
                rows.append({"kind": kind, "value": value, "label": label})
        if rows:
            out[cat] = rows
    return out


def apply_my_sizes(learned, mine):
    """Your own corrections win: mine = {category: {kind: value}}, e.g.
    {"shoes": {"us": "5.5–6"}}. A value of null removes that kind."""
    out = {c: [dict(r) for r in rows] for c, rows in learned.items()}
    for cat, kinds in (mine or {}).items():
        rows = {r["kind"]: r for r in out.get(cat, [])}
        for kind, value in kinds.items():
            if value in (None, ""):
                rows.pop(kind, None)
            else:
                rows[kind] = {"kind": kind, "value": str(value),
                              "label": f"{KIND_LABEL.get(kind, '')} {value}".strip(), "set": True}
        out[cat] = [rows[k] for k in KIND_ORDER if k in rows]
    return out


def size_for(sizes, category, name=""):
    """Pick the size to pre-fill for a new item in this category."""
    rows = {r["kind"]: r for r in sizes.get(category, [])}
    if not rows:
        return None
    name = name or ""

    def first(v):  # "6–6.5" -> "6"; you can still edit it
        return v.split("–")[0]

    if JEANS_WORDS.search(name) and "waist" in rows:
        return rows["waist"]["value"]
    if SNEAKER_WORDS.search(name) and "sneaker" in rows:
        return rows["sneaker"]["value"]
    for kind in ("letter", "us", "eu", "num"):
        if kind in rows:
            return first(rows[kind]["value"])
    return None


if __name__ == "__main__":
    import json
    import build
    data = build._load_json(build.DATA_FILE, {"items": []})
    print(json.dumps(learn_sizes(data["items"]), indent=2))
