# Working in this repository

Setup, test commands and what a change needs are in [CONTRIBUTING.md](CONTRIBUTING.md).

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
