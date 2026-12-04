# Static checks: lint and type baselines in the quality gate

Status: active
Strand: Engineering
Updated: 2026-12-03
Next: S3b, triage the 207 crash-shaped type diagnostics outside tests/, fixing the reachable ones.
Blocked on: none
Done when: the suite (and so the hooks, bootstrap and hosted workflow) runs ruff and a read-only basedpyright check; no new lint finding or type diagnostic can land; the crash-shaped diagnostics outside `tests/` have been triaged; and an agent cannot grandfather new diagnostics with `--writebaseline` without saying so.

Before this plan, the gate ran `git diff --check`, the lock guard, the
environment check, the full pytest suite and the sink's Go checks, and nothing
read Python statically. An unused import, an undefined name in a rarely taken
branch, or an `Optional` dereferenced without a check reached a run before
anyone saw it. This plan adds the two cheapest static readers as tests in the
suite, scoped so that the existing 7,000-line modules do not need restyling to
get there. Since S2 and S3, both run in the suite.

## Steps

| Id | Step | Acceptance | Status |
| --- | --- | --- | --- |
| S1 | Probe: count ruff and basedpyright findings over the tracked Python from a separate tool environment, as pip-tools is run, without changing the lock; choose the S2 scope. | counts and choice recorded under "S1 results" | [x] |
| S2 | Ruff, whole tree: pinned in the lock, `ruff.toml` selects F, E9 and RUF100 (stale `noqa`), and `tests/test_lint.py` runs it as part of the suite. The suite already runs in the hooks, bootstrap and the hosted workflow, so neither `quality_gate.py` nor the workflow needed a separate step. See "S2 outcome". | the tree test goes red on a planted unused import; a scope test fails if any tracked `.py` is not linted; the full suite is green | [x] |
| S3 | A basedpyright baseline: pinned in the lock with its bundled Node wheel; `pyrightconfig.json` (`standard`, `tests/` on `extraPaths`); `.basedpyright/baseline.json` with the 1,243 existing diagnostics; and `tests/test_types.py`, which checks the tracked files against a temporary copy of the baseline. It fails on a diagnostic outside the baseline, on a baseline entry that no longer occurs, on a file count different from git's, and if the committed file changes. See "S3 outcome". | tests: a new diagnostic fails (checked by planting one in `stop.py`); a fixed one shrinks the copy and fails; the suite leaves the committed baseline byte-identical; the full suite is green | [x] |
| S3b | Triage the 207 crash-shaped diagnostics outside `tests/` (types in S1 results). For each, read the code: fix the reachable ones, each with a test that fails without the fix; leave the rest in the baseline. Record the count of real defects found here. | count recorded; each fix has its test; the suite is green | [ ] |
| S4 | Guard `--writebaseline`, the one command that can add entries. Add a `.claude/settings.json` PreToolUse hook that blocks a `basedpyright` command carrying `--writebaseline`, and `tests/test_types.py --write-baseline`, unless prefixed `ALLOW_BASELINE_WRITE=1`, and says to review the baseline diff. Document it in CLAUDE.md next to the code-review rule. A bare run needs no guard (S3 outcome). | the hook has its own test (blocked, allowed with the variable, unrelated commands untouched, malformed input fails open) | [ ] |
| S5 | **Operator:** review S3b's defect count and the first week of gate runs, then close the plan into `docs/python-environment.md`, or select a follow-up (more ruff rule families, a formatter on new files only, a coverage floor). | decision recorded; plan deleted per "Maintaining plans" | [ ] |

## S1 results (2026-12-03, ruff 0.17.6, basedpyright 1.40.2, 238 tracked `.py` files)

- **Ruff 0.17's own defaults** now span many style families: 2,618 findings,
  led by UP030 (722), UP032 (565), C408 (393) and I001 (280). Too broad to adopt
  whole, so this plan does not use them.
