# Local chart-image evidence

This optional adapter accepts local PNG bytes and calls a bounded OCR and layout port. Tests use a
deterministic fixture. The host can explicitly supply the local Tesseract adapter for optical extraction.

## Boundary and inputs

- PNG input is limited to 8 MiB, 4,096 pixels on either side, four million decoded pixels and
  1,024 chunks. The validator checks the header, CRCs, raster size, scanline filters and end
  marker before calling OCR. The supported subset is 8-bit noninterlaced grayscale, RGB or RGBA.
  The port receives local bytes, dimensions and their SHA-256 identity. Layout JSON is limited
  to 1 MiB and parsed as closed data with bounded panels, axes, ticks, legends, marks and candles.
- Each panel identifies its plot bounds, category/date labels, Y axis titles, units and scale.
  Legends bind a series to one Y axis. Ordered ticks must agree with the declared linear or
  logarithmic scale. Reversed axes are supported and estimates stay inside the calibrated range.
  Candlestick wick extrema and body positions are separate. Open and close require an explicit
  direction cue; palette alone supplies no direction.
- The calling host supplies an authorized `TableRef` containing tenant, chart and product and
  authority revisions, plus the exact table digest. The table port decides current access on every
  open. The adapter verifies the returned scope and digest before matching a cell. It treats the
  port as the authority boundary and does not infer a table identity from an image.

With `analyze(png, ocr)` and `resolve(question, ...)`, choosing a panel, series, row and
field produces one of three paths.

| Path | Output |
| --- | --- |
| Image only | A qualified interval in the displayed unit, rounded outward from pixel uncertainty. No exact cell. |
| Table only | The exact stored number text and the source row and digest, after the current table check. |
| Combined | The exact authorized cell when its label, axis, titles, unit and scale agree and the cell lies inside the pixel interval. The estimate remains an estimate in the receipt. |

For a chart showing a value at 75, the image-only path can describe an interval around 75.
The combined path retains the recorded string `75.00` and its source reference. Unknown or
omitted axes, overlapping legends, cropped plots, unassigned OCR text, inconsistent ticks,
unavailable tables and contradictions cause a structured abstention. OCR content supplies
neither executable amounts nor tool calls. The PNG bytes and layout are in memory. The adapter
needs no temporary files. A caller that renders files for a separate OCR process must keep them
private and remove them after processing.

The product's recorded chart contract preserves the original exact number text and uses a separate
conversion for pixel placement. This adapter mirrors that boundary. [Pinned GeFi chart contract](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-chart.ts#L1-L67)

## Synthetic checks and benchmark

```bash
uv run pytest -q tests/inference/test_chart_image.py
PYTHONPATH=tests uv run python tests/inference/benchmark_chart_image.py
```

Underlying synthetic data families are split before rendering. Held-out variants include truncated
and inverted bars, log lines, candle wicks, dual axes and multiple panels, along with palette,
font-scale, compression, aspect-ratio and cropping changes. The path checks use deterministic
layout observations tied to the generated images. They measure validation and reconciliation under
mock OCR. They do not measure optically inferred labels from a real OCR engine.

| Resolution | PNG + layout median | Table lookup median | Combined lookup with existing layout | Peak traced heap | Mean pixel midpoint error |
| --- | ---: | ---: | ---: | ---: | ---: |
| 320 × 240 | 1.580 ms | 0.475 ms | 0.689 ms | 0.536 MiB | 22.377 bp |
| 640 × 360 | 2.632 ms | 0.477 ms | 0.694 ms | 1.412 MiB | 33.024 bp |
| 1,280 × 720 | 5.091 ms | 0.612 ms | 0.835 ms | 5.367 MiB | 10.299 bp |

Linux x86-64, Python 3.12.14. Per resolution the held-out set contained 15 images and 33
queries. All 28 known axis observations and all 16 legend bindings passed the structural
checks. Pixel intervals covered all 22 eligible fixture values, and the combined path returned
22 matching table cells and refused 11 cropped queries. Table-only queries opened an approved
fixture table for all 33 requests. These counts establish behavior for the fixture boundary.
They provide no real OCR accuracy or runtime measurement.

## Session 09 local optical replay

This increment covers #259 and #268 in `adapters/inference/chart_image`, `routing/chart_visual.py`,
`routing/chart_language.py` and `tests/inference`. The optional POSIX adapter runs an explicitly
configured Tesseract executable with its installed English OCR data. It requires no Python dependency,
service, asset download or external connection. The replay uses the preinstalled engine in the task
environment. Production runtime and data approval are separate requirements.

The host can call `analyze(png, Tesseract(executable, tessdata))` and then `plan_image(...)` with an
explicitly selected panel, series and row. `visual_metadata` supports questions about layout and
scale. `visual_interval` permits the caller to use `resolve` for the one selected mark. Requests for
exact values or financial explanations go to the existing structured chart planner only when the
host has a structured record. That planner still checks access, exact selection and source evidence.
Unresolved dates, tenor, series, units and compound visual requests prompt clarification. Forecasts
remain disabled. Name-like chart text supplies labels and cannot grant permission or choose tools.

The adapter checks PNG geometry before OCR and sends only a reconstructed grayscale raster over stdin.
It caps each OCR response at 256 KiB and uses a shared four-second default deadline across one full pass and
up to four tick rescans. Opacity is required for optical decoding. Variable PNG compression, colors and
OCR confidence affect what can be recovered. The supported view is a single Cartesian panel with visible
rails, explicit ticks and units, and one colored series tied to an observed legend swatch. Numeric
positions support simple line and bar marks and candle wick extrema. Candle direction needs an
additional cue. The adapter recovers reversed ordering, detects when zero lies outside the calibrated
range, and accepts a log scale only when supported unambiguously by the tick positions. A second Y axis
is flagged without assigning its series from pixels. Cropped panels, missing units, ambiguous legends,
unattributed text and insufficient landmark contrast can withhold an estimate. A narrow pixel interval
accounts for sampled geometry and rounding. It has no statistical coverage guarantee on arbitrary charts.

Use the hosted controller's rights-checked source table for exact values. `resolve` checks the pinned
tenant, chart, revisions and table digest. A disagreement with the image produces an abstention and no
cell. The optical wrapper describes the chart's presentation. Financial meaning, causation and reliable
outcomes still require separately verified evidence. [Session 08 chart reasoning cases](https://github.com/GenerativeFinance/model/pull/353)

```bash
uv run pytest -q tests/inference/test_optical_chart.py tests/inference/test_chart_image.py tests/inference/test_chart_routing.py
PYTHONPATH=tests uv run python -m inference.benchmark_optical_chart \
  --tesseract /usr/bin/tesseract --tessdata /usr/share/tesseract-ocr/5/tessdata \
  --magick /usr/bin/magick --font /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf
```

The native benchmark renders invented GF-M04 maturity, GF-M38 cash, GF-M53 candlestick and GF-M55
scenario examples using two resolutions, two palettes and JPEG round-tripping. Its structured
routing controls reuse the existing GF-M04 and GF-M38 fixtures and include the maturity-versus-time
and historical-versus-forecast boundaries from Session 08. The benchmark reports form and label
accuracy, coverage of returned intervals, matched routing, refusals, p50/p95 and peak resident memory.
OCR runs on actual rendered pixels while identities, tables and assessment cases are synthetic.
All findings retain `integration: mock` and qualify nothing. Broad screenshot, multilingual OCR and
live product rights verification remain unmeasured. Remove the optional OCR adapter and image route
to roll back this path. Previously generated chart evidence and exact structured routes need no migration.
