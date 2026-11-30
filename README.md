# Wishlist app

Turn a multi-tab Excel wishlist into a private, interactive local page — with
auto-fetched product photos, live price tracking + history, currency conversion
to USD, per-category and multi-select totals, an in-page "add item" form, and
optional Claude-powered similar-item suggestions.

Everything runs locally. Nothing leaves your machine except the requests that
fetch product photos / prices / exchange rates (and Claude calls, if you opt in).

![local • private • free](https://img.shields.io/badge/local-private%20%E2%80%A2%20free-c8728a)

## Features
- **Reads every tab** of `wishlist.xlsx`; each tab becomes a category.
- **Real links from Excel hyperlinks** (handles "friendly text" links).
- **Photos + live prices** scraped best-effort for items that have a link.
- **Price history** sparklines (accumulates as you re-run / schedule builds).
- **Currency → USD** using live exchange rates, so you see real cost.
- **Per-category total** ("cost to own everything") + **multi-select total**.
- **Paste a link, get the details** — the add form reads the product page
  (Shopify stores, JSON-LD / OpenGraph tags) and fills in brand, name, color,
  price and photo, and guesses the category. If a store blocks automated
  reads, it guesses brand / name / color from the link itself. Paste many
  links at once with "Paste many links", or from the terminal:
  `python3 add.py URL [URL ...]` (`--category shoes`, `--want 5`).
- **Multiple colors per item** — pasting a link finds every color the item
  comes in, with a photo per color: colors inside the product, *and* colors the
  store sells as separate pages under the same name (found through the store's
  own search; Shopify) or JSON-LD ProductGroup variants. Pick the colors you
  want; add any color by hand with a photo URL or an uploaded screenshot. Cards
  show swatches that swap the photo, and totals count each color you want.
- **Learns your sizes** — `sizes.py` reads the Size column across your items
  and keeps your usual size per category and kind (letter, jeans waist, US/EU
  shoe, sneaker W/M). New items get it pre-filled (jeans get the waist size),
  the add form offers your usual sizes as one-tap chips, and the shared site
  shows a "my sizes" line so gifts fit.
- **Delete items** — hides them via `overrides.json`; the sheet is untouched.
  Rows with no name and no link (blank template rows, total rows) are skipped.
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
Put your spreadsheet at `wishlist_app/wishlist.xlsx` (see `wishlist.sample.xlsx`
for the expected columns: `Brand, Name, Color, Size, Link, Price,
How Badly Do I Want It?` — column sets can vary per tab).

## Optional: Claude features (suggestions + smarter price comparison)
```bash
pip install anthropic
export ANTHROPIC_API_KEY=sk-ant-...
./run.sh
```
Without a key these degrade to curated suggestions + a Google Shopping search.

## Share it (GitHub Pages)
Click **Publish ↗** in the app, or run:
```bash
python3 publish.py
```
This builds a **read-only** copy (no add/edit/delete, items marked "Got it?"
left out) and force-pushes it to the `gh-pages` branch, then turns on GitHub
Pages if needed. It lives at `https://<you>.github.io/<repo>/`. Personal data
only goes to `gh-pages`, never `main`, but the site is public to anyone with
the link. Re-publish after adding items. `python3 publish.py --dry-run`
builds `.site/` locally without pushing.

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
- `build.py` — reads the xlsx + UI-added items (`user_items.json`), scrapes
  photo/price/currency, fetches FX, writes `data.json` + price history in `cache.json`.
- `server.py` — serves the page and a small JSON API (`/api/add`, `/api/edit`,
  `/api/delete`, `/api/parse`, `/api/add-links`, `/api/suggest`, `/api/cheaper`, `/api/fx`).
- `publish.py` — builds the read-only site and pushes it to `gh-pages`.
- `sizes.py` — learns your usual sizes from the list.
- `scrape.py` — reads a product link into wishlist fields; `add.py` — bulk add from links.
- `llm.py` — optional Claude calls (uses `claude-opus-4-8`); no-ops without a key.
- `index.html` — the single-file UI.

## Good to know
- Only items **with a link** can get a photo / live price. Add a link to any row
  (or via the UI) and it upgrades on the next build.
- Some big retailers **block automated fetches** (403) — those fall back to your
  sheet data + a search button. Expected with the free approach.
- Generated/personal files (`wishlist.xlsx`, `data.json`, `cache.json`,
  `user_items.json`, `images/`) are git-ignored — the repo ships no personal data.

See `IDEAS.md` for the roadmap (incl. the outfit-photo → find/vibe-match idea).

## License
MIT — see `LICENSE`.
