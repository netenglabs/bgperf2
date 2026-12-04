# Static checks: lint and type baselines in the quality gate

Status: proposed
Strand: Engineering
Updated: 2026-12-03
Next: S1, measure ruff's default rules and basedpyright over the tree, and choose whole-tree or changed-files gating from the counts.
Blocked on: none
Done when: `scripts/quality_gate.py` and `.github/workflows/quality.yml` run ruff and a read-only basedpyright check; no new lint finding or type diagnostic can land; no runtime-crash-shaped diagnostic is grandfathered; and a bare basedpyright run cannot silently rewrite the committed baseline.

The gate today runs `git diff --check`, the lock guard, the environment check,
the full pytest suite and the sink's Go checks. Nothing reads Python statically,
so an unused import, an undefined name in a rarely taken branch, or an
`Optional` dereferenced without a check reaches a run before anyone sees it.
This plan adds the two cheapest static readers, scoped so that the existing
7,000-line modules do not need restyling to get there.

## Steps

| Id | Step | Acceptance | Status |
| --- | --- | --- | --- |
| S1 | Probe. Add `ruff` and `basedpyright` to the locked dev requirements. Count ruff's default-rule findings (`ruff check --statistics`) and basedpyright `standard`-mode diagnostics over the tracked Python. List the crash-shaped subset separately: `reportOptionalSubscript`, `reportOptionalMemberAccess`, `reportOptionalOperand`, `reportPossiblyUnbound`, `reportIndexIssue`. Record the counts in this plan, then pick the S2 scope: whole-tree if the ruff findings can all be fixed without changing behaviour, otherwise changed-files. | counts recorded here; the lock and `bootstrap.py --check` pass | [ ] |
| S2 | Ruff in the gate, with the default rules only and no formatter. Whole-tree: fix every finding in one commit that changes no behaviour, and the full suite stays green. Changed-files: `quality_gate.py` lints the Python files changed against the merge base, and an existing finding in a touched file is fixed by whoever touches it. Add the same check to the CI workflow. | a test in `tests/` shows the gate going red on a planted unused import and green without it; the CI workflow runs it | [ ] |
| S3 | A basedpyright baseline. Commit `.basedpyright/baseline.json` from S1's run. The gate runs basedpyright with `--baselinefile` pointing at a temporary copy, so the gate never writes the committed file. Add a check that fails when the baseline holds any of the crash-shaped diagnostics: fix those first, since in a similar codebase 2 of 14 were reachable crashes. Add a second check that fails when the committed baseline has entries the current run no longer produces, so the baseline only shrinks. | tests: a new diagnostic fails the gate; a crash-shaped entry in the baseline fails; a stale entry fails; running the gate leaves the committed baseline byte-identical | [ ] |
| S4 | Guard the baseline against bare runs. basedpyright rewrites the baseline it was given. Add a `.claude/settings.json` PreToolUse hook that blocks a bare `basedpyright` and points at the gate's read-only invocation. A deliberate rewrite sets `ALLOW_BASELINE_WRITE=1`. Document both in CLAUDE.md next to the code-review rule. | the hook has its own test (blocked, allowed with the variable, unrelated commands untouched, malformed input fails open) | [ ] |
| S5 | **Operator:** review the counts and the first week of gate runs, then close the plan into `docs/python-environment.md`, or select a follow-up (a formatter on new files only, a coverage floor). | decision recorded; plan deleted per "Maintaining plans" | [ ] |

## Notes

- **No formatter in this plan.** Reformatting `bgperf2.py` and
  `measurements.py` would churn thousands of lines, change no behaviour, and
  make every open branch conflict. If a formatter is wanted, apply it to new
  files only.
- **Only default ruff rules.** Widen them later, one rule family at a time, with
  a count for each.
- **The gate stays deterministic and offline.** Both tools run from the locked
  environment with no network access.
- **Legacy osrg-era modules** (`gobgp.py`, `exabgp.py`) get the same rules.
  Where a fix would mean changing behaviour, use a per-line ignore with a
  reason rather than an edit.
