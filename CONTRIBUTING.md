# Contributing to OpenFillet

Bug reports, ideas, documentation fixes and code are all welcome. You don't need to be a programmer to help:
a part the copilot got wrong, with the request you typed and the model you used, is one of the most useful
things you can send.

## Report a bug or suggest something

Open an [issue](https://github.com/Amir-Parsian/openfillet/issues/new/choose). For a bug, include what
`openfillet --version` and `openfillet --check` print, the model you used, and the steps. Remove API keys and
anything private first; a project's model and conversation may contain more than you want to publish.

## Set up

You need Python 3.8 or newer. FreeCAD is only needed to run the app and the integration tests.

```bash
git clone https://github.com/Amir-Parsian/openfillet
cd openfillet
python -m pip install pytest pyflakes
python -m openfillet            # run the app from the clone (needs FreeCAD)
```

## Run the tests

```bash
python -m pyflakes openfillet InitGui.py
python -m pytest tests --ignore=tests/freecad      # unit tests, no FreeCAD needed
python -m pytest tests/freecad                      # integration tests, run with FreeCAD's Python
```

The integration tests need a Python that can import FreeCAD. The simplest is the environment CI uses,
from conda-forge: `conda create -n fc -c conda-forge freecad pytest`. If you can't run them, say so in the pull
request: CI runs them on FreeCAD 1.0 and the latest version.

The tests of the stress, heat and flow analyses are skipped where their solvers are not installed. CI installs
them and runs these tests too: CalculiX and Gmsh beside FreeCAD (add `calculix gmsh` to the command above),
OpenFOAM in an environment of its own, as [docs/cfd.md](docs/cfd.md#installing-openfoam) describes for conda.

## What a change needs

- **The standard library only.** OpenFillet runs inside FreeCAD's bundled Python, where users can't easily
  install packages. Optional extras (such as `pywebview`) must stay optional.
- **Analyses computed on the user's machine.** The model chooses an analysis and explains it; a solver
  computes it (FreeCAD, CalculiX, OpenFOAM, the `dynamics` package, plain Python), and it works without a
  network. See
  [The model decides, engines compute](docs/architecture.md#the-model-decides-engines-compute).
- **Python 3.8 syntax**, the oldest Python that supported FreeCAD versions bundle.
- **Linux, macOS and Windows.** CI runs the unit tests on Linux for each pull request and on all three
  nightly.
- **A test** that fails without the change, when there is something to test. Tests never call a real model
  service; use the scripted model in `tests/scripted_model.py` or a recorded cassette.
- **Documentation**, when users will notice the change: the README or the page in `docs/`, and a line under
  `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md).

Keep a pull request to one subject, and for a large change open an issue first so we can agree on the approach.

## Where things are

[docs/architecture.md](docs/architecture.md) explains the design and how to add a CAD tool or a model
provider. Some good places to start:

- **A benchmark task**: a JSON file with the request and the checks, plus a reference solution in FreeCAD
  Python. See [docs/benchmark.md](docs/benchmark.md).
- **Benchmark results** for a model that nobody has measured yet ([docs/results.md](docs/results.md)).
- **A model provider preset**, when a service speaks the OpenAI-compatible protocol.

By contributing, you agree that your contribution is published under the project's [MIT license](LICENSE).
