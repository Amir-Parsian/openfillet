# Working in this repository

Setup, test commands and what a change needs are in [CONTRIBUTING.md](CONTRIBUTING.md).

## The model decides, engines compute

OpenFillet is AI-powered, but its analyses come from conventional computational engines that run offline on
the user's machine: FreeCAD for geometry, Gmsh and CalculiX for stress and heat analysis (FEM), OpenFOAM
for flow analysis (CFD), the `dynamics` package for rigid-body motion, an installed slicer, plain Python for
hand calculations. The model chooses an analysis, sets it up through a tool and explains the result. Only the
conversation with the model needs a network.

Keep it that way, also for analyses the product does not have yet (electromagnetics, ...):

- **A solver computes the result, never the model.** Plain Python where that is enough, otherwise an
  established program the user installs, as CalculiX is.
- **It works offline.** No analysis depends on a network service.
- **Say how to install a missing program**, and call an estimate given in its place an estimate.

The engines in use and the rules in full:
[docs/architecture.md](docs/architecture.md#the-model-decides-engines-compute).

## Pushing and CI

Each push and each look at CI costs tokens, so keep both rare.

- **Test locally, then push once.** Run these before pushing, and push when the task is finished, not after
  each step:

  ```bash
  python -m pyflakes openfillet InitGui.py
  python -m pytest -q tests --ignore=tests/freecad
  ```

  Run `tests/freecad` too when the change touches FreeCAD code and FreeCAD is available. If you can't run
  them, say so in the pull request.
- **Don't chase failures your change didn't cause.** If a test fails, check whether it also fails on `main`.
  If it does, report it and carry on with the task; don't fix it on the feature branch.
- **Fix shared breakage on `main` first.** When a test is broken for every branch, it gets one fix, in its own
  pull request. Merge that before starting parallel sessions, and update open branches from `main` afterwards.
- **Don't wait for CI.** No `gh run watch`, `sleep` loops or repeated status checks. After pushing, say what was
  pushed and what is still running, and end the turn. When asked to look at a failure, read only the failed
  jobs: `gh run view RUN_ID --log-failed`.
