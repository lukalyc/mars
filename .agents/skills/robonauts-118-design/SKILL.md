---
name: robonauts-118-design
description: Apply the Robonauts FRC Team 118 "High-Contrast Starfield" UI theme (black/white/gray glass UI, solid gold accents, red caps, twinkling parallax starfield, status lamps, Nasalization 118 wordmark). Use when building or restyling any Team 118 / Robonauts frontend, dashboard, kiosk, or pit/cart tool, or when the user mentions "118 design", "Robonauts theme", or "starfield theme".
---

# Robonauts 118 — High-Contrast Starfield

A dark, high-contrast kiosk/dashboard look: neutral black, white and gray carry the interface; gold is a rare
solid accent; red is the only coloured accent; a slowly drifting, twinkling starfield sits behind frosted glass cards.
Built for touch screens read from across a pit, so everything is large, bold and WCAG AA.

## Files in this skill

| Path | What it is |
|---|---|
| `reference/theme.css` | Full working theme for Tailwind v4: tokens, `--hig-*` semantic layer, glass, buttons, caps, lamps, starfield, dropdown, reduced-motion/transparency. Start from this. |
| `assets/stars-far.svg`, `assets/stars-near.svg` | Static reference/preview star tiles (far 1720×1180, near 1560×1060). Apps don't need them: `sky.ts` generates the same layout from a seed. Never put CSS `@keyframes` or `<feGaussianBlur>` in them, and never use them as animated CSS backgrounds: Firefox re-rasterizes those on the CPU every frame (~5 cores busy). |
| `assets/team-118-mark.svg` | "118" in Nasalization, pre-outlined to paths, white fill. |
| `scripts/gen_stars_parallax.py` | Regenerates the two static star tiles: `python gen_stars_parallax.py <out-dir>...` |
| `scripts/sky.ts` | Canvas starfield (parallax drift, per-star twinkle, mouse easing) + random sky events: call `startSkyEvents()` once from `main.tsx`. |
| `scripts/outline_118.py` | Outlines text from an OTF to SVG: `PYTHONPATH=<fonttools> python outline_118.py "Nasalization Rg.otf" 118 out.svg` |

## Apply it

