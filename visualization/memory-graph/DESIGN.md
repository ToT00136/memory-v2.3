# Memory graph panel redesign: starry galaxy

Scope: `visualization/memory-graph/`. The `/memory/graph` JSON contract, `graph-model.js` normalize/view semantics, `data.js`, and the two Python reference files are unchanged.

## Palette

| Role | Value |
| --- | --- |
| Space | `#000000`, `#050809`, `#0B0F10` |
| Petronas teal | `#00A19C`, deep `#00605d`, bright `#2fe3d8`, pale `#8ff1ea` |
| Silver | `#C0C6CC`, highlight `#E5E8EB`, low `#8c979e` |
| Semantic accents (minimal) | alert `#e3685e` (correction, tombstone, revoked), warn `#e3b866` (scenario notes, off-graph hints) |

No other hues are used.

## Canvas (app.js)

- **Space**: black fill, a faint tilted teal/silver milky-way band, and three seeded star layers (120/70/34 stars). Each layer shifts with camera azimuth, polar angle and pan at a different rate, which gives the parallax. Stars twinkle slowly.
- **Nodes as stars**: a radial-gradient halo drawn with additive blending, plus a core and a white centre. Brightness and memory-node size follow `confidence` (default 0.7 when absent). Query, source, topic, growth and channel nodes use fixed palette tints.
- **Dim and extinguished**: superseded, retired, faded, deleted, revoked and tombstone nodes get a small halo, low brightness and no white core.
- **Edges**: faint thin filaments. Retrieval, injected and adopted-association edges are brighter, with a dashed glowing pulse that travels along the edge. Rejected edges (`accepted === false`) are dimmer and do not animate.
- **Rings**: raw-association (silver, dashed), adopted (bright teal) and injected (white) rings are kept, so trace roles stay readable.
- **Loop**: `requestAnimationFrame`, throttled to about 30 fps, paused while the tab is hidden. Interactions still repaint immediately. The canvas keeps `devicePixelRatio` scaling.
- **Reduced motion**: with `prefers-reduced-motion: reduce` the loop never starts, stars are static and flow dashes do not move. Existing on-demand repaints still work.

## Panels (styles.css)

- Each `.panel` is a stack of colour slabs: a glassy gradient face (teal to black, with backdrop blur), plus two hard offset shadows behind it, one teal and one silver, giving a layered-slab depth. The filter panel swaps the slab order so the three panels do not look identical.
- The top bar has a teal-to-black gradient and a teal/silver hairline. Buttons, pills and the node index use translucent silver or teal slabs.
- Text is `#E5E8EB` on near-black; the dimmest metadata text is `#8c979e`. `prefers-contrast: more` raises line and text contrast further.
- The existing responsive breakpoints (1040px and 680px) are kept, with extra padding so the offset slabs are not clipped.
- Focus rings use bright teal.

## Kept unchanged

All element ids, data attributes, class hooks, canvas `dataset` values (`azimuth`, `polar`, `distance`, `zoom`, `target`, `visibleNodeCount`), scenarios and states, trace and step display, overlap picker, keyboard controls, and the live/stale/demo/file fallback in `app.js`. `index.html` is untouched, so the CSP (`script-src 'self'; style-src 'self'`) still holds: no CDNs, fonts, network assets or inline scripts or styles.

## Changed files

- `visualization/memory-graph/styles.css` (rewritten)
- `visualization/memory-graph/app.js` (palette, starfield, glow, filaments, animation loop)
- `DESIGN.md` (new)

## Verification status

`node --check` was not run because the command was declined, and the page was not opened in a browser. Syntax, visual result and frame rate are therefore unverified. Run `python3 -m services.MemoryGraphService --root platform` (live) or open `index.html` (demo data) to check.

## 3D pass & verification

Reviewed `git diff HEAD~2`: no undefined variables or canvas state leaks found. Fixed cluster grouping to use `topicKey`, competing focus/reset tweens, live reduced-motion and ambient-loop handling, container resize, and DPR-only changes.

`node --check` passed for `app.js`, `graph-model.js`, and `data.js`. All 23 deterministic Node VM checks passed with a stub DOM/canvas, including a normalized 2,000-node/4,000-edge graph, canvas state, cached glow sprites, animation lifecycle, resize, and repeated DPR changes. Glow gradients are reused after the first paint. Chromium launch was blocked by the sandbox, so visual output and browser frame rate remain unverified. These results supersede the initial verification status above.
