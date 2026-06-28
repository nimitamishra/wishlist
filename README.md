# Wishlist app

Turn an Excel or CSV wishlist into a private, interactive local page — with
auto-fetched product photos, live price tracking + history, currency conversion
to USD, per-category and multi-select totals, an in-page "add item" form, and
optional Claude-powered similar-item suggestions.

Everything runs locally. Nothing leaves your machine except the requests that
fetch product photos / prices / exchange rates (and Claude calls, if you opt in).

![local • private • free](https://img.shields.io/badge/local-private%20%E2%80%A2%20free-c8728a)

## Features
- **Reads any wishlist file** — a `.xlsx`/`.xlsm`/`.csv` with any filename.
  For Excel, every tab becomes a category; for CSV, the optional `Category`
  column (else the filename) sets the category.
- **Real links from Excel hyperlinks** (handles "friendly text" links).
- **Photos + live prices** scraped best-effort for items that have a link.
- **Price history** sparklines (accumulates as you re-run / schedule builds).
- **Currency → USD** using live exchange rates, so you see real cost.
- **Per-category total** ("cost to own everything") + **multi-select total**.
- **Add & edit items in the UI** — add new items, or fill in/fix existing rows
  (e.g. ones missing a name or link). Edits are stored as an overlay and never
  touch your original spreadsheet; adding a link makes that item start fetching.
- **Suggestions** — curated by default; live "you might also like" with Claude.
- **Find cheaper** — best-effort web search per item (smarter with Claude).
- Graceful degradation: blocked/link-less items still show with your data.

## Quick start
```bash
pip install openpyxl certifi          # required
python3 build.py                      # read xlsx, fetch photos/prices/FX
./run.sh                              # serve + open the page (port 8777)
```
Drop your wishlist file (any `.xlsx`/`.xlsm`/`.csv`, any filename) into
`wishlist_app/` — a single such file is auto-discovered. With several, name one
`wishlist.*` or pass the path: `python3 build.py path/to/file.csv` (or set
`WISHLIST_FILE`). The committed `wishlist.sample.*` files are ignored by
discovery. See `wishlist.sample.xlsx` / `wishlist.sample.csv` for the expected
columns: `Brand, Name, Color, Size, Link, Price, How Badly Do I Want It?` —
column sets can vary per tab.

**CSV format:** header row first; a column whose header contains `Link` supplies
the URL (plain `http…` string); an optional `Category` column groups rows into
categories (without it the filename becomes the single category). Blank rows are
skipped.

## Optional: Claude features (suggestions + smarter price comparison)
```bash
pip install anthropic
export ANTHROPIC_API_KEY=sk-ant-...
./run.sh
```
Without a key these degrade to curated suggestions + a Google Shopping search.

## Keeping prices fresh
```bash
python3 build.py            # incremental (skips items checked in ~20h)
python3 build.py --refresh  # force re-fetch all linked items
```
Schedule a daily refresh so price history builds on its own:
```bash
# crontab -e
0 9 * * *  cd /path/to/wishlist_app && /usr/bin/python3 build.py >> /tmp/wishlist_build.log 2>&1
```

## How it works
- `build.py` — finds & reads your wishlist file (xlsx/csv) + UI-added items
  (`user_items.json`), scrapes
  photo/price/currency, fetches FX, writes `data.json` + price history in `cache.json`.
- `server.py` — serves the page and a small JSON API (`/api/add`, `/api/suggest`,
  `/api/cheaper`, `/api/fx`).
- `llm.py` — optional Claude calls (uses `claude-opus-4-8`); no-ops without a key.
- `index.html` — the single-file UI.

## Good to know
- Only items **with a link** can get a photo / live price. Add a link to any row
  (or via the UI) and it upgrades on the next build.
- Some big retailers **block automated fetches** (403) — those fall back to your
  sheet data + a search button. Expected with the free approach.
- Generated/personal files are git-ignored — the repo ships no personal data.
  Any `.xlsx`/`.xlsm`/`.csv` (except the `wishlist.sample.*` templates) is
  ignored, along with `data.json`, `cache.json`, `user_items.json`, `images/`.

See `IDEAS.md` for the roadmap (incl. the outfit-photo → find/vibe-match idea).

## License
MIT — see `LICENSE`.
