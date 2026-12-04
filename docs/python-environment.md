# Reproducible Python environment

The supported locked environment is CPython 3.14 on Linux (tested on x86-64).
Install that interpreter with venv/ensurepip support using the host's normal
system setup. The bootstrap refuses another Python minor before creating or
changing an environment. It does not install Python, system packages or Docker.
Run only on an idle development host, never during a measurement.

From a fresh checkout:

```sh
python3.14 scripts/bootstrap.py
```

The script resolves paths from its own checkout, creates an isolated `venv`,
installs every runtime/test dependency from `requirements.lock` with
`pip install --require-hashes --only-binary=:all:`, checks `pip freeze --all --exclude pip` for an
exact normalized name/version match, runs `pip check`, and runs the Docker-free
suite. Only wheels are accepted, so source builds cannot introduce unlocked
build dependencies. A platform without the locked wheels fails explicitly.
The venv's seed pip is installation tooling and is explicitly excluded from the comparison;
pip also hides the `argparse` backport installed by nsenter; the script checks
all distribution metadata as well, so this package and any extras remain checked.
pip-tools is used separately and is not installed in the application environment.
The locks are resolved for Linux/Python 3.14 and contain no environment markers;
unsupported requirement syntax is refused rather than silently ignored.
Hashes cover accepted distribution files; the lock does not pin the OS,
interpreter patch release, container images or historical measurement environments.

An existing isolated Python 3.14 venv can be reused if it already matches the
lock. Drift or extra packages are refused before installation changes it. Move an old or contaminated `venv` aside before bootstrapping
again. The script never deletes it. Inspect an existing install without
installing or running tests:

```sh
python3.14 scripts/bootstrap.py --check
```

## Updating dependencies

Edit `test-requirements.txt` (and, for the engine, its included
`pip-requirements.txt`); these remain the human-edited dependency sources.
Generate the lock on Python 3.14, from this repository root, in a separate tool
environment:

```sh
python3.14 -m venv /tmp/bgperf-lock-tools
/tmp/bgperf-lock-tools/bin/python -m pip install pip-tools==7.6.2
/tmp/bgperf-lock-tools/bin/pip-compile --generate-hashes --allow-unsafe \
  --strip-extras --no-emit-index-url --no-emit-trusted-host --no-header \
  --pip-args='--only-binary=:all:' --output-file requirements.lock \
  test-requirements.txt
```

Without `--upgrade`, pip-compile retains existing transitive pins where possible.
Use `--upgrade-package NAME` for a deliberate transitive update. Review the lock,
bootstrap a fresh environment, run the suite, and commit the source and lock
together. Do not hand-edit hashes or generate a replacement with `pip freeze`.
Do not commit private index URLs or credentials. Package downloads need network
access, or a separately supplied cache of the matching wheels.

## Local Git quality gates

[Bounded local review and validation receipts](local-delivery-checks.md) supplies
the prepare/review/validate workflow. Hooks reuse successful exact-state checks
for at most 24 hours; guard, environment and push-safety checks remain fresh.

Ordinary Git checks and environment bootstrap require readable Linux procfs
and refuse an actively held measurement reservation. They do not inspect Docker,
require a Docker daemon, or treat another agent's running containers as a
measurement reservation. Stale lock files and unlocked descriptors do not block.

The explicit idle check (`scripts/quality_gate.py --guard-only`) additionally
checks for running `bgperf_` containers and requires reachable local Docker.
Measurement admission and Docker-dependent checks retain that stricter check.
`--locks-only` checks reservations without contacting Docker. No containers are
stopped or removed by either check.

If the explicit idle check fails Docker inspection, it retains the last 2,000 characters of its
diagnostic and stops before installation or tests. A socket permission denial
can mean the current execution sandbox cannot reach Docker even when host-side
commands work. For a sandboxed coding agent, request approved host execution
for the complete Docker-dependent operation, including its
child processes. Check the reported cause first: an unavailable daemon and a
permission denial require different remedies. Neither a refusal nor a generic
nonzero exit establishes host load or a broken Python environment. Keep the
guard enabled and retain failed check reports; no automatic retry or repair
is performed.

The suite includes a static lint, `tests/test_lint.py`, so every place that
runs the suite enforces it: bootstrap, the hooks and the hosted workflow. It
runs the locked `ruff` over the tracked files with the scope in `ruff.toml`:
pyflakes, syntax errors, stale `noqa` comments, and three bugbear rules whose
findings here were real (B005, B017, B026; see `ruff.toml`). No style rules and
no formatter. An import that looks unused only
because another module reads it through this one (`runtime.X` in
`run_lifecycle.py`, or a test patching it) is written `name as name`, which
marks it as a deliberate re-export. Run `venv/bin/ruff check` for the same
result outside pytest.

