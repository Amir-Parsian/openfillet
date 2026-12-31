# Text-to-CAD in FreeCAD: widen a four-hole mounting plate with OpenFillet

A test you can repeat in about 20 minutes and check yourself in FreeCAD. You ask for a plate with four
holes, then ask for it to be 20 mm wider. The question is whether every hole is still 10 mm from its
edges, and whether what you get is still a model you can edit.

You could widen this plate by hand in a minute. The test is not about speed: it shows whether the copilot
builds a real parametric model or a picture of one. [The drawing](#then-ask-for-the-drawing) at the end is
the part that saves time.

- [What you need](#what-you-need)
- [The two requests](#the-two-requests)
- [Check the result](#check-the-result): by hand in FreeCAD, or with one command
- [The reference files](#the-reference-files)
- [Then ask for the drawing](#then-ask-for-the-drawing)
- [Report what happened](#report-what-happened)
- [What this test does not show](#what-this-test-does-not-show)

## What you need

- **FreeCAD** 1.0 or newer, and **OpenFillet** ([install](install.md)). `openfillet --check` says whether
  it finds FreeCAD.
- **A model.** A hosted one with your own API key (Claude, GPT, Gemini and others), or a local one through
  Ollama with tool calling, which needs no key: see [Set up a model](../README.md#set-up-a-model). With a
  hosted model the two requests cost tokens ([cost.md](cost.md)).

**Open sample project** on the first screen is not this test: it replays scripted replies. This test sends
your requests to your model.

## The two requests

Start a new project and send the first request. When the plate is there, send the second.

**1. Make the plate**

> Make a flat plate 80 mm wide (along X), 50 mm high (along Y) and 6 mm thick, as a Part Design body. Add
> four 5 mm through holes, each centred 10 mm from its two nearest edges. Take the width from a spreadsheet
> parameter named width, and constrain the holes so that they stay 10 mm from the edges when the width
> changes.

**2. Widen it**

> Change the width parameter to 100 mm. Keep the height, the thickness, the hole diameter and the 10 mm
> edge distances. What is the distance between the hole centres along X now?

The copilot should answer 80 mm. Before the change it was 60 mm.

## Check the result

Download the model as a FreeCAD file: the ▾ menu next to **Download** offers FreeCAD. Don't judge by the
picture: a plate whose holes stayed where they were looks almost the same.

### By hand in FreeCAD

Open the file in FreeCAD.

| Check | A passing result |
|---|---|
| The solid | one valid solid, 100 × 50 × 6 mm |
| The holes | four through holes of 5 mm diameter |
| Where they are | each centre 10 mm from its two nearest edges: 80 mm apart along X, 30 mm apart along Y |
| The model tree | a Part Design body with its sketches and features, not one imported shape |
| The parameter | the spreadsheet has `width`, and it is 100 mm |
| Change it yourself | set `width` to 120 mm and recompute: the plate is 120 mm wide, and the two holes on the right have moved with the edge |

The last row is the one that matters. If the plate grows and the holes stay put, the model only looked
parametric.

### With one command

The benchmark checks a file you made against the same list. This command and the next one need a version
newer than 0.5.0 (`openfillet --version`):

```bash
openfillet bench --task plate-widen --check plate.FCStd
```

```
plate-widen: plate.FCStd
  pass  solids: 1 solid
  pass  valid
  pass  100 x 50 x 6 mm: size 100 x 50 x 6
  pass  volume: volume 29528.8
  pass  four 5 mm through holes: 4 cylinders r=2.5 through along z
  pass  holes 10 mm from the edges: holes at (10, 10), (10, 40), (90, 10), (90, 40)
  pass  a Part Design body: PartDesign Body with Pad, Pocket
  pass  parameter: width = 100
  pass  width = 120: the plate grows and the holes follow: with width = 120: valid; size 120 x 50 x 6; 4 cylinders r=2.5 through; holes at (10, 10), (10, 40), (110, 10), (110, 40)
  skip  the holes are 80 mm apart along X: not checked: give the copilot's answer with --answer
PASS: 9 of 9 checks passed, 1 skipped (OpenFillet ..., FreeCAD 1.0.0)
```

It opens the file in FreeCAD, measures it and closes it; the file is not changed. Add
`--answer "the copilot's last reply"` to check the 80 mm too. A failed check says what it found, for
example `no hole at (90, 10); holes at (10, 10), (10, 40), (70, 10), (70, 40)`.

### Or let the benchmark send the requests too

`plate-widen` is a [benchmark](benchmark.md) task, so one command sends both requests to your model
without the app, checks the result and writes the conversation and the model to `bench-results/`:

```bash
openfillet bench --task plate-widen --profile YOUR_PROFILE --allow-remote
```

`openfillet profiles` lists your profiles. `--allow-remote` permits this run to send the requests to a
hosted model's service; a local model does not need it.

## The reference files

[plate-80.FCStd](plate-test/plate-80.FCStd) and [plate-100.FCStd](plate-test/plate-100.FCStd) are the plate
before and after the change. **No model made them**: they come from the benchmark's reference solution,
which is FreeCAD Python written by hand
([plate-widen.py](../openfillet/bench/suite/solutions/plate-widen.py), saved by
[tools/plate_test/make_files.py](../tools/plate_test/make_files.py)). They show what a passing result looks
like, and `plate-100.FCStd` passes the checks above.

Their tree is a spreadsheet `Params` with `width`, and a body `Plate` with `PlateSketch`, `Pad`,
`HoleSketch` and `Holes`. A model's result can look different and still pass: one sketch that holds the
outline and the holes, for example, or Hole features in place of a pocket.

## Then ask for the drawing

This is the request that saves time. It is not part of the pass or fail above.

> Make an A4 drawing of the plate with a top view and a front view, dimension it, and export it as PDF.

![An A4 drawing of the 100 mm plate: a top view with the hole positions dimensioned from the lower-left
corner and the callout 4× Ø5 THRU, a front view with the width and the thickness, and a title
block](images/plate-test-drawing.png)

<sub>Made by OpenFillet's drawing tools from the reference plate, without a model: the tool calls a model
would make were written by hand ([plate-100.pdf](plate-test/plate-100.pdf)).</sub>

Check the drawing as you checked the part: the hole positions should read 10 and 90, the callout
4× Ø5 THRU.

## Report what happened

A failure is as useful as a pass. Please report either with the
[plate test form](https://github.com/Amir-Parsian/openfillet/issues/new?template=plate_test.yml). It asks
for:

- how far you got: installing, connecting a model, the first request, the second, the checks;
- the first thing that went wrong, or the measurements if it worked (the output of `--check` is enough);
- your operating system, the FreeCAD version, `openfillet --version`, the model, and how many attempts it
  took;
- where you heard about OpenFillet.

Remove API keys, and don't attach drawings or models that are not yours to publish.

## What this test does not show

- One plate says little about your parts. If it passes, the useful next step is a part you need, and
  whether you would use the copilot for a second one.
- Models are not deterministic. One pass does not mean every run passes, so say how many attempts you made.
- It does not compare models. [results.md](results.md) is the place for pass rates over all benchmark
  tasks; none are published yet.
