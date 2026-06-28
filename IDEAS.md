# Ideas / roadmap

Future directions, not yet built.

## Outfit-photo → find or vibe-match (RL angle)
Drop in a photo of an outfit and either (a) identify the actual items in it, or
(b) suggest similar items that match the *vibe*. This is the bigger,
research-flavored feature:

- **Identify:** vision model locates garments, then reverse-image / visual
  product search to find the exact or closest products. Hard part is reliable
  product matching across retailers.
- **Vibe-match:** embed the outfit's style (color palette, silhouette, aesthetic)
  and retrieve wishlist items / shoppable products with similar embeddings.
  The "RL angle" — learn from which suggestions the user saves/dismisses to
  personalize the style model over time.
- Likely needs: a vision model (Claude vision can describe/locate), an image
  embedding model, and either a shopping API or a curated product index.

## Smaller next steps
- Real "cheaper elsewhere" via a shopping API (SerpAPI / Google Shopping) for
  authoritative price comparison instead of best-effort search + Claude web search.
- Price-drop alerts (email/desktop notification when a tracked price falls).
- Headless-browser fetch fallback for JS-rendered / bot-blocked retailers.
- Per-item currency override and a "budget" view (what fits under $X).
