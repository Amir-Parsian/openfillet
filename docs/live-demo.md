# The live demo

The films in [`docs/demo/`](demo/) replay scripted tool calls, and say so. The live demo is the opposite: a real model,
unscripted, in the real app. `tools/demo/make_live.py` types three requests and records what happens:

1. a flat bracket for a 60 kg load, in sizes that are too weak, checked with FEA and changed until its safety factor is 2;
2. the shop drawing, and the price for 1, 10 and 100;
3. the G-code for a Grbl router.

**No live take has been recorded yet.** The recorder was tried with a scripted stand-in only.

The requests are in [`tools/demo/live_film.py`](../tools/demo/live_film.py). The first one gives the sizes to start
from, so the first analysis should fail: CalculiX finds a safety factor of about 0.8 for them. What to change, how
often to check and everything after that is the model's. It can go wrong, and then there is no film.

## Recording one

You need what the other films need ([launch.md](launch.md#the-demo-film)), Gmsh and CalculiX, and a model profile with its
API key.

```bash
# 1. free: the same recording with a scripted stand-in, to check that everything is installed
python3 tools/demo/make_live.py --rehearse

# 2. a live take. It sends the requests to the model's service and costs money, at most about --budget
export ANTHROPIC_API_KEY=...
python3 tools/demo/make_live.py --profile anthropic=claude-opus-5-6 --allow-remote --budget 5
```

A take should cost about $2 with Claude Opus 5.6 (between $0.50 and $8 by the same kind of guess as
[`bench --estimate`](benchmark.md#what-it-will-cost); no take has been measured). At `--budget` the app stops the
model, and the take is incomplete.

Each take is kept in `live-demo/take-<n>/`: the recording, the project with its conversation, and `facts.json`.
`--compose live-demo/take-2` makes the film again without the model. `run_python` is approved without asking during a
take, because nobody is there to answer. The API key is passed to the app in memory and is not written into the folder.

## What keeps it honest

- **Facts come from the tools, not from the model's words.** The safety factors, the price and the files are read from the
  tools' results in the saved conversation and from the folder. The captions quote those.
- **No film of a take that did not work.** The first analysis must fail, the part must change, the last analysis must
  pass with the same load and material, and there must be a PDF, a price and G-code. Otherwise the script says what is
  missing and keeps the take.
- **Takes are counted.** The title card says which take it is, and failed ones count (`live-demo/takes.json`).
- **Nothing is cut out.** Waiting and typing play faster, and the card says by how much.
- **The card names the model**, and Anthropic's fallback to another model is off.
- **A rehearsal can't pass for a live take.** Whether a take was scripted is written when it is recorded; its film says
  "Scripted rehearsal" on both cards and in every caption, and has another file name.

Publish the project folder next to the film if you can: the conversation in it shows every step.
