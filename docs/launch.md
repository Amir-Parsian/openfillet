# Launch: repository metadata, release checklist and the name

For the repository owner. Done so far: the repository is renamed, released, and has a description, topics and
the website link. Still to do: the social preview. The plan for finding the first users is in [promotion.md](promotion.md).

- [Repository metadata](#repository-metadata): description, website, topics and the `gh api` commands
- [Social preview](#social-preview)
- [Release checklist](#release-checklist)
- [Screenshots](#screenshots): how the README images are made and refreshed
- [The demo film](#the-demo-film): how `docs/demo/openfillet-demo.mp4` is made, and where to post it
- [Short cuts for LinkedIn and a website](#short-cuts-for-linkedin-and-a-website): a one-minute version in
  4:5, square and 16:9, the website embed and a draft post
- [The narrated tour](#the-narrated-tour): a longer film with a voice, subtitles and chapters
- [The capability films](#the-capability-films): six short films, one per thing OpenFillet does, each with
  one demanding request
- [The live demo](live-demo.md): how to record a real model, unscripted (none is recorded yet)
- [The name](#the-name-openfillet-formerly-cad-copilot): why CAD Copilot became OpenFillet, and what is left
  to check

## Repository metadata

The description and the topics below are live (both set on 2026-12-31), and the website is the PyPI page. To
change them, run the commands at the end of this section, or edit them under **About** on the repository's
page. A Claude Code cloud session cannot set either: its GitHub proxy refuses changes to repository
settings, so run the commands yourself.

**Description** (GitHub allows up to 350 characters; this is 348):

> AI CAD copilot for FreeCAD: text-to-CAD with any LLM. Say what the part should be and it builds real,
> editable geometry, checks it with stress, heat, flow and motion analyses that run on your computer, and
> gets it ready to make: drawings, 3D printing, CNC, sheet metal. Desktop app, FreeCAD add-on, MCP server
> and CLI. Claude, GPT, Gemini or local.

It names the searches people type: "AI CAD copilot", "FreeCAD", "LLM" and "text-to-CAD", and follows the
order of [what to call it](promotion.md#what-to-call-it): it builds, then checks, then gets the part ready
to make. GitHub's repository search matches the name, description, topics
and README; without them the project doesn't appear at all for "text-to-cad FreeCAD".

**Website**: the PyPI page, `https://pypi.org/project/openfillet/`, which shows the install command and the
version. (If the project gets a documentation site or its own domain later, point it there.)

**Topics** (20, GitHub's maximum): `freecad`, `cad`, `ai`, `llm`, `copilot`, `ai-agent`,
`mechanical-engineering`, `3d-modeling`, `parametric-design`, `cad-automation`, `engineering-drawings`,
`techdraw`, `text-to-cad`, `mcp`, `model-context-protocol`, `claude`, `openai`, `gemini`, `ollama`,
`mcp-server`. `mcp-server` replaced `python` on 2026-12-29, because MCP directories crawl that topic;
`text-to-cad` replaced `step` on 2026-12-31, because people search for it and the STEP format is in the README.

The commands, to set them again or change them (they change the live repository; all three are set):

```bash
gh api -X PATCH repos/Amir-Parsian/openfillet \
  -f description='AI CAD copilot for FreeCAD: text-to-CAD with any LLM. Say what the part should be and it builds real, editable geometry, checks it with stress, heat, flow and motion analyses that run on your computer, and gets it ready to make: drawings, 3D printing, CNC, sheet metal. Desktop app, FreeCAD add-on, MCP server and CLI. Claude, GPT, Gemini or local.'

# the website:
gh api -X PATCH repos/Amir-Parsian/openfillet -f homepage='https://pypi.org/project/openfillet/'

gh api -X PUT repos/Amir-Parsian/openfillet/topics --input - <<'EOF'
{"names": ["freecad", "cad", "ai", "llm", "copilot", "ai-agent", "mechanical-engineering", "3d-modeling",
           "parametric-design", "cad-automation", "engineering-drawings", "techdraw", "text-to-cad", "mcp",
           "model-context-protocol", "claude", "openai", "gemini", "ollama", "mcp-server"]}
EOF

# check
gh api repos/Amir-Parsian/openfillet --jq '{description, homepage, topics}'
```

## Social preview

[`docs/images/social-preview.png`](images/social-preview.png) is 1280 × 640 (GitHub's recommended size,
under its 1 MB limit), made by the screenshot script from the real hero screenshot. GitHub has no API for
it: upload it in **Settings → General → Social preview → Edit → Upload an image**. Re-upload after
regenerating the screenshots.

## Release checklist

For 0.1.0, the first public release. The version (`pyproject.toml`, `openfillet/__init__.py`, `package.xml`),
the [changelog](../CHANGELOG.md) and the [release notes](release-notes-0.1.0.md) are ready.

1. **PyPI and GitHub, once**: add the pending trusted publisher and the `pypi` environment
   ([releasing.md](releasing.md#one-time-setup-repository-owner)). Without the publisher, the upload fails.
2. **The name**: check it for trademarks ([below](#the-name-openfillet-formerly-cad-copilot)). After the
   upload, PyPI, the tag and the release all carry it.
3. **The date**: the changelog's `[0.1.0]` heading and `<date>` in `package.xml` say 2026-12-19. If you tag
   on another day, change both.
4. **CI** passes on `main`. The README already describes the published package (the PyPI badge and
   `pipx install openfillet`), so tag soon after merging; until then the one-line installers use GitHub.
5. **Tag** the merged `main`. This publishes to PyPI and creates the GitHub release:

   ```bash
   git switch main && git pull
   git tag -a v0.1.0 -m "OpenFillet 0.1.0"
   git push origin v0.1.0
   ```

6. **Check the published package** in a clean environment: `pipx install openfillet`, `openfillet --version`,
   `openfillet --check` with FreeCAD installed, and the add-on install from the Addon Manager's custom
   repository. Look at the [PyPI page](https://pypi.org/project/openfillet/) and the release page.
7. **The website**: run the `homepage` command under [Repository metadata](#repository-metadata).
8. **The FreeCAD name**: the README and the demo film name FreeCAD as the engine, in plain text and without
   its logo, and the README says that OpenFillet is not affiliated with or endorsed by the FreeCAD
   project. Check freecad.org (and the FreeCAD Project Association) for a trademark or branding policy, which
   could not be reached from the environment these documents were written in, and follow it.
9. **Optional, the owner's call**: list the add-on in FreeCAD's Addon Manager index (an *Addon - Addition* issue in
   [FreeCAD/Addons](https://github.com/FreeCAD/Addons)), and announce it (FreeCAD forum,
   r/FreeCAD, Show HN). Benchmark results from real models make a stronger announcement than claims; the
   **Benchmark** workflow produces them with the repository's API keys.

## Screenshots

The README images in [`docs/images/`](images/) are screenshots of the real app, not mock-ups.
[`tools/screenshots/make_screenshots.py`](../tools/screenshots/make_screenshots.py) starts the app's engine
the way the desktop app does (FreeCAD running `openfillet serve --managed`), drives the page in Chromium
with Playwright at device scale factor 2 (a new project, two requests, edges and a face picked with the
mouse, the ribbon's Fillet form, search), renders the drawing PDF that FreeCAD exported in that
conversation, runs the add-on's chat panel inside FreeCAD's own window under Xvfb, and writes palette PNGs,
an animated WebP and the social preview.

Only the model is scripted: [`tools/screenshots/demo_model.py`](../tools/screenshots/demo_model.py) answers
the two requests with fixed tool calls over the OpenAI-compatible protocol (reusing
`tests/scripted_model.py`), so no API key is needed and the images are reproducible. The tool calls are
real and FreeCAD builds the geometry; the token counts in the images are the scripted server's estimates.
The profile is named "Scripted demo" in the screenshots for that reason, and the README says so under
the hero image. `tests/freecad/test_readme_demo_freecad.py` runs the same conversation in CI, so a tool
change that breaks the demo fails there.

To refresh the images after UI changes (needs FreeCAD with its GUI, `xvfb-run`, Node.js with Playwright's
Chromium, Pillow and `pdftoppm`):

```bash
python3 tools/screenshots/make_screenshots.py                 # FreeCAD found as the desktop app finds it
python3 tools/screenshots/make_screenshots.py --freecad /path/to/freecadcmd --keep /tmp/shots
```

Look at every image before committing. They are kept small (palette PNGs, 30 to 200 KB each; the
animation about 220 KB); keep it that way.

## The demo film

[`docs/demo/openfillet-demo.mp4`](demo/openfillet-demo.mp4) (1920 × 1080, 1 min 44 s, about 7 MB, no
sound) is the one to post in an announcement, on the release page or in a talk;
[`docs/demo/poster.png`](demo/poster.png) is its preview image. The README opens with a showreel
linked to this film ([below](#the-top-of-the-readme)). The film tells one story in six captioned steps:

1. one sentence becomes a pillow block for a 6204 bearing (base, bolt holes, housing, seat, bore, grey
   cast iron, 2.10 kg), built tool call by tool call;
2. "the shaft is 30 mm now": the copilot changes the seat, bore and housing in place to fit a 6206;
3. the user runs the ribbon's **Machinability** check (no model call): two sharp inside corners an end
   mill cannot cut, shown in orange on the part;
4. the user picks those two edges in the 3D view (orbiting to reach the hidden one), fillets them with the
   ribbon and checks again: ready to mill;
5. the copilot makes an A3 drawing with a section through the bore, dimensions and hole callouts, which
   opens in the preview;
6. the part is cut open with the section plane, turned around and downloaded as STEP.

Like the screenshots, only the model is scripted:
[`tools/demo/showcase_model.py`](../tools/demo/showcase_model.py) answers the three requests with fixed
tool calls over the OpenAI-compatible protocol. Everything else is the real app with a real FreeCAD,
driven by [`tools/demo/record.js`](../tools/demo/record.js) the way a person would use it: every click,
drag and key press is a real one. The recorder keeps the browser's own screencast, and
[`tools/demo/make_demo.py`](../tools/demo/make_demo.py) composes the film: the window on a plain
background, the mouse pointer and its clicks drawn from the recorded positions (a headless browser draws
no pointer), a caption per step, a title card that says the replies are scripted, and an end card. Waiting
for FreeCAD and long typing play 1.3 to 3 times faster; nothing is cut.

Before composing, `make_demo.py` checks what the page said along the way (the check found the two
corners, the fillet made it pass, the drawing's files and the STEP download exist), so a take where
something went wrong is not written. `tests/freecad/test_showcase_demo_freecad.py` runs the same
conversation and ribbon commands in CI.

To record it again after UI changes (needs FreeCAD, Node.js with Playwright's Chromium, Pillow and
`ffmpeg` with libx264; about four minutes):

```bash
python3 tools/demo/make_demo.py --rehearse                 # every step once, fast, no film (30 s)
python3 tools/demo/make_demo.py --keep /tmp/demo-take      # record and compose into docs/demo
python3 tools/demo/make_demo.py --compose /tmp/demo-take   # compose again from a kept take
```

Watch the whole film before committing it.

**Playing it on GitHub.** GitHub does not play a video file that is committed to the repository inside
the README, but it does play an animated image, so the README shows the showreel (below), and its link opens
the film's page. For a player with controls inline in the README, the owner can drag the MP4 into the README editor on github.com (it is
uploaded as a `user-attachments` link) and put that link on a line of its own in place of the preview. The
same upload works in a release's notes and in issues.

## The top of the README

[`docs/demo/preview.webp`](demo/preview.webp) (1200 × 630, animated, 30 s, under 4 MB) is the first thing a
visitor sees. It opens with six results moving at once, then shows one scene per capability with its number in
large type: a request, a bracket that fails and is redesigned, a motor sized, a wind load, a sheet metal
price, a print time, a gear stage and a drawing. Under it, a picture per capability film
(`docs/demo/capabilities/<film>.webp`) links to the film.

[`tools/demo/make_reel.py`](../tools/demo/make_reel.py) cuts all of it from the demo film and the
[capability films](#the-capability-films), only cropped and played faster. Its captions quote the numbers the
films show, and so does the README: after recording a film again, check both.

```bash
python3 tools/demo/make_reel.py                       # preview.webp and the pictures (about a minute)
python3 tools/demo/make_reel.py --stills /tmp/stills  # the last frame of every scene, to check the crops
```

## Short cuts for LinkedIn and a website

The full film is long for a feed and its text is small on a phone.
[`tools/demo/make_social.py`](../tools/demo/make_social.py) cuts it to about a minute: each scene is
cropped to where the action is (the 3D view, the ribbon, the drawing), waiting plays faster, and the
captions are large. It opens with the part cut open (the hook), then the same six steps, and ends on a card
with the repository's address. A line under every frame says the model's replies are a scripted replay.
Nothing is added to the app's own picture.

| File | Size | For |
|---|---|---|
| `docs/demo/openfillet-linkedin.mp4` | 1080 × 1350 (4:5), H.264, silent AAC track | LinkedIn and other feeds: 4:5 is the tallest a feed shows |
| `docs/demo/openfillet-square.mp4` | 1080 × 1080, H.264, silent AAC track | places that crop to a square |
| `docs/demo/openfillet-web.mp4`, `.webm` | 1600 × 900, no sound track | a muted, looping video on a website |
| `docs/demo/openfillet-web-poster.jpg` | 1600 × 900 | the website video's first frame |

```bash
python3 tools/demo/make_social.py                         # every version (about 3 minutes)
python3 tools/demo/make_social.py --only linkedin         # one of: linkedin, square, web
python3 tools/demo/make_social.py --stills /tmp/stills    # a frame from every scene, to check the crops
```

It reads `docs/demo/openfillet-demo.mp4`, so record that again first when the UI changed. The crops are
in the source film's pixels: if `make_demo.py`'s window size or position changes, check them with
`--stills`.

**On a website**, muted and looping, with the WebM first (smaller) and the MP4 for Safari:

```html
<video autoplay muted loop playsinline preload="metadata" width="1600" height="900"
       poster="openfillet-web-poster.jpg" style="width: 100%; height: auto; border-radius: 12px"
       aria-label="OpenFillet demo: one sentence becomes a pillow-block bearing housing, which is changed,
       checked for CNC milling, filleted, drawn with a section and exported as STEP">
  <source src="openfillet-web.webm" type="video/webm">
  <source src="openfillet-web.mp4" type="video/mp4">
</video>
```

Link the full film under it for people who want every step.

**On LinkedIn**, upload `openfillet-linkedin.mp4` as a native video (not a link: native video plays in
the feed) and pick a thumbnail from the part cut open or the drawing. A draft post, to adjust to your own
voice:

> I've been building OpenFillet: describe a mechanical part in plain language, and it builds real,
> editable CAD in FreeCAD (sketches, pads, pockets, fillets, holes from ISO tables), one undo step at a
> time.
>
> In the one-minute demo:
> 1. One sentence becomes a pillow block for a 6204 bearing, in grey cast iron.
> 2. "The shaft is 30 mm now": it is changed in place, because the model is parametric.
> 3. A CNC-milling check finds two inside corners an end mill can't cut.
> 4. I fillet them by hand in the 3D view, and the check passes.
> 5. An A3 drawing with a section, dimensions and hole callouts.
> 6. Cut it open and download STEP.
>
> It's open source, and you bring your own model: Claude, GPT, Gemini or a local one.
>
> The demo is the real app with a real FreeCAD; the model's replies are a scripted replay, so the film
> can be made again after every change.
>
> github.com/Amir-Parsian/openfillet
>
> #CAD #MechanicalEngineering #FreeCAD #AI #OpenSource

## The narrated tour

`docs/demo/openfillet-tour.mp4` (1920 × 1080, with a voice) is the long version, for a website's demo
page, YouTube or a talk. It has seven chapters:

1. **From one sentence to a part**: the pillow block from the showcase, built and changed in place;
2. **Check it, fix it by hand**: the Machinability check and the fillet from the ribbon;
3. **Drawings and STEP**: the A3 drawing, the section plane and the STEP download;
4. **From a sketch**: a hand sketch attached to a message becomes an aluminium bracket;
5. **Edit anything**: the bracket's upright made taller from the Properties panel;
6. **Your own files**: a STEP file uploaded, a feature found with search (Ctrl+K), the top face picked and
   countersunk holes added for a NEMA 17 motor;
7. **Undo, redo, history**, then **Your model**: the providers in Settings.

Next to it: `openfillet-tour.vtt` and `.srt` (subtitles, which are also burned in),
`openfillet-tour-chapters.txt` (timestamps for a YouTube description) and `openfillet-tour-poster.png`.

How it is made: [`tools/demo/make_tour.py`](../tools/demo/make_tour.py) records the showcase with
`record.js` (as `make_demo.py` does) and a second half with [`tour.js`](../tools/demo/tour.js), whose
scripted conversations and files (the sketch, drawn by Pillow, and the STEP file, made by FreeCAD) are in
[`tour_model.py`](../tools/demo/tour_model.py). [`tour_compose.py`](../tools/demo/tour_compose.py) holds the
narration and times the film to it: every line is tied to a moment of a recording, and its stretch of film
slows, holds or plays faster so the picture matches the voice. The voice is macOS's `say`: install a
Premium voice first (System Settings → Accessibility → Spoken Content → System voice → Manage Voices, for
example Ava or Zoe), or the script falls back to Samantha for a draft.

```bash
python3 tools/demo/make_tour.py --rehearse                       # the second half once, fast (1 min)
python3 tools/demo/make_tour.py --keep /tmp/tour-take             # record, voice and compose (about 12 min)
python3 tools/demo/make_tour.py --compose /tmp/tour-take          # voice and compose again (new voice, new words)
python3 tools/demo/make_tour.py --compose /tmp/tour-take --voice "Zoe (Premium)"
```

To change what is said, edit the lines in `tour_compose.py` and compose again; no new recording is needed.
The subtitle and the spoken text of a line can differ (numbers and names are spelled out for the voice).

**On a website**, with the subtitles as a track for people who turn them off in the picture:

```html
<video controls preload="metadata" poster="openfillet-tour-poster.png" width="1920" height="1080"
       style="width: 100%; height: auto">
  <source src="openfillet-tour.mp4" type="video/mp4">
  <track kind="captions" src="openfillet-tour.vtt" srclang="en" label="English">
</video>
```

## The capability films

`docs/demo/capabilities/` holds six short films (1920 × 1080, silent, 41 to 52 s, about 2.7 MB each), one
per area of the product. In each one, a single request asks for a lot: the copilot designs the part,
runs the analysis, reads the result and acts on it. Each film has a poster (`<film>.png`) next to it.

| Film | The request | What runs |
|---|---|---|
| [`strength.mp4`](demo/capabilities/strength.mp4), *Will it hold?* | Design a wall bracket for a 120 kg motor in 6061-T6, check it for a safety factor of 2 and strengthen it until it passes | FreeCAD, Gmsh and CalculiX twice: it fails at 1.08, the copilot adds a gusset and it passes |
| [`motion.mp4`](demo/capabilities/motion.mp4), *Mechanisms in motion* | An arm carrying a steel tool block on a pivot, which a motor swings up to horizontal in 0.3 s: the torque and power the motor needs, and whether the arm holds at its worst moment | the `dynamics` solver (peak and RMS torque, power, holding torque), then CalculiX with the motion's loads |
| [`wind.mp4`](demo/capabilities/wind.mp4), *Wind and flow* | A 1 × 0.6 m sign on a 2 m steel pole in a 30 m/s storm: the wind load, and whether the pole holds | OpenFOAM for the drag and the pressure on the sign, then a beam calculation for the pole (a cantilever tube with a point load: a hand calculation in plain Python is enough) |
| [`sheet-metal.mp4`](demo/capabilities/sheet-metal.mp4), *Sheet metal* | A stainless enclosure with lips for the lid, clinch nuts, louvres and a USB cut-out: the flat pattern as DXF with bend notes, a setup sheet and a quote for 20 and 200 | FreeCAD's sheet metal, the flat pattern as DXF, SVG and CSV, the cost estimate |
| [`printing.mp4`](demo/capabilities/printing.mp4), *Ready to print* | A printed mount for a 60 mm fan on a 2020 extrusion, with heat-set inserts and counterbored M5 holes: screws put in, sliced for a Prusa MK4 in PETG, with time, filament and cost | PrusaSlicer (print time, filament), fasteners checked, the cost estimate |
| [`assembly-render.mp4`](demo/capabilities/assembly-render.mp4), *Assemblies and renders* | A 2:1 gear stage from catalogue bearings and gears on a base plate, in materials, on a walnut bench, exploded and rendered | standard parts, an assembly with joints, the renderer |

As in the demo film, only the model is scripted:
[`tools/demo/capabilities_model.py`](../tools/demo/capabilities_model.py) holds each film's conversation as
real tool calls, and its replies quote the numbers the tools returned, so what the captions and replies
say comes from the engines. No AI model runs while they are recorded, and `make_capabilities.py` says so on
the title card and in the header's model picker ("Default: Replay, no AI model").
[`tools/demo/capabilities.js`](../tools/demo/capabilities.js) drives the page
from each film's list of actions, and [`tools/demo/make_capabilities.py`](../tools/demo/make_capabilities.py)
checks what the page said and composes each film with `make_demo.py`'s compositor.

To record them again (needs what the demo film needs, plus CalculiX and Gmsh on the PATH, OpenFOAM and
PrusaSlicer; about 8 minutes for all six):

```bash
python3 tools/demo/make_capabilities.py --list
python3 tools/demo/make_capabilities.py --keep /tmp/films                   # all six, into docs/demo/capabilities
python3 tools/demo/make_capabilities.py --only wind --openfoam /opt/openfoam  # one film
python3 tools/demo/make_capabilities.py --compose /tmp/films --only wind      # compose again from a kept take
```

Watch every film before committing it.

## The name: OpenFillet, formerly CAD Copilot

The project was called CAD Copilot until December 2026, before its first release. It was renamed because
"Adam CAD Copilot" is a commercial product in the same category: an AI copilot for mechanical engineers by
Adam, a Y Combinator-backed startup, that runs inside Onshape and Autodesk Fusion. Adam also publishes an
open-source AI CAD project (CADAM), and a search for "CAD copilot" finds Adam's product first. "Copilot" is
crowded in CAD besides (Siemens, TurboCAD, Backflip AI, Neural Concept) and is a Microsoft product brand.

**OpenFillet**: a CAD operation everyone in the field knows, plus "open". The word *copilot* stays in the
text and the app as the ordinary word for the assistant, not as the name.

Checked on 2026-12-16: no project `openfillet` on PyPI, no GitHub account or repository of that name, and no
registration record found for `openfillet.com`, `.dev` and `.org`. Still for the owner to do:

- check trademark registers for software and CAD (USPTO, EUIPO, WIPO Global Brand Database), and get advice
  if the project may become commercial;
- register a domain and the social handles, if wanted;
- publish the first release soon: only that takes the name on PyPI.

What the rename kept working, for anyone who used the project before it:

- settings and projects in the old folders (`cad-copilot`, and `cad_copilot` in FreeCAD's user data folder)
  stay in use where they are, until there are new ones (`_kept` in `openfillet/config.py`);
- API keys saved in the system's secure storage as `cad-copilot` are still found (`openfillet/keystore.py`);
- the `CAD_COPILOT_...` environment variables, the `cad-copilot` command and the `cad_copilot` package are
  gone: they are `OPENFILLET_...`, `openfillet` and `openfillet`.

Sources, found by web search on 2026-12-11: [Adam CAD Copilot](https://adam.new/copilot),
[Product Hunt](https://www.producthunt.com/products/adam-cad-copilot),
[Autodesk App Store](https://marketplace.autodesk.com/apps/ada81435-7335-4dcc-913f-30936f9ae0a1),
[Siemens Designcenter AI](https://www.siemens.com/en-us/products/designcenter/cad-software/ai/),
[TurboCAD Copilot](https://help.imsidesign.com/docs/turbocad-2026-user-guide/copilot/),
[Backflip AI](https://www.tctmagazine.com/backflip-ai-launches-ai-copilot-for-cad/),
[Neural Concept](https://www.designnews.com/artificial-intelligence/ai-tools-for-engineers-ai-design-copilot).