`tests/test_types.py` type-checks the tracked files with the locked
`basedpyright` (`standard` mode, `pyrightconfig.json`) against the committed
`.basedpyright/baseline.json`, which grandfathers the diagnostics that existed
when the check was introduced. A diagnostic outside the baseline fails. So does
a baseline entry that no longer occurs: remove fixed entries in the same
change. basedpyright rewrites whatever baseline it is given whenever an entry
goes stale, so the test gives it a temporary copy. The test passes the
tracked file list and the suite's interpreter (`--pythonpath`) explicitly, so
it does not depend on a `venv/` in the checkout it runs from;
`pyrightconfig.json` deliberately names no venv, since basedpyright refuses
to run when a named one is missing. A bare `basedpyright` run reads the
config's include list, which also picks up untracked files, and resolves
imports from whatever Python it finds unless given
`--pythonpath venv/bin/python`. It can only remove fixed entries from the
committed file; only `--writebaseline` adds entries. To change the baseline
deliberately, run
`ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py --write-baseline`,
which uses the test's own file set and interpreter, and review the diff. The
script refuses without the variable. In Claude Code, a PreToolUse hook
(`scripts/baseline_write_guard.py`) also denies any command that carries
`--writebaseline` or `--write-baseline` without `ALLOW_BASELINE_WRITE=1` in
it, so grandfathering a diagnostic is always stated rather than incidental. A
commit message that cites the flag needs the variable in it too.

Bootstrap enables this checkout's tracked `.githooks/`. `--check` only verifies
an existing environment. Pre-commit runs this repository's locked Docker-free
suite and `git diff --check` for staged and unstaged edits. Stage the complete
reviewed change before committing: tests exercise the working tree.

Pre-push also runs `scripts/sink_go_test.sh` when outgoing `sink/` files change.
New refs conservatively include the whole sink tree. The pinned toolchain runs
Go vet and race tests in local Docker; set a writable `GOMODCACHE_DIR` if the
default cache location is unavailable.

Pre-push requires every non-deletion tip to be the checked-out HEAD, with a clean
tree and index, including untracked files, so tests cover the pushed code. Whitespace checks cover
current edits, preserving historical fixture whitespace. Unknown remote objects
refuse change selection: fetch them explicitly before retrying. Deletion-only
pushes still run the suite. Docker-dependent checks use only local Unix
sockets and ignore remote Docker contexts. Hooks do not launch benchmarks or authorize pushes.

Linked worktrees also require their own bootstrapped venv. Install hooks with
bootstrap in every clone; Git does not enable them on clone.
Agent commits use the same hooks; no `--no-verify` without operator approval.
Historical cross-repository guard validation is preserved in the
[cleanup record at lab cd2d9e9](https://github.com/jopietsch/second-looks-lab/blob/cd2d9e98e159b4467a6e8fc7ba26f28fba1ca6c7/docs/infrastructure-cleanup-plan.md#4-local-quality-gate-in-git-hooks).

## Hosted quality checks

The [quality workflow](../.github/workflows/quality.yml) defines the engine's
checks for pushes, pull requests and manual dispatch on a standard GitHub-hosted
Ubuntu 24.04 runner. Once published, it uses the existing Python 3.14 bootstrap
to install hashed wheels, verify the locked inventory/freeze, run `pip check`,
enable hooks and run the Docker-free suite. The runner needs readable Linux procfs for reservation checks;
Docker-dependent sink checks additionally need a local Docker daemon. There is no separate
CI Python installation script, and the pip download cache is keyed by the lock;
each job creates a fresh venv.

The hosted job removes only its disposable runner image's system Git LFS
filter defaults before the inert source tests. This repository uses no LFS
objects. Source preparation still refuses inherited filters, and tests of
fixture-created local/global filters remain enabled. Identity fixtures declare
their CPU topology explicitly rather than assuming the runner has six CPUs.

Incoming whitespace is checked against the push's previous commit or the pull
request's base. The pull request tests the checkout action's default merge
revision. A force-push predecessor absent from the fetched history is fetched
explicitly; failure to retrieve it fails the check. New refs and manual runs
check only the current commit's whitespace, preserving legacy fixtures, and
conservatively run the entire sink suite.

Existing refs run `scripts/sink_go_test.sh` when `sink/`, `sink.py`, the sink
runner or this workflow changes. It runs Go vet and race tests using the same
digest-pinned toolchain image as the sink recipe; its module cache lives under
the runner's temporary directory. No daemon image is built and no benchmark
runs. Python checks run on every event regardless of sink selection.

The workflow uses immutable action commit pins, a read-only contents token,
checkout without persisted credentials, no private repository bindings or
secrets, a 20-minute job limit and cancellation of superseded runs on the same
ref or pull request. It uses `pull_request`, never `pull_request_target`, and
no self-hosted or measurement runner. Local hooks remain required. Publishing
the workflow activates hosted execution; changing repository Actions settings
or branch-protection requirements is a separate operator action.

For action inputs and workflow semantics, see the official
[checkout](https://github.com/actions/checkout/tree/v7.0.1),
[setup-python](https://github.com/actions/setup-python/tree/v7.1.0) and
[workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
documentation. Update action SHA pins and version comments together after
review; Python dependencies continue to use the lock update process above.
