# CADGenBench

[CADGenBench](https://github.com/huggingface/cadgenbench) is a public benchmark by Hugging Face and Mecado
that scores AI-made mechanical parts against private ground truth on a leaderboard
([Space](https://huggingface.co/spaces/HuggingAI4Engineering/CADGenBench)). It is tool-agnostic: any system
that writes STEP files can take part. OpenFillet has an adapter that runs its samples and packages a
submission. **Nothing has been submitted**, and this page has no scores: the owner runs it with API keys
and uploads the zip.

## What the benchmark is

Facts below come from the benchmark's repository (README, `docs/benchmark/submission.md`,
`docs/metrics.md`, `src/cadgenbench/baseline/package.py`), the input dataset and the code the leaderboard checks
uploads with (`submit.py` in the Space), read in January 2027. Check them again before submitting: the contract may change.

- **81 samples**: 49 *generation* (build the part from an engineering drawing, `input.png`) and 32
  *editing* (apply a described change to `input.step`).
- **Inputs** are public in the dataset
  [`HuggingAI4Engineering/cadgenbench-data`](https://huggingface.co/datasets/HuggingAI4Engineering/cadgenbench-data):
  one folder per sample (`101`, ..., `250`) with `description.yaml` (`description`, `task_type`,
  `input_files`, `input_type`), the drawing(s) for generation, or `input.step`, `edit_description.txt`,
  `input.mesh.npz` and `renders/` for editing. Generation prompts are mostly just "Reproduce the geometry
  as accurately as possible from the drawing": the drawing carries the information.
- **Ground truth is private**; only the leaderboard scores.
- **Scoring**: a validity gate (well-formed, watertight B-rep that meshes into a closed manifold; failing
  it scores 0), then `cad_score = 0.4 shape similarity + 0.4 interface match + 0.2 topology match` for
  generation (editing renormalises shape similarity against the unchanged input). The candidate is aligned
  rigidly (rotation and translation, never scale) to the ground truth before scoring.
- **Submission**: a zip with a top-level `meta.json` (`submitter_name`, `submission_name`, `agent_url`,
  `notes`, `agree_to_publish`) and one folder per sample containing `output.step` (or `output.stp`). A
  folder without a candidate scores 0. The folders must be exactly the dataset's 81 samples: **a zip of only some
  samples is rejected**. `notes` holds at most 500 characters. Upload on the Space's **Submit** tab; rows are published as
  *unvalidated* until the maintainers review the method.
- **Recommended pose**: bounding box centred on the origin, longest extent along X, then Y, shortest along Z.

## The adapter

```bash
# 1. Download the public inputs (about 81 folders; the PNG and STEP files are in Git LFS)
pip install -U huggingface_hub
hf download HuggingAI4Engineering/cadgenbench-data --repo-type dataset --local-dir cadgenbench-data
#   (older huggingface_hub: huggingface-cli download ... same arguments)

# 2. Check that the samples load (no FreeCAD or key needed)
python -m openfillet bench --cadgenbench cadgenbench-data --list

# 3. Run them with a vision-capable model profile (needs FreeCAD and the provider's API key)
export ANTHROPIC_API_KEY=...
python -m openfillet bench --cadgenbench cadgenbench-data --profile anthropic --jobs 2 --allow-remote \
  --out cgb-results --submitter "Your Name" --submission-name "OpenFillet (claude-...)"

#    a few samples first:  --task 101 --task 201     only one family:  --category generation
#    add --estimate to see what it would cost, and --budget USD to limit it
```

What it does, per sample:

1. Each sample becomes an ordinary benchmark task in a generated suite (`cgb-results/suite/`, tier
   `cadgenbench`, category `generation` or `editing`), so isolation, time limits, transcripts,
   `--record`/`--replay` and the reports work as for the built-in tasks.
2. Generation: the drawing(s) are sent as images with the prompt (the model must accept images; the run
   records a warning otherwise). Editing: `input.step` is imported into the document first.
3. The prompt adds the sample's description and short instructions: one solid, millimetres, the
   recommended pose for generation, keep the part in place for editing, leave only the result visible.
4. After the run the harness exports the visible solids to `output.step` (task key `"export"`), exactly
   as a user's download would be. The model does not have to export anything itself.
5. Local checks approximate the validity gate only: at least one solid, valid closed B-rep, and an
   `output.step` that reads back as a valid solid. `report.md` therefore shows a local *validity rate*,
   not the CAD Score.
6. Packaging, per profile:

```
cgb-results/
  report.md, report.html, results.json      the usual benchmark reports (validity rate per family)
  runs/<profile>/<sample>-1/                 transcript, model.FCStd, files/output.step, ...
  cadgenbench/<profile>/                     the submission folder: meta.json + <sample>/output.step
  cadgenbench/<profile>.zip                  the same, zipped as the Space expects
  cadgenbench/<profile>.runs.json            local metadata per sample: status, validity, steps, tokens, cost, time
```

Only repeat 1 of each sample is packaged (no best-of-n selection). Samples whose run produced no geometry
get an empty folder, which the leaderboard scores as 0.

After packaging, the command checks the zip against the leaderboard's own rules and lists what it would reject:
missing samples, empty names, no consent to publish. `--package-only` makes the submission again from the runs in
`--out`, for other names or the consent, without calling a model.

`meta.json` has `agree_to_publish: false` unless you pass `--agree-to-publish`; the leaderboard rejects
the zip until it is true. `submitter_name` defaults to your user name, `submission_name` to
"OpenFillet (<model>)" and `agent_url` to this repository.

## Submitting (the owner's steps)

1. Run step 3 above with the model to submit. One full run is 81 model sessions with images; budget
   accordingly: `--estimate` guesses $95 for Claude Opus 5.6 ($23 to $379) and $47 for Sonnet 5.6 ($11 to $190), before
   any run has been measured. `--budget USD` sets a limit, but a submission needs all 81 samples.
2. Optional local self-check with the benchmark's own validity gate (needs Python 3.12 and the
   `cadgenbench` package from its repository):
   `python cadgenbench-data/sanity_check_submission.py cgb-results/cadgenbench/<profile>/101/output.step`
3. Package again with the names and the consent: the command of step 3 above without `--profile`, plus
   `--package-only --agree-to-publish`. It calls no model, and should list nothing the leaderboard would reject.
4. Upload `cgb-results/cadgenbench/<profile>.zip` on the **Submit** tab of the
   [leaderboard Space](https://huggingface.co/spaces/HuggingAI4Engineering/CADGenBench). The Space validates
   it, scores it and publishes an unvalidated row with a per-submission report.
5. For the validated tier, the benchmark's `docs/benchmark/validation.md` describes the review (methodology
   evidence sent to the maintainers). Keep `cgb-results/` (transcripts and models) as that evidence.
6. Add the leaderboard score, the date and the model to [results.md](results.md).

## Limits and open points

- No real model has run it, and nothing has been scored. In January 2027 two real samples (101, a drawing, and 218, an
  edit of a STEP part) went through the whole path with a scripted stand-in model, and the benchmark's own validity
  gate accepted both `output.step` files (valid and watertight; not the right shape for 101, since the stand-in can't
  read a drawing). The other 79 samples have not been tried.
- Drawings are the whole input for generation, so results depend heavily on the model's vision. The copilot
  can look at its own model (`capture_view`), which helps it compare with the drawing.
- Editing samples also ship `renders/` of the start part; the adapter does not send them (the model can
  inspect the imported part with its tools). Adding them as images is a one-line change in
  `openfillet/bench/cadgenbench.py` if it helps.
- `description.yaml` is read with a small built-in parser (OpenFillet uses only the standard library);
  it covers the keys and styles the dataset uses. An unexpected file stops with a clear error.
