# Benchmark: which models can actually do CAD

`openfillet bench` runs a set of CAD tasks against one or more model profiles, headless, and checks the
resulting geometry: number of solids, validity, bounding box, volume, holes, PartDesign use, spreadsheet
parameters that really drive the model, exported files and numeric answers. It writes a comparison report
(pass rate, steps, tool calls and errors, `run_python` use, tokens, time and, if you give prices, cost).

Use it to compare models before you pick one, and to catch regressions after changing the system prompt
(`openfillet/agent/prompts.py`) or a tool's description.

## Run it

The tasks come with the package, so the installed command runs them:

```bash
openfillet bench --profile anthropic --profile openai --repeat 3 --out bench-results
```

`python -m openfillet bench ...` from a clone of this repository does the same. The benchmark needs FreeCAD, like `chat`:
when the Python it starts in cannot import FreeCAD, it runs itself again inside the FreeCAD the desktop
app uses (`--freecad PATH` or `$OPENFILLET_FREECAD` pick another), with the app's settings file, so the
model profiles and keys you set up in the app are the ones benchmarked (`--config FILE` names another).

Profiles come from the settings file (see `openfillet profiles`); preset ids such as `anthropic`, `openai`
and `gemini` work as names. `NAME=MODEL` benchmarks a profile with another model, for example
`--profile anthropic=claude-haiku-5-5`. Without `--profile` the active profile is used.

