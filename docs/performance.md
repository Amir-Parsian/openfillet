# Large and slow models

What to expect from OpenFillet with assemblies of many parts and with parts that take long to compute,
measured, and how to measure it again.

## The practical limit

- **A few hundred parts work well**, if few of them have joints. With 200 parts, a change of a dimension
  shows after about 0.7 seconds and the 3D view turns smoothly.
- **1,000 parts are usable, with waiting**: the first opening takes 13 seconds, a change 4 seconds, an undo
  11 seconds.
- **Joints limit an assembly earlier than parts do.** FreeCAD solves all joints of an assembly together
  after every change, and the time grows steeply with their number. With Fixed joints to one plate, one
  solve took 0.16 seconds with 40 joints, 0.9 with 60 and 2 with 78. Beyond 70, adding certain parts made a
  single solve take 20 to 80 seconds, on FreeCAD 26.3 and 1.0 alike. So **plan for up to about 60 joints in
  one assembly**. The solver is FreeCAD's, and OpenFillet does not make it faster. A solve cannot be
  stopped. Put parts that do not move against each other into sub-assemblies, or position them without
  joints.
- **A part with a long feature tree takes as long as FreeCAD needs** to compute the features after the one
  that changed. OpenFillet does not make that faster either, but it stays usable meanwhile (below).

OpenFillet is not made for assemblies of many thousands of parts (a car, an aircraft). It always loads
everything: there is no lightweight loading of parts.

## Measurements

FreeCAD 26.3, on a 4-core cloud computer without a graphics card, before and after the changes for large
models. The assemblies are hidden sources shown by links, as `add_part` makes them: a fifth of
the parts are different, the rest are four kinds of screws, nuts, washers and pins. They have no joints. The
same measurement varies by 10 to 30% from run to run.

| | 50 parts | 200 parts | 1,000 parts |
|---|---|---|---|
| Open the first time | 1.3 → **0.5 s** | 4.9 → **2.1 s** | 29 → **13 s** |
| Data of the 3D view, compressed | 0.34 → **0.11 MB** | 1.4 → **0.4 MB** | 6.8 → **1.9 MB** |
| ... worked out in | 0.55 → **0.04 s** | 1.9 → **0.13 s** | 12.6 → **0.8 s** |
| Change one dimension, until the page shows it | 1.4 → **0.2 s** | 5.9 → **0.7 s** | 34 → **3.9 s** |
| ... of it: saving the version with its picture | 0.9 → **0.14 s** | 3.5 → **0.6 s** | 22 → **2.6 s** |
| Undo, with the new 3D view | 1.4 → **0.4 s** | 4.8 → **1.7 s** | 28 → **11 s** |
| Open the page of a project that is open | 1.1 → **0.7 s** | 2.7 → **0.8 s** | 13 → **1.6 s** |
| Memory of the page (JavaScript) | 13 → **8 MB** | 16 → **12 MB** | 162 → **29 MB** |
| Memory of the engine for the model | 42 → 63 MB | 141 → **93 MB** | 465 → **267 MB** |

Turning the view did not change: the page prepares a frame of 1,000 parts in about 5 ms, and the graphics card
does the rest. (Without one, as on the measuring computer, a frame takes 0.19 seconds at 1,000 parts and 0.07
at 200.)

With a Fixed joint on every part, a change in an assembly of 50 parts shows after 0.4 seconds instead of 2.2.

One part with 25 cuts one after the other:

| | Before | After |
|---|---|---|
| Change the first feature, until the page shows it | 1.8 s | 2.2 s (the same within the variation) |
| Longest time without an answer from the app meanwhile | 1.3 s | **0.2 s** |

FreeCAD 1.0 gains as much: with 200 parts, a change is saved after 0.6 seconds instead of 4.8, and its 3D view
is ready after 0.05 seconds instead of 2.2.

## While FreeCAD computes

When something takes longer than half a second, a line at the foot of the 3D view says what is computed
("Computing Pad003 · 12 of 25"), and **Stop** takes the change back: the model is as it was before, and no
version is made. Stop works for the copilot's changes, the toolbar's commands and edits in the Properties panel.

- Stop takes effect **after the feature that is being computed**. FreeCAD cannot be interrupted safely inside
  one, so a single very slow feature (a fillet of hundreds of edges, a fused lattice) still has to finish, and
  the app does not answer while it runs.
- Opening a project, undo and the analysis tools' own steps are shown but cannot be stopped this way.

### FreeCAD's background recompute

FreeCAD 26.3 can recompute a document in a background thread. OpenFillet does not use it, because it cannot:
in 26.3.0 it is off by default, only the **Refresh** command of FreeCAD's own window uses it, and Python has
no call for it. With its preference switched on, `doc.recompute()` from Python still ran on the calling thread
and returned when it was done (tried with 26.3.0). FreeCAD 1.0 does not have it. OpenFillet recomputes feature
by feature instead, which works the same on both.

## What makes it fast

- **A part that is used several times is meshed and sent once.** The page gets its triangles once and a
  position per copy, and keeps one set of buffers for all of them.
- **Only what changed is sent.** The page says which state it shows, and gets the triangles it lacks.
- **Only what changed is meshed and measured**, for the 3D view, the version history and its pictures.

What was measured and left out: drawing copies with WebGL instancing (the draw calls take 5 ms of a frame at
1,000 parts) and coarser triangles for small parts (they have about 12 segments per circle already).

## Measure it yourself

```bash
python tools/perf/large_models.py                       # 50, 200 and 1,000 parts and the slow part
python tools/perf/large_models.py --sizes 100 --slow 0 --joints
```

Run it with a Python that can import FreeCAD; the page's figures also need Node with Playwright, or leave them
out with `--no-browser`. It makes its models itself, in a temporary folder, and is not part of the tests.

How it works inside: [architecture.md](architecture.md#large-models).
