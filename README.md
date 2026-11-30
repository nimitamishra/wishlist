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

## Add links from your phone
The shared site has an owner-only **+ Add links** button. It opens a
pre-filled GitHub issue; a GitHub Action then adds the links (same parsing,
guessed categories and learned sizes as the local app), saves them, republishes
the site, comments what it added, and closes the issue. The laptop doesn't need
to be on.

**Where the data lives.** The repo is public, so your personal files
(`wishlist.xlsx`, `user_items.json`, `overrides.json`, `cache.json`,
`data.json`, `images/`) go in a separate **private** repo, `<you>/wishlist-data`.
`main` still has no personal data; `gh-pages` only has the trimmed read-only
copy, as before. The Action reaches the private repo with a deploy key that
can write only that repo.

**One-time setup** (on the laptop, needs the [GitHub CLI](https://cli.github.com) logged in):
```bash
python3 sync.py setup
```
This creates the private `wishlist-data` repo, pushes your current data to it
(checked out in `.data/`, git-ignored), adds a write deploy key to it and saves
the private half as the `DATA_DEPLOY_KEY` Actions secret here, and creates the
`add-links` label. Then re-publish once (**Publish ↗**) so the site knows where
to send links, and on your phone open the site once with `#owner` at the end
(`https://<you>.github.io/<repo>/#owner`). The button stays on for that browser;
`#guest` hides it. Your friend never sees it.

**Using it.** Tap **+ Add links**, paste links, optionally pick a category /
want level, tap **Send to GitHub ↗**, then **Create** on GitHub (you need to be
signed in to GitHub there). A few minutes later the issue has a reply listing
what was added, and the site is updated. Other ways in:
- `https://<you>.github.io/<repo>/#add=<link>` opens the form pre-filled
  (handy from an iOS Shortcut on the share sheet).
- **Actions → Add links → Run workflow**, pasting links.
- Reopen an issue to retry it.

Only issues opened by the repo owner are acted on (anyone can open issues on a
public repo, and anyone can see them — the links end up on the public site
anyway). If you send several issues within seconds, GitHub may skip one of the
queued runs; reopen it.

**Keeping the laptop in sync.** With setup done, the local server pulls from
the data repo when it starts and whenever you open the page, and pushes after
every add / edit / delete. `python3 add.py` does the same. By hand:
```bash
python3 sync.py pull     # get links added from the phone
python3 sync.py push     # send laptop changes (e.g. after editing wishlist.xlsx)
python3 sync.py status
```
If the laptop was offline while you added from the phone, `pull` merges per
item: new items from both sides are kept, a conflicting edit made on the laptop
wins, price history from both is kept, and `data.json` is rebuilt. Nothing is
lost either way — every change is a commit in the private repo. On a second
laptop, run `python3 sync.py clone`. Without setup, none of this runs and the
app works as before.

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
  `/api/delete`, `/api/parse`, `/api/add-links`, `/api/suggest`, `/api/cheaper`,
  `/api/fx`, `/api/sync`).
- `publish.py` — builds the read-only site and pushes it to `gh-pages`.
- `sync.py` — keeps the data files in step with the private data repo.
- `.github/workflows/add-links.yml` + `.github/scripts/add_from_issue.py` —
  the "Add links" Action; `.github/ISSUE_TEMPLATE/add-links.yml` is its form.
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
  With phone adds set up they also live in your private `wishlist-data` repo.

See `IDEAS.md` for the roadmap (incl. the outfit-photo → find/vibe-match idea).

## License
MIT — see `LICENSE`.
