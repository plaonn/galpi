# Galpi Requirements Baseline (RDD)

This directory holds Galpi's public Requirement Driven Development (RDD) baseline.

## Scope

- [`galpi-baseline.md`](galpi-baseline.md) records only durable requirements confirmed by public repository sources:
  - [`VISION.md`](../../VISION.md)
  - [`VISION.ko.md`](../../VISION.ko.md)
  - [`AGENTS.md`](../../AGENTS.md)
- It does **not** infer feature-level specifications, runtime/protocol constraints, or undocumented historical user decisions.
- Areas without confirmed public requirement sources remain separated under **Unknowns and unpromoted areas** with direct evidence marked unavailable.
- Public examples and verification artifacts stay synthetic; private user conversations, private paths, deployment details, and credentials are never published here.

## Checking locally

Using `plaonn/requirement-driven-development` at pinned commit `57f6b3adc7a95bcc2437b23c2e5d31f58ef5dd53`:

```sh
# Structural validation of the requirement hierarchy
python3 /path/to/rdd.py validate docs/requirements

# Warning-only PR trace consistency check against origin/main
python3 /path/to/rdd.py check-pr \
  --base origin/main \
  --head HEAD \
  --requirements docs/requirements \
  --tests tests \
  --trace pr-body.md \
  --warn
```

Note on `--tests`: `tests` is passed as the literal test directory path. Runtime tests (`runtime/test_*.py`) currently live alongside runtime source files in `runtime/`, so `--tests runtime` is intentionally not passed to avoid treating non-test runtime edits as test changes.
