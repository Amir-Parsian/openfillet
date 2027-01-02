# Design requirements and redesigning until they are met

Say what a part has to do once: what it carries, how much it may bend, what it may weigh and cost, how it is
made. OpenFillet keeps that with the project, checks all of it at once, thinks of load cases you did not
mention, and changes the part until it passes.

> This bracket holds a 10 kg shelf in my workshop, screwed to the wall at the back. Safety factor 2, at most
> 1 mm of sag, under 200 g, milled from aluminium. Write that down, think of loads I forgot, and change the
> thickness and the width until it passes.

Every number comes from the same engines as the single analyses: [Gmsh and CalculiX](fem.md) for stress,
deflection, buckling and vibration, FreeCAD for mass and size, and the [manufacturing](part-cost.md) checks and
cost estimate. They run on your computer, without a network. Without Gmsh and CalculiX the load cases are
listed as not checked, with how to install the programs; the rest is still checked.

## What is kept

| | |
|---|---|
| Load cases | loads and supports, as in [stress analysis](fem.md); each can have its own limits |
| Limits | smallest safety factor, largest deflection, smallest buckling factor, lowest natural frequency, mass, cost per part, size, volume and area |
| Process | 3D printing (FDM, SLA), CNC milling, sheet metal or injection moulding, with its rules (wall, tool diameter, overhang, draft, ...) |
| Use | what the part is for, in your words |

They are saved in the FreeCAD file, for one part per file. They are not part of FreeCAD's undo steps: undoing a
change of the part never changes what it has to meet. Without a safety factor from you, 2 is used and shown as an
assumption.

Face numbers move when a part changes, so each face is kept with what it looks like and where it sits, and is
found again before every check. If it can't be told for certain, the load case is not checked and says so.

## The check

The result is a table with a row for each requirement: what is needed, what was found, the margin, pass or
fail, and **whose** it is: yours, an assumption you accepted, or an assumption nobody confirmed. Your own
requirements and the assumed load cases get separate verdicts.

Below it stands what was **not** checked. That is always there: repeated loads, the screws and welds that hold
the part, heat and creep, and anything an engine could not answer. A requirement that could not be checked never
counts as met.

If the highest stress sits at an ideal clamp, the safety factor away from it is used, and the row gives both.
If it sits at a sharp inside corner, the row says that the number depends on the mesh.

After a change of the part or its requirements, the last check is marked out of date, and the copilot is told to
run it again.

## Load cases nobody mentioned

From the stated use and the loads you gave, OpenFillet proposes what else is likely:

| Case | What is assumed |
|---|---|
| From the side | 30 % of the load sideways, 50 % for what people lean on or a machine shakes, 100 % for a vehicle |
| Off centre | the load half way from the middle of its face to the edge |
| The other way round | 50 or 100 % of the load, reversed, with a buckling check |
| Overload | 1.5, 2 or 3 times the load, once; nothing may bend for good |
| Weak and thin | the overload on a weak batch (strength 90 %, plastics 85 %, prints 60 %), with the dimensions in the parameter spreadsheet at the thin end of ISO 2768-m |
| Dropped | 1 m, flat on one end, for what is carried around |

These are rules of thumb, not a standard. Each case says why it is likely and what it assumes. It stays **an
assumption**, and is called that everywhere, until you accept it. You can change or reject it; a rejected one is
not proposed again.

## Redesigning until it passes

Name the dimensions that are free to change, with the range each may have. OpenFillet then

1. checks the part as it is,
2. changes each dimension a little to see what follows from it,
3. works out the lightest part that should pass, builds and checks it, and corrects itself with the result,
4. switches on a rib or fillet you offered (a suppressed feature) when the dimensions are not enough,
5. checks the result again on a finer mesh.

It stops when everything passes, when nothing helps any more, or at a limit (20 trials, 20 minutes, or **Stop**).
You get the changes, the table, and a line for each trial. Each improvement it keeps is an undo step of its own.
If it does not get there, it keeps the closest design, says so, and says what is in the way.

It never passes by asking for less:

- The requirements are read once before the first trial, and the loop can't write them.
- A lower safety factor, a smaller load, a changed support or a removed requirement needs your word, whoever
  asks. What was relaxed, and when, stands in every later check.
- A trial that moves a load closer to its support, or makes the face under a pressure smaller, is thrown out:
  that makes the job easier, not the part stronger.

## In the app

The **Requirements** panel in the sidebar appears once there are any. It shows the limits and load cases with the
last result, and lets you change them, accept, change or reject the assumed cases, propose new ones and check
again, without a model or an API key. Redesigning is done by asking the copilot.

## Limits

- One part per file, and one solid. For bonded parts use
  [stress analysis of several parts](fem-assembly.md).
- The analyses are linear and elastic with ideal supports; see [their limits](fem.md#limits). The numbers are
  estimates, not a proof that the part is safe.
- The loop changes dimensions and switches on features that exist. It does not invent a new shape: for that, ask
  the copilot to model one, or use [topology optimisation](topology.md).
- The loop can't know which dimensions something else has to fit. Name only those that are free.
- Each trial runs every load case. With six assumed cases that is about nine analyses, a few seconds for a small
  part on a coarse mesh and much longer for a large one.

## Tools

They come with `load_tools`, group `requirements`.

| Tool | |
|---|---|
| `design_requirements` | `action` `show`, `set`, `propose`, `accept`, `reject` or `remove`; `from_user` on each case and `assumed` for limits say whose they are; `user_confirmed` is needed to accept, reject or ask for less |
| `check_requirements` | `mesh`, `assumed_cases`, `only` (ids of load cases) |
| `improve_design` | `parameters` (`name`, `min`, `max`, `step`), `switch_on`, `lighten`, `assumed_cases`, `mesh`, `max_trials`, `time_limit_min` |

## In the code

- `openfillet/tools/requirements.py`: the store, what counts as weakening, finding faces again, the proposals, the
  table. Plain Python.
- `openfillet/tools/requirements_check.py`: runs the engines for each requirement.
- `openfillet/tools/requirements_tools.py`: `design_requirements` and `check_requirements`.
- `openfillet/tools/redesign.py`: the loop, plain Python, tested on a beam worked out by hand;
  `redesign_tools.py` runs it on the model (`improve_design`).
- `openfillet/web/static/requirements.js`: the panel.
- `openfillet/bench/load_checks.py`: the [hidden load cases](benchmark.md#the-hidden-loads-tier) of the benchmark.
