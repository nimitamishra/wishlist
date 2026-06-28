"""
Optional Claude-powered features: similar-item suggestions and a smarter
"cheaper elsewhere" search. Everything here is best-effort and OFF unless the
environment is set up:

    pip install anthropic
    export ANTHROPIC_API_KEY=sk-ant-...

If the SDK isn't installed or no key is present, the functions return a small
dict with {"available": False, ...} and the UI falls back to a plain web search.
"""

import os
import json

MODEL = "claude-opus-4-8"


def _client():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    return anthropic.Anthropic()


def available():
    return _client() is not None


def _summarize_items(items, limit=40):
    """Compact text view of the wishlist for prompting."""
    lines = []
    for it in items[:limit]:
        f = it.get("fields", {})
        brand = f.get("Brand", "")
        name = f.get("Name") or f.get("Type") or ""
        price = it.get("live_price") or f.get("Price")
        lines.append(f"- [{it.get('category')}] {brand} {name} (${price})".strip())
    return "\n".join(lines)


def suggest(items, category=None):
    """Return {available, suggestions:[{brand,name,why,search}]}."""
    client = _client()
    if client is None:
        return {"available": False}

    scoped = [i for i in items if not category or i.get("category") == category]
    context = _summarize_items(scoped)
    scope_txt = f"the '{category}' category" if category else "this wishlist"

    schema = {
        "type": "object",
        "properties": {
            "suggestions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "brand": {"type": "string"},
                        "name": {"type": "string"},
                        "why": {"type": "string"},
                        "search": {"type": "string"},
                    },
                    "required": ["brand", "name", "why", "search"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["suggestions"],
        "additionalProperties": False,
    }

    prompt = (
        f"Here is {scope_txt} (an aspirational shopping wishlist):\n\n{context}\n\n"
        "Suggest 5 specific items the owner would likely love but that are NOT "
        "already listed. Match their taste, brands, and price range. For each, give "
        "a real brand + product name, a one-sentence reason tied to their taste, and "
        "a concise web-search query to find it. Avoid duplicates of what's listed."
    )

    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=1500,
            thinking={"type": "adaptive"},
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
        text = next(b.text for b in resp.content if b.type == "text")
        return {"available": True, **json.loads(text)}
    except Exception as e:
        return {"available": False, "error": f"{type(e).__name__}: {e}"}


def cheaper(item):
    """Use Claude + web search to look for the item cheaper elsewhere.

    Returns {available, summary, found:[{retailer,price,url}]}.
    """
    client = _client()
    if client is None:
        return {"available": False}

    f = item.get("fields", {})
    desc = " ".join(
        str(f.get(k, "")) for k in ("Brand", "Name", "Type", "Color")
    ).strip()
    cur_price = item.get("live_price") or f.get("Price")

    prompt = (
        f"Find the lowest current online price for this exact product:\n"
        f"  {desc}\n"
        f"Reference price seen: {cur_price}. Search a few major retailers, then "
        f"report any legitimate listings cheaper than (or close to) that price. "
        f"Give retailer name, price, and URL for each. If you can't verify a lower "
        f"price, say so plainly."
    )

    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=2000,
            thinking={"type": "adaptive"},
            tools=[{"type": "web_search_20260209", "name": "web_search"}],
            messages=[{"role": "user", "content": prompt}],
        )
        text = "\n".join(b.text for b in resp.content if b.type == "text")
        return {"available": True, "summary": text}
    except Exception as e:
        return {"available": False, "error": f"{type(e).__name__}: {e}"}
