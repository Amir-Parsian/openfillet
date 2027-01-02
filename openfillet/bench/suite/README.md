# Benchmark suite

Tasks, fixtures, reference solutions and custom checks for `openfillet bench`.

- `tasks/<id>.json`: the request (`turns`) and the geometric `checks`; `"tier": "advanced"` marks the
  realistic multi-feature parts and `"tier": "hidden-loads"` parts that have to hold loads the request does not
  name (the rest are `basic`)
- `fixtures/`: start models for edit and measurement tasks (`make_fixtures.py` regenerates them)
- `solutions/<id>.py`: reference solution per task, plain FreeCAD Python; `openfillet bench --solutions` runs them
- `checks.py`: functions for `"type": "python"` checks

It ships inside the package, so `openfillet bench` finds it after a plain `pip install`. The recorded
provider exchanges that CI replays (`--replay bench/cassettes`) stay in the repository's `bench/cassettes/`.

See [docs/benchmark.md](../../../docs/benchmark.md); published pass rates: [docs/results.md](../../../docs/results.md).
