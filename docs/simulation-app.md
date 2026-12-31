# Simulation in the app

In the web and desktop app a simulation is more than the numbers in the chat:

- a [dynamics run](dynamics.md) (`simulate_dynamics`) can be **played in the 3D view** with a
  [timeline](#the-timeline), and its time series drawn in a [chart](#the-chart);
- every run of an analysis (stress of one part or several, vibration, heat, flow) and every dynamics
  run is kept as a [study](#simulations-the-saved-studies) in the model's file, listed in the sidebar,
  and can be run again after a change with old and new numbers side by side.

Nothing here needs a model service or an API key: the timeline, the chart and the list's buttons work on
what is already in the project. The copilot has the same list as the tool `simulation_studies`.

## The timeline

After the copilot has simulated an assembly, a bar appears under the 3D view:

| Control | What it does |
| --- | --- |
| **▶ / ❚❚** | Play and pause. At the end, Play starts from the beginning. |
| The bar | Drag to move through the run; clicking a place goes there. Arrow keys step, Home and End jump. |
| Marks on the bar | The run's events: a joint reached its stop, two parts first touched, everything came to rest. Point at a mark for the text; click it to go there. Events close together share a mark. |
| `0.42 / 2.00 s` | The time shown and the length of the run. |
| **1×, 0.5×, 0.25×, 0.1×** | Playback speed. 1× is the speed it happened at. |
| **Loop** | Start again at the end instead of stopping. |
| **Chart** | Show or hide the chart. |
| **✕** | Close the timeline. Every part goes back to where the model has it. |

While the timeline is open the 3D view shows the moving parts where the simulation had them at that time.
Between two recorded samples a part's position is interpolated in a straight line and its rotation evenly
(quaternion slerp), so slow playback is smooth.

**The model is not changed.** Playing only moves what is drawn. Downloads, measurements by the copilot
and the next message all see the assembly as it is in the document.

You can go on working while a run is shown:

- **Orbit, zoom, fit, section plane** work as usual; the section plane cuts the parts where they are shown.
- **Selecting** a face, an edge or a part picks it where it is shown. What is sent to the copilot is the
  face of the part in the model, as always.
- **Hiding** parts (the eye in the design tree, **Objects ▾**) and the design tree work as usual.
- **Measure** shows the model where the document has it while it is on, because measurements are of the
  model; the timeline pauses and says so. Turn Measure off to see the motion again.

Keyboard: with the focus on the timeline, **Space** plays and pauses. Space typed in the message box is a
space, and on a button it presses that button.

A new run replaces the one before and opens its timeline. The playback goes away when the assembly
changes (a part moved or changed, a joint, a material), because it would no longer be a run of this
model; the app says so, and the study is marked *stale* in the list, where **Show** or **Rerun** brings a
current run back.

The timeline and [hands-on mode](hands-on.md) both move the parts in the 3D view, so one of them is on at
a time: opening a timeline leaves hands-on mode, and starting hands-on mode closes the timeline.

## The chart

Under the timeline, the run's quantities over time:

- **What can be charted** is what the run recorded, the columns of its CSV: joint positions and speeds,
  the force each joint carried, motor torque or force and the motor's power, spring, stop and friction
  torques, part positions and speeds, contact forces, and kinetic, potential and total energy.
- **Choosing.** The chart starts with the positions of the first joints and what their motors deliver
  (for parts without joints, where the first part is). **Add a quantity…** lists the rest in groups
  (positions, speeds, forces and torques, power, energy); **✕** on a quantity removes it. Up to four are
  drawn at once.
- **Scales.** Quantities with the same unit share a scale, so two angles can be compared. The first unit
  has its scale on the left, the second on the right; a third and fourth unit are scaled to fill the
  height without numbers of their own (their values at the cursor are in the legend).
- **Cursor.** A vertical line follows the timeline, and the legend shows each quantity's value there.
  Drag in the chart to move through the run; the 3D view follows.
- **Events** are dotted vertical lines.
- **Download CSV** gives every sample of every quantity, the same file as the tool's `csv` argument.

Forces and torques are averages over the time since the previous sample, as in the tool's own series
(see [What comes back](dynamics.md#what-comes-back)).

## Simulations: the saved studies

Each successful run of an analysis is kept as a **study**: `analyze_stress` (static, modal, buckling),
`analyze_vibration`, `analyze_heat`, `analyze_assembly_stress`, `analyze_flow` and `simulate_dynamics`.
A study is the tool, its arguments, the result's summary and a few key numbers, and when it ran. The
studies are stored in the model's FreeCAD file, so they are there after a restart, in every downloaded
`.FCStd`, and in each [version](history.md) of the model. `optimize_topology` is not a study: it makes a
new shape, which is in the model itself.

Running the same analysis again with the same setup updates its study instead of adding one. A different
setup (another load, another analysis type, another part) is a new study. Arguments that only say what to
write (the path of a picture, GIF or CSV, the camera, the number of frames or reported rows) are not part of
the setup, so a rerun does not write those files again. At most 40 studies are kept; the oldest go first.

The sidebar shows them under **Simulations**, the one run last first:

| | |
| --- | --- |
| **Show** | Brings the result back into the 3D view: the colours on the part, or the timeline of the run. Studies whose result is numbers and a picture only (a stress analysis of several parts) have no Show. |
| **Rerun** | Runs it again with its stored setup and shows what changed: *safety factor 2.1 → 1.6*. |
| **Rename** | Type a name; Enter saves, Esc cancels. A renamed study keeps its name when it is rerun. |
| **Delete** | Removes the study from the list. The model and the results stored on the part are untouched. |
| **Rerun stale** | Reruns every stale study, the one that ran longest ago first. |

A study is **stale** when what it ran on has changed since: for a part its volume, surface area, number
of faces, size and material; for an assembly its parts, where they are, their materials, and its joints
with their limits. After changing a part, **Rerun stale** answers "is it still strong enough?" in one
click. A study whose part was deleted says *part gone*; it cannot be shown or rerun, only renamed or
deleted.

Rerun, Rename and Delete are changes to the model's file like any toolbar command: each is one
[version](history.md), and **Undo** takes it back. For the same reason a message in which the copilot only
ran a simulation is a version too: undoing it takes that run's study (or its last run) back, nothing else.

In chat, the copilot uses the same list:

- *"Which simulations are stale?"*
- *"Rerun the stale studies and tell me what changed."*
- *"Rerun the stress study of the bracket."*
- *"Rename study s2 to Lid closing."*

`simulation_studies` takes `action` (`list`, `rerun`, `rename`, `delete`), `study` (an id such as `s2`,
a name, or for `rerun` also `stale` or `all`) and `name` (for `rename`).

## Limits

- **One result of each kind is kept for the 3D view**: the last stress result and the last dynamics run,
  for as long as the project is open in the app. **Show** on another study, or after a restart, runs
  the study again to get its picture back, and says so. The numbers of every study are always there.
- **Playback is drawn from at most 300 samples** of the run (fewer for assemblies with many moving parts)
  and at most 400 moving parts; the chart from about 400 points per quantity, always including each
  quantity's minimum and maximum and the moments of the events, and at most 80 quantities. The CSV has
  everything.
- **Rigid parts.** The playback shows what `simulate_dynamics` computed: rigid bodies. Nothing bends.
  See the [limits of the simulation](dynamics.md#limits).
- **Stale is a comparison of sizes, not of every detail.** A change that keeps a part's volume, area, face
  count, bounding box and material (moving a hole by exactly its own symmetry, say) is not noticed. Loads
  and supports are stored by face name; after a change that renumbers the faces a rerun may load a
  different face or fail with a message. Check the picture after rerunning a study on a part whose shape
  changed a lot.
- **A part replaced by a feature made from it** (a fillet of an imported solid makes a new object) keeps
  its studies on the old object; the list says which object replaced it.
- **Parts that leave the scene.** The 3D view makes room for the whole motion, up to about ten model
  sizes around the model; a part that goes further (falling without a floor) is cut off there.
- **Download CSV** is not offered for a run whose CSV is larger than 8 MB; have the tool write it with
  its `csv` argument instead.
- **Measuring during playback** shows the model as designed, not the moved parts.
- A rerun from the list waits for the analysis to finish; "Rerun stale" starts no further study after 15
  minutes and lists what was left.

## Where the code is

- `openfillet/tools/studies.py`: the studies (store, fingerprint, the `simulation_studies` tool). Runs are
  recorded where tools are invoked (`FreeCADContext.invoke`), for the tools named in `STUDY_TOOLS`.
- `openfillet/tools/simulation_view.py`: what the page gets of a run (`GET /api/projects/<id>/simulation`,
  `/simulation.csv`).
- `openfillet/web/static/simulation.js`, `simmath.js`, `simulation.css`: the timeline, the chart and the
  list; `viewer.js` draws parts moved (`setPoses`).
