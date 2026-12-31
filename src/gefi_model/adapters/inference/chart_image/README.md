# Local chart-image evidence

This optional adapter accepts local PNG bytes and calls an injected bounded OCR/layout port.
The supplied port is a deterministic fixture. The text inference interface, tool registry and
live route catalogue are unchanged.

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

Real OCR, rights-adapter and structured chart integration need separate review and test evidence.
Consider a vision dependency only if approved screenshot-only cases demonstrate a measurable
benefit over the structured baseline and justify the added resource and isolation budget. Revert
this additive package to remove the optional adapter without changing routing or persisted charts.
