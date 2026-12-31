# Promotion plan, 4 January to 3 April 2027

For the repository owner. This is the working version of the 90-day promotion plan of 31 December 2026: it
keeps that plan's aim and its measures, changes eight things, and records what is done. Where the two
differ, this page counts.

**The aim.** Start with FreeCAD users who already model mechanical parts. Give them one small test they can
check themselves, [the plate test](plate-test.md), and find out whether they come back for a part of their
own. Count people who report a result, not stars, visitors or downloads.

**The budget.** One maintainer, eight hours a week, no paid promotion: six hours for the week's work, two
for replies, fixes and counting. If support takes more than two hours in a week, drop that week's secondary
post and fix what keeps coming up.

- [What changed from the first version](#what-changed-from-the-first-version)
- [Targets](#targets)
- [What to call it](#what-to-call-it): the sentence every channel starts from
- [Why OpenFillet](#why-openfillet): what to say when someone asks
- [Status](#status): what is done, and what only the owner can do
- [Calendar](#calendar)
- [When to widen distribution](#when-to-widen-distribution)
- [Counting](#counting)
- [Channels](#channels)
- [Drafts](#drafts)
- [Baseline on 31 December 2026](#baseline-on-31-december-2026)

## What changed from the first version

1. **The pilot starts when the forum thread does.** The first version wanted five testers by 6 January and
   opened the thread that finds them a week later. The thread now opens in week 1, and the pilot has two
   weeks.
2. **Only January has fixed targets.** Each tester needs FreeCAD, an install, a model and the will to
   report. The later targets are set from January's counts.
3. **The test ends with something that saves time.** Widening a plate by hand takes a minute, so the test
   shows trust, not usefulness. A third request, the dimensioned drawing, shows usefulness.
4. **The plan says why OpenFillet.** See [below](#why-openfillet).
5. **The local model run moves from week 6 to week 1.** A key is the biggest obstacle for a tester, and the
   FreeCAD forum is likely to ask about local models first.
6. **Checking is one command.** `openfillet bench --task plate-widen --check plate.FCStd` says pass or fail
   and why, so "verified" means the same for every tester.
7. **Fewer channels.** LinkedIn waits. Writing to a FreeCAD educator and to FreeCAD News waits until a
   tester has agreed to a user story: a month-old project has nothing to show them yet.
8. **One version for the campaign.** The test page, the video and the posts name one release. Fixes go out
   as patch releases; new features wait on `main` until the pilot has passed.

## Targets

| Checkpoint | Live attempts | Verified first edits | Repeat users |
|---|---:|---:|---:|
| 31 January | 10 | 5 | 1 |
| 28 February | twice January's count, at most 25 | twice, at most 12 | twice, at most 4 |
| 3 April | four times January's count, at most 40 | four times, at most 20 | four times, at most 8 |

Each column counts different people, added up over the whole period. [Counting](#counting) defines the
three words. The recorded demo does not count. Set the two later rows on 1 February; if January brought
fewer than three attempts, don't multiply: go back to
[when to widen distribution](#when-to-widen-distribution).

## What to call it

**Text-to-CAD first, then what it does with the part.** Every description starts from one sentence, in this
order:

> Say what the part should be: it builds real, editable CAD in FreeCAD, checks it with analyses that run on
> your computer and gets it ready to make.

The order is the order of the evidence. Building a part is what the benchmark and the plate test check, and
what people search for ("text-to-CAD", "AI CAD copilot"). The analyses are what sets it apart from tools that
only make geometry, so they come second, as the payoff. "Say what the part should be" is also the tagline of
the demo film and the social cuts, so the README and the films say the same thing.

Each channel leads for its own audience:

| Audience | Lead with | Where it is written |
|---|---|---|
| FreeCAD users and mechanical designers | the sentence above | README, `pyproject.toml`, `package.xml`, the GitHub description ([launch.md](launch.md#repository-metadata)), forum posts |
| Builders of AI agents | FreeCAD as tools for an agent: "FreeCAD for AI agents: 100+ CAD tools…" | `server.json`, MCP directories |
| Analysts who already use FEA or CFD | the analyses | nowhere yet |

Don't lead with the analyses ("text-to-CAE") until there are validation cases to show: results checked
against a known answer, published with their meshes. Analysts ask for those first, and without them the
headline promises more than the project can show. Don't lead with "interface" or "platform" either: nobody
searches for one, and it says nothing about what comes out.

## Why OpenFillet

Three things a FreeCAD user can check, in the order to say them:

1. **The result is a FreeCAD model, not a picture of one.** It builds through FreeCAD's own features:
   Part Design bodies, sketches with constraints, spreadsheet parameters. You get an FCStd file whose tree
   you can open and change. The plate test exists to let people check exactly that.
2. **It says how it is tested.** 53 benchmark tasks with geometric checks, each with a reference solution
   that CI runs on FreeCAD 1.0 and the latest release, and the same checks run on a file a tester made.
   Also say what is not there yet: no published results for real models, and no run by hand on macOS or
   Windows.
3. **Your model, your choice.** A hosted model with your own key or a local one through Ollama, and it
   asks before anything is sent to a service that is not on your computer.

Don't compare it with other projects by name unless you have run them on the same test.

## Status

Done in the repository (31 December 2026):

- The plate test: [the page](plate-test.md) with the two requests, the checks and the drawing request;
  reference files; the benchmark task `plate-widen` with a reference solution and a scripted conversation
  that CI replays through the real tools; `bench --check` for a tester's own file; a
  [report form](https://github.com/Amir-Parsian/openfillet/issues/new?template=plate_test.yml) that asks
  how far the tester got, whether anyone helped and where they heard about the project.
- The README opens with the two ways to try it, and no longer says the release is 0.1.
- Two bugs that the test would have run into are fixed: on FreeCAD 26 a parameter change did not reach the
  model in a project that was reopened, and `set_parameters` failed on a spreadsheet made by hand.
- Checked: PyPI has 0.5.0 with the registry marker in its README, `server.json` matches it, and the MCP
  registry lists `io.github.Amir-Parsian/openfillet-freecad` at 0.5.0.
- The label `plate-test` exists, so the form's reports can be listed.
- Found while preparing the test and fixed since: on FreeCAD 1.0 a drawing made before a model change
  could show the old dimensions afterwards; drawings now follow later changes there too. On FreeCAD 26.3,
  `python tests/scripted_model.py --record` and the test `test_panel_shows_screenshots` failed; both run
  there now. The test page still asks for the drawing last, because it is the request that saves time.

Not done, and not checked:

- **No run with a real model.** The task passes with the reference solution and with the scripted
  conversation, on FreeCAD 1.0 and 26.3. Whether a model passes it is what the owner's runs in step 3 find
  out.

For the owner, in this order:

1. **Release 0.6.0.** It is the campaign's version and the first with the plate test. The version, the
   changelog and the [release notes](release-notes-0.6.0.md) are ready: tag `main`
   ([releasing.md](releasing.md#each-release)), which publishes to PyPI, then publish the registry entry
   ([releasing.md](releasing.md#the-mcp-registry-listing)). After 0.6.0, fixes go out as patch releases
   and new features wait on `main` until the pilot has passed.
2. **Topics: done** on 31 December: the description in the order of
   [what to call it](#what-to-call-it) and the topic `text-to-cad` (in place of `step`) are live.
   [launch.md](launch.md#repository-metadata) has the commands to change them.
3. **Your own live runs**, before anyone else's. With a hosted model and with one local model, three times
   each:

   ```bash
   openfillet bench --task plate-widen --profile YOUR_PROFILE --repeat 3 --allow-remote --out plate-runs
   ```

   Keep `plate-runs/`: the report names the model, the transcripts show every retry, and a failed run is
   material for the thread. For the local model write down the quantization, the context size and the
   hardware.
4. **The call for testers.** Open the issue from [the draft below](#the-call-for-testers-issue) and pin
   it.
5. **The forum thread**, from [the draft](#freecad-forum). If none of your own runs passed, post it as a
   call for troubleshooting, with the failure, and hold the video.
6. **A dated screenshot** of GitHub's traffic page, and the search audit's numbers, in the workbook.

## Calendar

| Week in 2027 | Focus | Main activity | Evidence or decision |
|---|---|---|---|
| 4–10 Jan | Prepare, open the thread | Release with the test kit. Own live runs with a hosted and a local model. Open the call for testers and the FreeCAD forum thread. | Own results for two models; the thread is open |
| 11–24 Jan | Pilot | The first five independent attempts. After each, fix the first thing that failed; release a patch if testers need it. | Three of five unassisted verified edits |
| 25–31 Jan | Demonstrate | Record one uncut live run of the three requests and publish it on YouTube. Report the pilot's results in the thread. | 10 attempts, 5 edits, 1 repeat; set the later targets |
| 1–7 Feb | Search | Link the test page, the README and the video to one another. Repeat the search audit. | A dated search log |
| 8–14 Feb | A second audience | r/FreeCAD if its rules allow it; otherwise a small setup session for people from the thread. | Compare attempts per hour with the forum |
| 15–21 Feb | Developers | Show HN, if a cold install has passed on Linux, macOS and Windows. Otherwise fix the install and test it again. | One launch, or a documented fix |
| 22–28 Feb | MCP | Try the registry entry in a client. Write a page for "FreeCAD MCP server" with a working client configuration and a read-only measuring example. Propose a listing in a curated list if eligible. | Review February |
| 1–7 Mar | Addon Index | Compare the add-on with the current rules ([addon-index.md](addon-index.md)). Ask for review only when no gap is left. | A submission, or a list of gaps |
| 8–14 Mar | A second part | Publish a second example, taken from what testers asked for. | One example with its file |
| 15–21 Mar | An independent look | Only with a tester's agreement to a user story: invite one FreeCAD educator to test it, and offer FreeCAD News a tutorial on checking an AI-edited model. | One invitation, or a maintainer-run example |
| 22–28 Mar | Repeat what worked | The most productive channel again, with a new example. Ask earlier testers once about a second part. | Verified edits per hour, by channel |
| 29 Mar–3 Apr | Review | Repeat every search. Publish results and limits. Choose the next two channels. | The April targets |

If the week has four hours, keep the forum thread, the live run, fixes and follow-ups. Drop the extra
pages, the outreach and the secondary channels.

## When to widen distribution

Wait for three of the first five independent testers to pass without help, plus a clean install and a
download link that works. If fewer pass, fix the most common failure and ask five more people. Stop all
promotion while a problem that loses someone's work, or sends data without consent, is open.

| What you see | What to do |
|---|---|
| Fewer than 3 of 5 unassisted pilot edits pass | No wider posts. Watch the first failure, change one instruction or fix one bug, then find five new testers. |
| Two posts bring no live attempt | Check the links, ask one reader to try the setup. If the channel still brings nothing, give its next slot away. |
| 10 first edits older than 21 days, fewer than 2 repeats | Ask what stopped a second part. Build one tutorial around the most wanted part before adding a channel. |
| A channel brings 3 verified edits | Compare edits per hour with the other channels. Repeat the strongest with a new part. |

## Counting

The [report form](https://github.com/Amir-Parsian/openfillet/issues/new?template=plate_test.yml) makes one
issue per tester with the label `plate-test`, so the counts can be read from the issue list.

- **Live attempt**: someone who is not the maintainer sent the first request to a real model. Installing
  only, or watching the sample project, is not an attempt; note those separately.
- **Verified first edit**: the tester reports that the file reopened and passed: the output of
  `bench --check`, or the measurements. Count an edit that needed help, but not towards the pilot's three
  of five.
- **Repeat user**: the same person reports a different part, 7 to 21 days after their first verified edit.
  No reply means no repeat. To compare rates, use only first edits older than 21 days.
- **Source**: the tester's own answer to "where did you hear about it", with *unknown* allowed. Write down
  the hours spent per channel, including outreach that brought nothing.

Once a week: the three counts, a snapshot of GitHub's 14-day visitors and clones (don't add overlapping
windows), and once a month the search audit. The counts understate use; they say nothing about installs
or market share. Keep keys, private drawings, contact details and raw transcripts out of the workbook.

## Channels

- **FreeCAD forum.** Search for an existing thread first. Post in the add-on category, as the maintainer,
  with the FreeCAD version, the files and the checks. Ask which dimension or feature failed. Come back to
  the same thread with fixes.
- **YouTube.** Open on the finished plate changing width. The uncut run is the reference; mark every cut in
  a shorter version. Requests and files in the first lines of the description, captions, and chapters for
  setup, the live calls and the measuring.
- **r/FreeCAD.** Read the rules on self-promotion on the day; ask the moderators if they are unclear. Show a
  FreeCAD problem, not an announcement, and don't copy the forum post.
- **Show HN.** Write the title, the text and every reply yourself, with no AI-edited text: the rules ask for
  that. Link a repository that runs, explain where it came from, one trade-off and one failure people can
  reproduce. Never ask for votes or comments.
- **MCP.** The registry entry is live. A listing in a curated list comes after a tested client workflow.
- **Waiting:** LinkedIn (launch.md has a draft for the scripted film; say in its first sentence that the
  replies are scripted), FreeCAD educators and FreeCAD News.

On the day of a post: install once more from scratch, open every link, stay for the first two hours. Put
recurring fixes in one pinned issue. After 24 hours answer what is open; after 72 hours say in the same
thread what failed and what changed.

## Drafts

For the maintainer to post in their own words. Fill every bracket with what happened; a post without your
own result is not ready. Say "live" only of a run with a real model.

### The call for testers issue

Title: **Try the plate test and report how it went**. Label: `help wanted`. Pin it.

> The plate test is two requests to your own model: make a plate with four holes, then widen it by 20 mm.
> The holes should still be 10 mm from the edges, and the model should still be editable. The page with
> the requests, what a passing file measures and a one-command check:
> [docs/plate-test.md](https://github.com/Amir-Parsian/openfillet/blob/main/docs/plate-test.md).
>
> If you have FreeCAD and 20 minutes, please try it and report with the
> [plate test form](https://github.com/Amir-Parsian/openfillet/issues/new?template=plate_test.yml). A
> report of where it broke is as useful as a pass, and so is one that stops at the installer.
>
> OpenFillet has only been used by hand on Linux, so Windows and macOS are the most useful, and so is a
> local model through Ollama. Remove API keys from anything you paste.

### FreeCAD forum

Title: **Can an AI copilot widen this plate and keep the hole offsets? Looking for five testers**

> I maintain OpenFillet, an open-source (MIT) AI copilot that uses FreeCAD as its engine. You describe a
> part, and it builds it through FreeCAD's own features, so what you get is a Part Design model you can
> open and edit. It works with a hosted model or a local one through Ollama, and it asks before anything
> is sent to a service that is not on your computer.
>
> I'm looking for five people to try one small test and tell me where it breaks. Two requests: make an
> 80 × 50 × 6 mm plate with four 5 mm holes 10 mm from the edges, then widen it to 100 mm. The check is
> yours to make in FreeCAD: are the holes still 10 mm from the edges, and when you set the width to 120
> yourself, do they follow?
>
> The requests, what a passing file measures, reference FCStd files and a one-command check are here:
> https://github.com/Amir-Parsian/openfillet/blob/main/docs/plate-test.md
>
> My own runs with OpenFillet [version] and FreeCAD [version] on [system]: [hosted model and version]
> passed [n] of 3; [local model, quantization, context size, hardware] passed [n] of 3. [The first failure
> I saw, in one sentence.]
>
> It has only been used by hand on Linux, so I'm most interested in Windows and macOS. If you try it,
> please use the form linked on that page, or reply here with your FreeCAD and OpenFillet versions, system,
> model, and the first step that failed, or the measurements if it worked. Please leave out keys and
> private drawings.

### YouTube

Title: **FreeCAD text-to-CAD with OpenFillet: can an AI widen a four-hole plate and keep the offsets?**

> One uncut run: two requests build a plate and widen it by 20 mm, then I reopen the FCStd file in FreeCAD
> and check the 10 mm offsets, and set the width to 120 by hand to see whether the holes follow. A third
> request makes the dimensioned drawing.
>
> Requests, files and the check: https://github.com/Amir-Parsian/openfillet/blob/main/docs/plate-test.md
> Model: [name and version]. OpenFillet [version], FreeCAD [version]. Attempts before this take: [n].
> To repeat it you need FreeCAD and a model of your own, hosted or local. The sample project in the app is
> a scripted demo and needs neither.

### Follow-up, once, seven days after a first edit, only to testers who agreed

> Thanks for trying the plate. Have you used OpenFillet on a different part since? A sentence on the task
> and on what worked or got in your way would help. No file needed, and I'll ask before sharing anything
> you send.

A second part for testers who have none of their own: a 60 mm disc with six equally spaced holes on a
40 mm bolt circle; raise the count to eight, keep the diameter, and check that the pattern is still
editable.

## Baseline on 31 December 2026

- **GitHub search, forks excluded** (the first version's audit): first by name; 23rd of 24 for "FreeCAD
  copilot"; not in the first 200 for "FreeCAD AI" or "FreeCAD MCP"; not among the 16 results for "FreeCAD
  text-to-cad".
- **Web search**: in the first ten results for none of "FreeCAD AI copilot", "FreeCAD MCP server", "open
  source text to CAD FreeCAD" and "FreeCAD AI local LLM Ollama". Run the same four in the same search
  service each month, and count project pages and directory listings separately.
- **The repository**: created 30 November 2026; no stars, one fork; five releases, the latest 0.5.0 on
  29 December; no replies yet on the three open calls for testers (#27 macOS, #28 Windows, #30 benchmark
  results).
- **Registries**: PyPI 0.5.0; the MCP registry lists the server at 0.5.0.