1. Copy `reference/theme.css` into the app's main CSS (e.g. `src/index.css`), `scripts/sky.ts` into `src/sky.ts`,
   and `assets/team-118-mark.svg` into `src/assets/` (the star SVGs aren't needed).
   If the app already uses semantic tokens, remap them onto the spec tokens instead of rewriting components.
2. Load fonts: `Inter:400;500;600;700`, `JetBrains Mono:500;600;700`, `Space Grotesk:600;700`
   (Google Fonts link, or self-host for offline kiosks).
3. Put `stars` on the page root and `bg-ink` on `<body>`.
4. Call `startSkyEvents()` once from `main.tsx`, before `createRoot(...)`. It mounts the `<canvas class="sky-canvas">`
   starfield, mouse parallax, satellites and shooting stars, and waits (MutationObserver) for React to render `.stars`.
   Don't add your own `pointermove` handler or `--star-px`/`--star-py` CSS variables; parallax lives in `sky.ts`.
5. Serve `index.html` with `Cache-Control: no-cache` (hashed JS/CSS can cache normally) so kiosks pick up a new
   build after an update instead of loading a stale bundle.
6. Restyle components with the rules below, then screenshot every view and check them against the checklist.

## Tokens

| Token | Value | Use |
|---|---|---|
| `--ink` | `#0A0A0A` | Page background; text on gold/white |
| `--raised` | `#262626` | Grey controls and tiles |
| `--border` | `#333333` | Inputs, chips on raised controls |
| `--text-hi` / `--text` / `--text-2` | `#FFF` / `#F5F5F5` / `#D4D4D4` | Headings / body / secondary |
| `--subtle` | `#8A8A8A` | Darkest allowed text gray |
| `--glass` | `rgba(28,28,28,.42)` + `blur(2.5px)` | Cards |
| `--glass-edge` | `rgba(255,255,255,.09)` | 1px card edge |
| `--glass-tile` | `rgba(255,255,255,.05)` | Tiles inside cards |
| `--gold` | `#D4A017` | Solid fills and top caps only |
| `--red` / `--red-text` | `#C8102E` / `#FF5A6E` | Red fills and caps / red text and errors on dark |
| `--green` | `#1FA34A` | Status lamps only |

Fonts: Space Grotesk 700 for headings, Inter for UI, JetBrains Mono for every number, ID, size and match label.

## Rules

**Colour**
- Neutral black, white and gray do the work. No gradients, no drop shadows, no emoji.
- Gold is a **solid fill with bold ink text**: the one primary button per view, and "safe, act now" status tiles
  (e.g. "Unplug media tablet", "Grab tablet", "Safe to remove shuttle"). Never gold text or translucent gold.
- Red is the only coloured accent: the red left cap and red label on the active-match control, and errors.
  No blue accents.
- Selected = white fill + ink text. Unselected = `--raised` + `--text-2`.
- Text never darker than `#8A8A8A`; check contrast on chips (raise to `--text-2` if needed).

**Caps** (inset `box-shadow`, so no layout shift)
- **Gold top cap (3px)** on non-clickable grey tiles inside cards: status/progress tiles, docked/syncing devices,
  error tiles, empty states, info rows.
- **Never** a top cap on pills: buttons, inputs, selects, round chips, match badges, nav tabs, header icons.
- **No coloured side caps**, except a 6px red left cap on the active-match control ("Q42 · Switch match").
- Never combine a top cap with a side cap on one element. Solid gold/white tiles get no caps.

**Status at a glance: lamps, not caps**
- A 12px dot with a 2px ink ring inside the tile's status chip (`<span class="hig-lamp" data-state="…">`):
  `safe` = steady green, `hold` = pulsing red (still moving data, don't unplug), `error` = steady red.
  Use `hig-lamp-lg` (16px) next to big percentages. Idle/standby shows no lamp. The pulse stops under reduced motion.

**Surfaces and controls**
- Cards: glass + 1px `--glass-edge` border + 16px radius. Tiles 12px, controls 10px, chips fully round.
- Buttons 44–52px tall, 10px radius, bold, no outlines: `hig-btn-primary` (gold), `hig-btn-secondary` (white),
  `hig-btn-tertiary` (grey). Focus ring: 2px `--text` outline.
- Header: `--glass-head` + 3px blur + 1px divider. Team mark is the white outlined "118" SVG, no tile.
- Popovers (e.g. USB shuttle): near-opaque `rgba(22,22,22,.94)` + 6px blur.
- Dropdowns: `hig-select` + a lucide `ChevronDown` with `hig-select-chevron`. Chromium gets a styled picker
  (`appearance: base-select`): dark rounded panel, 44px mono option rows, white selected row, flipped chevron.

**Starfield**
- `.stars` root with a single fixed `<canvas class="sky-canvas">` mounted by `scripts/sky.ts`. Renders two seamless parallax layers (far `1720×1180` dots, near `1560×1060` four-point sparkles + dots) using pre-rendered offscreen sprites (zero per-frame blur, zero animated-SVG CPU re-rasterization in Firefox).
- Each star has a 1 in 20 chance of gold (`#D4A017`) and 1 in 40 of FIRST blue-banner blue (`#0066B3`, drawn
  slightly larger so it reads); the rest are white.
- Drifts upward: far ~2.1px/s (568s per tile), near ~4.5px/s (233s per tile). Every star twinkles on its own timer; four-point stars also glint (scale) and have subtle softness baked into the sprite.
- Idle loop paces at ~20 FPS (ramping to 60 FPS only while mouse parallax is settling) and pauses completely when `document.hidden`. Under `prefers-reduced-motion: reduce` it draws one still frame and stops; it re-renders only on resize or when the setting changes.
- Star positions come from a seeded PRNG (mulberry32), so the sky looks the same on every load and on every screen. The canvas backing store follows `devicePixelRatio` capped at 2, and sprites are rebuilt only when the size or DPR changes.
- Keep it to that one canvas: no star `background-image`s, no CSS animations per star, no `filter: blur()` on the sky.
- Mouse parallax moves layers **with** the mouse inside `sky.ts` (zero `:root` CSS var mutations): far ±14px × ±10px, near ±36px × ±26px, smoothly eased. Mouse only (touch kiosks are unaffected); everything stops under `prefers-reduced-motion`.
- Sky events (`scripts/sky.ts`): a satellite (steady 3px dot) crosses the whole screen at 170–260px/s every 9–22s;
  a shooting star (thin 1.5px streak, 80–160px, bright head) follows a gentle arc for 160–340px over 1–1.5s, then burns out in a
  four-point twinkle, every 3.5–9s.
  Spawned into `.stars` behind the UI, skipped when the tab is hidden or reduced motion is on.

```tsx
// main.tsx — mounts canvas starfield, mouse parallax, satellites, and shooting stars
import { createRoot } from "react-dom/client";
import { startSkyEvents } from "./sky";
import App from "./App";
import "./index.css";

startSkyEvents(); // before createRoot, so the canvas mounts as soon as .stars renders
createRoot(document.getElementById("root")!).render(<App />);
```

## Branding: Nasalization

Only 118 branding uses Nasalization; no other text does. The free Typodermic desktop licence does **not** allow
embedding the font file in websites, apps or software, but it does allow fixed outlined lettering. So never ship
the `.otf`/webfont. Use `assets/team-118-mark.svg`, or outline new branding text with `scripts/outline_118.py`.
That needs `fonttools` (`pip install --target <dir> fonttools`) and the user's local copy of the font.

## Pre-ship checklist

- [ ] At most one gold primary button per view; gold appears only as solid fills and top caps.
- [ ] No top caps on pills; no side caps except the active-match red cap; no element with both.
- [ ] Every status tile has a lamp in the right state; idle tiles have none.
- [ ] No blue, no gradients, no drop shadows, no gray text darker than `#8A8A8A`.
- [ ] Numbers and IDs use JetBrains Mono; headings use Space Grotesk.
- [ ] Starfield drifts, twinkles and follows the mouse, and all of it stops under reduced motion.
- [ ] Starfield is the single `sky.ts` canvas: no star SVG backgrounds, and no `@keyframes` or `feGaussianBlur` in any star SVG.
      CPU stays low when idle in Firefox, and the loop stops while the tab is hidden.
- [ ] In this repo, `sky.ts` and `index.css` stay identical across the Pit dashboard, the Cart frontend and this skill
      (the skill's `theme.css` differs only in its header comment); `pytest tests/test_starfield_perf.py` passes.
- [ ] `index.html` is served with `Cache-Control: no-cache`.
- [ ] No Nasalization font file in the build output.
- [ ] Build passes; screenshot each view (headless Edge/Chrome at 1440×900) and compare.
