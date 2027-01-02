# Benchmark results

Which models can actually build correct CAD parts with OpenFillet, measured by `openfillet bench`
(see [benchmark.md](benchmark.md)): every run starts from an empty or imported document, the model works
with the same tools as in the app, and the result passes only if every geometric check passes.

## Published results

**No results are published yet.** No benchmark run against real models has been made for this page, so
there are no pass rates to show. Numbers appear here only from real runs made with the workflow below;
the reference solutions and the recorded cassettes in CI test the harness, not a model, and are not results.

<!-- bench-results:start -->
_No published runs yet._
<!-- bench-results:end -->

## The task set

| Tier | Tasks | What it covers |
|---|---:|---|
| `basic` | 34 | one or two features each: primitives and booleans, sketch and pad, holes and patterns, fillets and chamfers on chosen edges, shells, revolve, loft and sweep, spreadsheet parameters, edits to an imported STEP, measurement questions, export, a follow-up turn |
| `advanced` | 19 | realistic multi-feature parts: an electronics enclosure with screw bosses and a lid lip, a flange with a bolt circle and raised face, a shaft with keyway and retaining-ring groove, a V-belt pulley, a ribbed bracket with counterbores, an involute spur gear, a bent sheet-metal bracket, a pin assembly with a clearance check, a part toleranced with ISO fits, a heatsink, a fully parametric flange (hole count driven by a parameter), two multi-change edits of imported STEP parts and a three-turn design change |
| `hidden-loads` | 3 | parts that have to hold: the stated load and others the request never names, solved with CalculiX (see [the tier](benchmark.md#the-hidden-loads-tier)) |

`openfillet bench --list --tier advanced` lists the advanced ones; each has a reference solution that passes its
checks in CI, so a failure is the model's. The advanced checks are strict: positions, counts and sizes
of every feature, volume to 0.1 %, planar faces at the right depth, separate regions in cross-sections,
tooth counts on three circles, gaps between assembled parts, parameters that really drive the model, and
toleranced diameters to ±0.001 mm.

## How to produce the table

You need FreeCAD (1.0 or later) and API keys for the models. Costs come from the built-in prices, or the
profile's `price_*` options (see [benchmark.md](benchmark.md#results)).

**First, a small trial**, to see what a full run would cost: six tasks of both tiers, with a spending limit.

```bash
python -m openfillet bench --profile anthropic=claude-haiku-5-5 --profile anthropic=claude-sonnet-5-5 \
  --profile anthropic=claude-opus-5-5 --task plate-4-holes --task edit-step-pocket --task param-plate \
  --task flange-bolt-circle --task multi-turn-redesign --task spur-gear \
  --budget 10 --allow-remote --out bench-results/trial
```

**Locally**

```bash
export ANTHROPIC_API_KEY=... OPENAI_API_KEY=... GEMINI_API_KEY=...   # whichever profiles you run

# 3 repeats per task: models are not deterministic
python -m openfillet bench --profile anthropic --profile openai --profile gemini \
  --repeat 3 --jobs 2 --out bench-results

# the table, by tier (or --by category / --by difficulty); several result folders are pooled
python -m openfillet bench --table bench-results
python -m openfillet bench --table bench-results --update docs/results.md   # replace the table above
```

Then replace the "No results are published yet" paragraph above with the date, the model versions and
the FreeCAD version of the run (the table's last line lists them), and commit `docs/results.md`.

**In GitHub Actions** (no local setup): add the keys as repository secrets `ANTHROPIC_API_KEY`,
`OPENAI_API_KEY` and `GEMINI_API_KEY` (and optionally `OPENFILLET_BENCH_CONFIG`, a settings file with your
own profiles and prices), then run **Actions → Benchmark → Run workflow**. Choose the profiles, the tier
(`all`, `basic` or `advanced`) and the repeats. The job summary shows the pass-rate table and the full
report; the `bench-results` artifact holds `table.md` (paste it between the markers above, or run
`--update` on the downloaded folder), `results.json`, `report.html` and every transcript and model.

## Reading the table

- **Pass rate**: runs where the model finished normally and every check passed, over all runs (repeats
  count separately). The **all** row pools the tiers.
- **Steps**: model calls per run (the agent's turns), **tokens**: input (including cached) / output per
  run, **cost** and **time**: per run.
- Rows marked *replayed cassettes* or *reference solutions* are harness checks, not model results; don't
  publish them as model scores.

OpenFillet can also produce submissions for the external [CADGenBench](cadgenbench.md) leaderboard.