- **Ruff's classic set** (`E4,E7,E9,F`) gives 982 findings, mostly style:
  - one-line compound statements, E701/E702: 518;
  - imports not at the top of the file, E402: 146;
  - star imports, F403/F405: 121.

  The pyflakes findings that mean something:
  - F401 unused imports: 72, of which 71 ruff can fix;
  - F811 redefinitions: 90, all in `tests/`, all test parameters named like a module import (`recipe`, `source`, `plan`); none hides a test function;
  - F841 dead assignments: 5;
  - one each of F523 (unused `.format` argument, harmless, `monitor.py:201`), F402 and E722.

  That is about 170 mechanical fixes, so S2 gates the whole tree on `F` and `E9`.
- **basedpyright, `standard` mode, with `tests/` on the path:** 1,243 errors in
  tracked files. The two largest groups are `reportArgumentType` (449) and
  `reportCallIssue` (105). The crash-shaped subset is 443, of which 236 are in
  `tests/`:
  - OptionalSubscript 153;
  - OptionalMemberAccess 129;
  - IndexIssue 114;
  - PossiblyUnbound 31;
  - OptionalOperand 14;
  - OptionalIterable 2.

  Two checked by hand were false positives:
  - `comparison_session.py:296`, where `code` is read only after the assignment that sets `finished`;
  - `bgperf2.py:4448`, where `stat` is unbound only if an `IndexError` fires before the first loop iteration, in an error message.

  So the crash-shaped set is baselined and triaged (S3b), not held at zero on
  arrival.
- **The tracked file set needs an explicit config.** Untracked engine copies
  under `.deployments/` are ignored only through `.git/info/exclude`. Ruff
  honours that, but basedpyright analysed them (1,557 files), so S3's config
  must include tracked source only.

## S2 outcome (2026-12-03)

- **Most "unused" imports were not dead.** Of the 72 reported, these were
  live and are now written `name as name`, the explicit re-export form:
  - 17 in `bgperf2.py`: `run_lifecycle.py` reads them as `runtime.X` from the
    engine module, or tests reach them through `bgperf2`. One is imported
    under a different name (`policy_count_failure`), so it carries a
    `# noqa: F401` naming its reader instead. Container
    orchestration has no unit tests, so deleting these would have broken real
    runs with the suite still green.
  - 13 fixture imports in tests, which pytest finds by name.

  The 90 F811 findings were the same fixture imports, seen from the test
  parameters.
- **`base.py` keeps F401 off.** Without an `__all__`, its imports reach every
  adapter through `from base import *`.
- **Deleted, after checking each for attribute access, string-based patching
  and star re-export:** the rest of the unused imports, five dead
  assignments, a redundant local import, and one unused `.format` argument
  (`monitor.py`, same output).

## S3 outcome (2026-12-03)

- **Cost:** about 12 s per suite run for 240 files.
- **Baseline behaviour, measured on a two-file project with 1.40.2:**
  - A run with a baseline present removes the entries of diagnostics that no
    longer occur, rewrites the file, and still exits 0.
  - A run or a `--writebaseline` limited to some files keeps the entries of
    the others.
  - So a bare run can only shrink the baseline. That is the change the suite
    demands anyway, and why S4 guards only `--writebaseline`.
  - Entries match on file, rule and column span, not line number, so edits
    elsewhere in a file do not disturb them.
- **The test passes the tracked file list and the suite's interpreter
  explicitly** (`--pythonpath`), as the lint passes its file list. An
  untracked scratch file cannot fail a commit, a checkout without its own
  `venv/` resolves imports the same way, and the file count has a denominator
  from git. `venv/bin/python tests/test_types.py --write-baseline` rewrites the
  baseline with that same scope.

## Notes

- **No formatter in this plan.** Reformatting `bgperf2.py` and
  `measurements.py` would churn thousands of lines, change no behaviour, and
  make every open branch conflict. If a formatter is wanted, apply it to new
  files only.
- **Widen ruff one rule family at a time**, each with a count and its own
  commit.
- **Lock changes** follow `docs/python-environment.md`. Rebuilding the venv
  after the lock changes is a bootstrap on an idle host.
- **The gate stays deterministic and offline.** Both tools run from the locked
  environment with no network access.
- **Legacy osrg-era modules** (`gobgp.py`, `exabgp.py`) get the same rules.
  Where a fix would mean changing behaviour, use a per-line ignore with a
  reason rather than an edit.
