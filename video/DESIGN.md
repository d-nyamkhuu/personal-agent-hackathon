# CancelGuard Demo Video — Style Guide

1920×1080 · 30 fps · 2:00 · captions only (designed for muted playback).
Every scene is built to these rules; if a scene breaks one, fix the scene.

## Look: "dark product film"

Premium dark UI aesthetic (Linear / Vercel launch-film family), matched to the
DarkCancelBench Explorer dark theme so real screenshots and replays sit natively.

| Token | Value | Use |
| --- | --- | --- |
| `bg` | `#07090D` | base background |
| `bgGlow` | radial `#0F1A1F` → transparent | drifting background glow (never a flat fill) |
| `surface` | `#10141B` | cards, browser chrome, phone body |
| `border` | `#1E2430` (1px) | card edges |
| `text` | `#EDEFF3` | primary text |
| `muted` | `#8A93A6` | supporting text, labels |
| `accent` | `#22C55E` | CancelGuard / "trusted" / success — the one hero color |
| `cyan` | `#2DD4BF` | logo shield, secondary highlight, data lines |
| `danger` | `#F43F5E` | dark patterns, fees, failures |
| `warn` | `#F59E0B` | approval-pending moments |
| `imsg` | `#0A84FF` | iMessage outgoing bubble only |

No purple-on-dark gradients. One accent per scene dominates; red appears only
where something is a threat.

## Typography

- **Geist** (display + body), **Geist Mono** (codes, tool calls, numbers in tables).
- Weights 400–600 only. Headlines 600 with `-0.03em` tracking; labels 500 uppercase `+0.08em`.
- Minimum sizes at 1920 wide: headline ≥ 96px, hero stat ≥ 160px, supporting text ≥ 48px,
  caption ≥ 40px, small labels ≥ 28px (nothing smaller is meant to be read).
- Safe area: key text ≥ 140px from sides, ≥ 100px from top/bottom.
- Tabular numerals (`font-variant-numeric: tabular-nums`) for every counting number.

## Layers (every scene)

1. **Background** — `bg` + 1–2 slow-drifting radial glows + faint 48px grid at 3% opacity + vignette.
2. **Content** — one focal point per frame, on a thirds line rather than dead centre.
3. **Atmosphere** — SVG film grain (`feTurbulence`, `mix-blend-mode: overlay`, opacity 0.04) on top;
   optional light sweep across a card after it settles.

## Motion

All motion from `useCurrentFrame()` + `interpolate`/`spring`. No CSS transitions. Never linear easing.

| Preset | Value | Use |
| --- | --- | --- |
| `snappy` | `Easing.bezier(0.16, 1, 0.3, 1)` | default entrance |
| `dramatic` | `Easing.bezier(0.7, 0, 0.3, 1)` | camera moves, big reveals |
| `springPrecise` | `{damping: 200, stiffness: 300, mass: 1}` | UI elements, bubbles |
| `springPremium` | `{damping: 200, stiffness: 80, mass: 2}` | hero titles, chart bars |
| `springSlam` | `{damping: 15, stiffness: 300, mass: 0.8}` | hero stat landing (98%) |

- **Entrance** = 3 properties at once: opacity 0→1 (12f), translateY 40→0 (15f), blur 8px→0 (12f).
- **Exit** = compound: opacity →0 over last 9f, scale 1→0.96 over last 12f, blur →6px.
- **Stagger** 4–6 frames (130–200 ms) between siblings; never animate a group at once.
- **Text** reveals word-by-word (3f stagger) for headlines; typewriter (≈45 chars/s) only for
  chat/agent text.
- **Holds**: no fully static frame > 2s — something always drifts (glow, Ken Burns ≥ 1.0→1.04).
- **Pacing** alternates FAST → SLOW → FAST: montage beats 0.5–1s, feature beats 3–5s,
  hero moments get a 1.5s hold.

## Camera on real footage

- Replays/screenshots live inside a browser-chrome frame (rounded 16px, `surface` toolbar,
  URL pill) with a soft shadow + 1px border; never raw full-bleed.
- Slight 3D tilt on entry (`rotateX 8°→0`, `perspective 2000px`) for the hero device shots.
- **Zoom callouts** for anything small that matters ($45 box, OTP digits, confirmation code):
  camera scales 1→1.8 into the region with `dramatic` easing, plus an accent ring/underline.
- Ken Burns on static grids (scale 1.0→1.06, slow pan).

## Transitions

Duration 8–12 frames. Vary type; never transition while text is being read.

| Between | Type |
| --- | --- |
| Hook montage beats | hard cuts |
| Hook → Title | zoom-through + blur |
| Title → Demo | scale-dissolve |
| Demo → Architecture | crossfade |
| Architecture → Benchmark | directional wipe |
| Within benchmark | slide / morph of shared element (counter persists) |
| → Outro | fade to black glow |

## Captions

Lower-third pill, bottom-left on thirds: `surface` at 80% + backdrop blur, 1px border,
40–48px Geist 500, a 6px accent dot at left. Max ~8 words, on screen ≥ 1.5s per 5 words.
Key word in the caption may be tinted (`accent` / `danger`).

## Avoid

Identical layouts in consecutive scenes · bare opacity-only fades · uniform stagger ·
emoji icons (use lucide-style line icons) · flat solid backgrounds · text under 28px ·
more than one hero element per frame · purple gradients.

## Sources

- Remotion official skills — `remotion-create/video-layout.md` (safe area, min sizes, one focal point),
  `remotion-best-practices` (frame-driven animation, `Easing.spring`, TransitionSeries).
  https://github.com/remotion-dev/skills
- memex-lab "product-launch-video" skill (timing, easing/spring presets, layering, compound exits,
  transitions table, avoid-list). https://www.ui-skills.com/skills/memex-lab/product-launch-video
- "remotion-beautiful-videos" skill (one family, 300–600 weights, pacing).
  https://skills.sh/norahe0304-art/remotion-video-skill/remotion-beautiful-videos
- Hackathon guidance (show it working early, product over code, credit the stack).
  https://tips.hackathon.com/article/creating-the-best-demo-video-for-a-hackathon-what-to-know
