# Static checks: lint and type baselines in the quality gate

Status: active
Strand: Engineering
Updated: 2026-12-03
Next: S2, ruff's pyflakes and syntax rules over the whole tree, with the 72 unused imports and 90 test-parameter shadowings fixed, in the gate and CI.
Blocked on: none
Done when: `scripts/quality_gate.py` and `.github/workflows/quality.yml` run ruff and a read-only basedpyright check; no new lint finding or type diagnostic can land; the crash-shaped diagnostics outside `tests/` have been triaged; and a bare basedpyright run cannot silently rewrite the committed baseline.

The gate today runs `git diff --check`, the lock guard, the environment check,
the full pytest suite and the sink's Go checks. Nothing reads Python statically,
so an unused import, an undefined name in a rarely taken branch, or an
`Optional` dereferenced without a check reaches a run before anyone sees it.
This plan adds the two cheapest static readers, scoped so that the existing
7,000-line modules do not need restyling to get there.

## Steps

| Id | Step | Acceptance | Status |
| --- | --- | --- | --- |
| S1 | Probe: count ruff and basedpyright findings over the tracked Python from a separate tool environment, as pip-tools is run, without changing the lock; choose the S2 scope. | counts and choice recorded under "S1 results" | [x] |
| S2 | Ruff in the gate, whole tree. Add a pinned `ruff` to `test-requirements.txt` and regenerate the lock (`docs/python-environment.md`, "Updating dependencies"). Configure `select = ["F", "E9"]` and `target-version = "py314"`. Exempt F403/F405 only in files that use star imports, by `per-file-ignores`, each with a reason. In one commit that changes no behaviour, fix every finding: remove the unused imports, rename the module imports that test parameters shadow, and remove the five dead assignments. `quality_gate.py` and the CI workflow run `ruff check` over the tracked files. | a test in `tests/` shows the gate going red on a planted unused import and green without it; the full suite stays green; CI runs ruff | [ ] |
| S3 | A basedpyright baseline. Add a pinned `basedpyright` (it brings a bundled Node wheel into the lock). Commit a config that includes only tracked source, puts `tests/` on `extraPaths` and sets `standard` mode. Commit `.basedpyright/baseline.json`. The gate runs basedpyright with `--baselinefile` pointing at a temporary copy, so it never writes the committed file. Any diagnostic not in the baseline fails, including a new crash-shaped one. A second check fails when the committed baseline holds entries the current run no longer produces, so the baseline only shrinks. | tests: a new diagnostic fails; a stale entry fails; running the gate leaves the committed baseline byte-identical | [ ] |
| S3b | Triage the 207 crash-shaped diagnostics outside `tests/` (types in S1 results). For each, read the code: fix the reachable ones, each with a test that fails without the fix; leave the rest in the baseline. Record the count of real defects found here. | count recorded; each fix has its test; the suite and gate are green | [ ] |
| S4 | Guard the baseline against bare runs. basedpyright rewrites the baseline it was given. Add a `.claude/settings.json` PreToolUse hook that blocks a bare `basedpyright` and points at the gate's read-only invocation. A deliberate rewrite sets `ALLOW_BASELINE_WRITE=1`. Document both in CLAUDE.md next to the code-review rule. | the hook has its own test (blocked, allowed with the variable, unrelated commands untouched, malformed input fails open) | [ ] |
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
