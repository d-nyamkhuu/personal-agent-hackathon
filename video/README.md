# CancelGuard — 2-minute demo video (Remotion)

**Watch:** [`cancelguard-demo.mp4`](cancelguard-demo.mp4) · 1280×720 · 30 fps (source is 1920×1080; render with SCALE=1 for full HD) · 2:00 · captions only

Built with [Remotion](https://remotion.dev). Style rules live in [DESIGN.md](DESIGN.md).

| Time | Scene |
| --- | --- |
| 0:00 | Hook — five real dark patterns from DarkCancelBench |
| 0:10 | Title |
| 0:15 | Real run — iMessage thread synced to Notte session replay (WorkSuite Pro, $45 approval, `WS-F4179121`) |
| 0:43 | Architecture + guardrails |
| 0:57 | DarkCancelBench — 50 sites, 4-gate verifier |
| 1:16 | Trace-driven loop v0 → v4 (per-site pass/fail grid) |
| 1:40 | Results — 98% trusted, held-out 24/25 |
| 1:52 | Outro |

All numbers come from `src/data/bench.json`, generated from `benchmark/results/*_summary.md`.

## Commands

```bash
npm install
npm run studio                      # preview / edit in Remotion Studio
SCALE=0.6666667 node scripts/render.mjs   # render frames -> out/frames (no compositor needed)
ffmpeg -framerate 30 -i out/frames/element-%04d.jpeg -c:v libx264 -crf 18 -pix_fmt yuv420p cancelguard-demo.mp4
```

Asset scripts (run from repo root): `video/scripts/capture_sites.py` (50 landing screenshots),
`video/scripts/build_bench_data.py` (benchmark data).