| Option | |
|---|---|
| `--tasks DIR` | tasks folder or one task file (default `openfillet/bench/suite/tasks`) |
| `--task ID`, `--category C` | only these tasks; wildcards like `--task 'param-*'` work (repeatable) |
| `--tier T` | only this tier: `basic` or `advanced` (repeatable) |
| `--repeat N` | runs per task and profile; models are not deterministic, so use 3 or more for comparisons |
| `--out DIR` | results folder (default `bench-results`) |
| `--timeout S` | time limit per run (default: the task's `timeout`, else 600 s) |
| `--max-steps N` | model calls per turn (default: the task's `max_steps`, else 40) |
| `--python allow\|deny\|off` | `run_python`: auto-approve (default), decline every call, or don't offer the tool |
| `--jobs N` | runs in parallel, each in its own process |
| `--budget USD` | spending limit for all runs together, estimated from the model's prices. At the limit the benchmark stops; runs it cut short or never started are listed as unfinished and not counted as failures. Only the model call under way can go past it (one per parallel run) |
| `--estimate` | print what the benchmark would cost and stop: no model, key or FreeCAD needed; `--from DIR...` uses the costs measured in a trial (see [What it will cost](#what-it-will-cost)) |
| `--record DIR` / `--replay DIR` | store provider exchanges as cassettes / replay them without API keys |
| `--solutions` | run the reference solutions instead of a model (checks the checks) |
| `--check FILE` | check a FreeCAD document you made against the one task named with `--task`, instead of running a model (see [Checking a file you made](#checking-a-file-you-made)); `--answer TEXT` gives the copilot's final answer |
| `--min-pass-rate R` | exit with status 1 if the overall pass rate is below `R` (0 to 1) |
| `--list` | validate and list the tasks (no FreeCAD needed) |
| `--table DIR...` | print a Markdown pass-rate table by model and tier from result folders (no FreeCAD needed); `--by category` or `--by difficulty`, `--table-out FILE`, `--update FILE` (see [Publishing results](#publishing-results)) |
| `--cadgenbench DIR` | run the CADGenBench samples in `DIR` and package a submission (see [cadgenbench.md](cadgenbench.md)) |
| `--in-process` | no worker processes (for debugging; time limits then only apply between model steps) |

Each run gets a fresh document and a fresh agent built with `create_agent()`, with the same tools and
system prompt as the panel, the CLI and the web app, plus a short note that the run is headless, that
relative file paths stay in the run's folder and that nobody answers questions. `manage_document` is not
offered, so the model works on the one document. Your custom instructions and disabled tools from the
settings are not applied, so results stay comparable.

By default every run executes in its own worker process. A crash, a hung tool call or a model that runs
past the time limit is recorded for that run (`crashed`, `timeout`) and the benchmark continues. After the
time limit the run is cancelled; if a tool call still does not return, the worker is killed 3 minutes later.
Ctrl+C stops the benchmark, also its parallel runs, and still writes the report for the runs that finished.

When the model's service fails (no credit, a wrong key, rate limits that don't pass, an outage), the run says
nothing about the model: it is listed as unfinished and not counted. After a refusal, or three failures in a row, that
profile gets no more runs. Anthropic's fallback to another model is off in benchmarks, so a result is always the
named model's. A report or table with unfinished runs says so.

## What it will cost

```bash
python -m openfillet bench --estimate --profile anthropic --repeat 3                       # before any run
python -m openfillet bench --estimate --from bench-results/trial --profile anthropic --repeat 3   # from a trial
```

The first form counts the instructions and tools every request carries (about 26,000 tokens) and uses the built-in
prices, but how many calls a model needs and how much it writes are **guesses**: it gives a low, an expected and a high
number, which are far apart. The second form multiplies what the trial's runs really cost, per model and tier. Neither
calls a model. What limits the spending is `--budget`: all runs share it, also parallel ones, each call is added before
the next one starts, and if the spending can't be recorded the benchmark stops. A reply that is cut off in the middle
is not counted, since the service doesn't say what it cost; set a limit with the provider too.

## Results

```
bench-results/
  results.json            every run: checks, status, steps, tool calls, tokens, time, cost
  report.md, report.html  summary per profile, pass rate per category, per-task table, failures
  runs/<profile>/<task>-<n>/
    transcript.md, transcript.json   the conversation (transcript.json loads with chat --resume)
    model.FCStd                      the final document
    measured.json                    what the checks saw
    files/                           files the model exported
    result.json, worker.log
```

A run **passes** when the model finished normally (status `done`) and every check passed. Other statuses are
`max_steps`, `timeout`, `refusal`, `error` (provider or harness error) and `crashed` (the worker process
died). The failures section of the report links each failed run to its transcript and model.

Costs are estimated from the built-in price table (`openfillet/llm/pricing.py`, see [cost.md](cost.md)).
For a model that is not in it, or to use other prices, set them in the profile's `options`, in dollars per
million tokens:

```json
"options": {"price_in_per_mtok": 3.0, "price_out_per_mtok": 15.0,
            "price_cached_per_mtok": 0.3, "price_cache_write_per_mtok": 3.75}
```

Cache prices you leave out fall back to the input price. Each call is priced on its own, with the higher prices some
models have for long prompts. `results.json` records the prices used.

## Tasks

A task is one JSON file in `openfillet/bench/suite/tasks/`, named after its id:

```json
{
  "id": "plate-4-holes",
  "category": "holes",
  "start": null,
  "turns": ["Make a 80 x 50 x 6 mm plate with four 5 mm through holes 8 mm from each corner."],
  "checks": [
    {"type": "solids", "equals": 1},
    {"type": "valid"},
    {"type": "bbox", "size": [80, 50, 6], "tol": 0.01},
    {"type": "volume", "value": 23528.76, "rel": 0.001},
    {"type": "cyl_faces", "radius": 2.5, "count": 4, "through": true},
    {"type": "python", "label": "holes 8 mm from the corners", "function": "hole_positions",
     "args": {"radius": 2.5, "positions": [[8, 8], [72, 8], [8, 42], [72, 42]]}}
  ]
}
```

| Key | |
|---|---|
| `id` | lowercase letters, digits, `-` and `_`; the file name without `.json` |
| `category` | groups tasks in the report |
| `turns` | the user's messages, sent one after the other (a second turn is a scripted follow-up) |
| `start` | `null`, or a file in `openfillet/bench/suite/fixtures/` (STEP, IGES, BREP, STL, FCStd) imported before the first turn |
| `checks` | what must hold at the end |
| `description`, `timeout`, `max_steps` | optional: a note for people, seconds per run, model calls per turn |
| `tier`, `difficulty` | optional: `basic` (the default) or `advanced`; 1 (easy), 2 (medium) or 3 (hard). Reports split pass rates by tier |
| `images` | optional: image files in `openfillet/bench/suite/fixtures/` sent with the first turn (a drawing, a sketch photo) |
| `export` | optional: a file name such as `output.step`; after the run the harness writes the result there (in the run's `files/`), as a user's download would be |

The **basic** tier (34 tasks) covers primitives and booleans, sketch and pad, holes, patterns, fillets and
chamfers on specific edges, shells, revolve, loft and sweep, parametric models (spreadsheets and
expressions), edits to an imported STEP file, measurement questions, export and two two-turn tasks. One of
those, `plate-widen`, is [the plate test](plate-test.md): a parametric plate is widened in the second
turn, and its holes must keep their distance from the edges.

The **advanced** tier (19 tasks) is realistic parts with several features each, checked feature by
feature: an electronics enclosure with screw bosses and a lid lip, a pipe flange with a bolt circle and
raised face, a stepped shaft with keyway and retaining-ring groove, a V-belt pulley, a ribbed angle bracket
with counterbored holes, an involute spur gear, a bent sheet-metal bracket, a finned heatsink, a pin
assembly with a clearance check and a reported clearance, a block toleranced with ISO fits (modelled at
mid-tolerance, checked to ±0.001 mm), a fully parametric flange whose hole count follows a parameter, two
multi-change edits of imported STEP parts, a three-turn design change, a plate fastened to a base with ISO
4762 screws, a shaft with a cosmetic M10 thread and a cross hole, an engraved part number, a U-shaped
sheet-metal bracket with its flat pattern exported as DXF (developed length checked), and a meshing spur gear
pair. `openfillet bench --list` shows
the tasks with their tiers.

### What is measured

The *result* is what a user would download: the visible top-level solids of the document (as `export_file`
chooses them), with their global placement. Leaving the original box visible next to the cut result is
therefore two solids. The bounding box is the exact one (not FreeCAD's padded `BoundBox`).

### Check types

| Type | Passes when | Keys |
|---|---|---|
| `solids` | the result has that many solids | `equals`, `min`, `max` |
| `valid` | the result is a valid closed solid: B-rep valid, `check(True)` clean, no open shells, no feature in error | |
| `bbox` | the bounding box matches within `tol` mm (default 0.01) | `size`, `min`, `max`, `center`, `tol`, `any_orientation` (compare sorted sizes) |
| `volume`, `area` | within `rel` (relative, default 0.001) or `tol` (absolute) | `value`, `rel`, `tol` |
| `cyl_faces` | that many cylinders of `radius` (± `tol`) | `radius`, `count`/`min`/`max`, `through`, `hole`, `axis` (`"x"`, `"y"`, `"z"`), `tol` |
| `uses_partdesign` | every result object is a PartDesign Body | `features`: feature types that must be in it, e.g. `["Pad", "Pocket"]` |
| `parameter` | a spreadsheet alias exists (`name`, or one of a list; case and `_` ignored), optionally with `value` | `name`, `value`, `tol` |
| `expression_drives` | after setting the alias to `value` and recomputing, the nested `checks` pass (the value is restored afterwards) | `parameter`, `value`, `checks` |
| `file_exported` | a file at `path` (relative to the run's folder) and/or of `format` was written and can be read; nested `checks` run on its content | `path`, `format`, `checks` |
| `answer_number` | the final answer contains the number (or one of a list) within `rel` (default 0.01) or `tol` | `value`, `rel`, `tol` |
| `python` | a function in `openfillet/bench/suite/checks.py` returns true | `function`, `args` |

Every check also takes an optional `label` for the report. Nested `checks` may use `solids`, `valid`,
`bbox`, `volume`, `area` and `cyl_faces`. Inside `expression_drives` they may also be `python` checks,
which then run on the changed model: `plate-widen` uses `hole_positions` that way, to see that the holes
moved with the edge.

Cylinders on the same axis with the same radius count once, so a hole made of two half faces is one hole.
`hole` means concave (the material is outside, as in a drilled hole); `through` means a hole open at both
ends, so blind holes and counterbores are not through. Convex cylinders (bosses, fillets on outside edges)
have `hole: false`.

### Custom checks

`openfillet/bench/suite/checks.py` holds functions for anything else. Each is called inside FreeCAD as
`function(env, **args)`, where `env` has `App`, `doc`, `objects` (the result objects), `shape` (their
combined shape), `text` (the final answer), `workdir` (the run's folder) and `description` (what the
other checks see). Return `True`/`False` or `(ok, "detail")`. The file is parsed (not imported) when tasks
are loaded, so import FreeCAD modules inside the functions. Available now: `hole_positions`,
`planar_face`, `surface_count`, `distance_between_holes`, `bolt_circle` (count, pitch circle, equal spacing
and start angle of a hole pattern), `ring_crossings` (separate pieces of material on a circle: gear teeth,
spokes), `section_faces` (separate regions and their area in a horizontal cut: fins, ribs, walls),
`clearance` (solids don't overlap; smallest gap between them in a range), `parts_at` (one part of a given
volume at each position, spanning a height: screws in their holes), `thread_record` (a thread recorded by
the `thread` tool), `engraved` (depth, height and centre of an engraving), `flat_pattern_dxf` (size and
holes of an exported flat pattern), `gear_pair` (teeth of two gears and their centre distance) and
`points_inside` (points in the material or in a hole).

### Reference solutions

Every task has a reference solution, `openfillet/bench/suite/solutions/<id>.py`: plain FreeCAD Python run in the same fresh
document (with the fixture already imported). It can use `App`/`FreeCAD`, `Part`, `Sketcher`, `math`, `doc`
(the document), `workdir` (where exports go) and `fixture`; for questions it sets `answer` to the final text.
The suite ships inside the package, where `pyflakes openfillet` lints it, so the solutions import what
they use (`import FreeCAD as App`, `doc = App.ActiveDocument`, `workdir = globals()["workdir"]`).
Tasks about the copilot's catalogue features (standard parts and fasteners, text, sheet metal, threads)
are solved with the same tools a model calls, through `openfillet.bench.solution_tools.tools()`, so the
reference is the geometry those tools make. `openfillet bench --solutions` runs them, and a test runs all of them on every CI build, so a model is never
failed by a broken check.

### Adding a task

1. Write `openfillet/bench/suite/tasks/<id>.json`. Make the request unambiguous where the checks are strict (state axes
   and positions), or loosen the check (`any_orientation`, wider `tol`).
2. If it edits or measures an existing part, add the fixture to `openfillet/bench/suite/fixtures/` (the STEP fixtures are
   made by `openfillet/bench/suite/fixtures/make_fixtures.py`).
3. Write `openfillet/bench/suite/solutions/<id>.py` and check it: `openfillet bench --solutions --task <id>`.
4. Run it against a model or two and read the transcripts of the failures: is the model wrong, or the
   task?
5. `python -m pytest tests` checks the task file; `python -m pytest tests/freecad` runs every solution.

## Checking a file you made

`--check` measures a FreeCAD document against one task's checks, without a model:

```bash
openfillet bench --task plate-widen --check plate.FCStd
openfillet bench --task plate-widen --check plate.FCStd --answer "The holes are now 80 mm apart."
```

It prints one line per check (`pass`, `FAIL` with what was found, or `skip`) and a last line to paste into
a report, and exits with status 0 when every check that ran passed, otherwise 1. The file is opened,
measured and closed: it is never saved, and a parameter that an `expression_drives` check changes is put
back. Checks on the copilot's answer (`answer_number`) are skipped unless you give the answer with
`--answer`; checks on exported files (`file_exported`) are always skipped, because they need a run's
folder. The file must be a FreeCAD document, since the checks read its feature tree and parameters.

## Publishing results

`--table` turns one or more results folders into a Markdown table by model and tier (pass rate, passed /
runs, tasks, mean model calls, tokens, cost and time per run), with a line naming the runs it comes from.
Runs of the same profile are pooled across folders; replayed cassettes and reference solutions are
marked, since they are not model results.

```bash
python -m openfillet bench --table bench-results                       # print it
python -m openfillet bench --table run1 run2 --by category             # pool two runs, rows by category
python -m openfillet bench --table bench-results --update docs/results.md   # replace the published table
```

`--update` replaces the text between `<!-- bench-results:start -->` and `<!-- bench-results:end -->`.
[results.md](results.md) is the published page, and describes the whole workflow, including the
Benchmark workflow in GitHub Actions, which writes `table.md` to its artifact and job summary.

## Record and replay

`--record DIR` stores every provider HTTP exchange of each run as a cassette,
`DIR/<profile>/<task>-<n>.json`. `--replay DIR` runs those tasks again, serving the recorded responses in
place of the model: no network, no API key and no settings file are needed, because the cassette holds the
profile (without its key). The tools, FreeCAD, the measuring and the checks run for real, so a replay tests
everything except the model.

Cassettes never contain request headers (where API keys travel), the profile's key or extra headers, or
credentials in URLs. Request bodies are not stored either; replay serves responses in order and only checks
that each request goes to the same URL with the same number of messages. If the conversation goes
differently (for example because a tool now returns an error), the run fails with a clear message.

The normal CI build replays `bench/cassettes` on FreeCAD 1.0 and the latest release. The cassettes there
come from `tests/scripted_model.py`, a scripted stand-in model, so the replay needs no key. To replace them
with real recordings:

```bash
python -m openfillet bench --profile anthropic --task box-basic --task plate-4-holes --task param-plate \
  --record bench/cassettes --out /tmp/bench-record --allow-remote
```

Live and recording runs send the tasks to the profiles' model services, so OpenFillet needs your
permission for each service that is not on this computer: add `--allow-remote` (this run only) or allow
it once with `openfillet consent --grant PROFILE` (see [Addon Index](addon-index.md#headless-use)).

## CI

- `.github/workflows/ci.yml` (pull requests into main, nightly, by hand): unit tests for tasks, checks, reports, cassettes and the runner;
  on FreeCAD, every reference solution, a scripted record and replay, and a replay of `bench/cassettes` with
  `--min-pass-rate 1`.
- `.github/workflows/bench.yml` (started by hand): runs real models with the repository secrets
  `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `GEMINI_API_KEY`, adds the report to the job summary and uploads
  the results folder. Inputs: profiles, tier, tasks, the spending limit (`budget`, $10 unless changed), repeats, whether
  to record cassettes and the FreeCAD version. It stops at once when the repository has no key, puts the
  estimate in the summary, and ends after 5.5 hours with the runs that finished. It also writes the pass-rate table (`table.md`, and by category and difficulty) to the artifact
  and the job summary.
  An optional secret `OPENFILLET_BENCH_CONFIG` holds a complete settings file, for your own profiles and
  prices.
