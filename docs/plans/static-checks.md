# Static checks: lint and type baselines in the quality gate

Status: active
Strand: Engineering
Updated: 2026-12-03
Next: S5, **Operator:** from 2026-12-11 (a week of gate runs), review S3b, S7 and S8, then close the plan or pick a follow-up.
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
| S3b | Triage the 207 crash-shaped diagnostics outside `tests/` (types in S1 results). For each, read the code: fix the reachable ones, each with a test that fails without the fix; leave the rest in the baseline. Record the count of real defects found here. See "S3b outcome": 4 real defects, all fixed. | count recorded; each fix has its test; the suite is green | [x] |
| S4 | Guard `--writebaseline`, the one command that can add entries. Add a `.claude/settings.json` PreToolUse hook that blocks a `basedpyright` command carrying `--writebaseline`, and `tests/test_types.py --write-baseline`, unless prefixed `ALLOW_BASELINE_WRITE=1`, and says to review the baseline diff. Document it in CLAUDE.md next to the code-review rule. A bare run needs no guard (S3 outcome). | the hook has its own test (blocked, allowed with the variable, unrelated commands untouched, malformed input fails open) | [x] |
| S6 | S3b's follow-ups: a batch target with `local_address_prefix: null` is refused before the first cell. The other two are dropped, see "S6 outcome". | a test that fails without it; the suite is green | [x] |
| S7 | Sampled triage of the remaining baseline: a seeded random 50 from `reportArgumentType`, `reportCallIssue` and `reportAttributeAccessIssue`, outside `tests/`, classified as in S3b. Fix what is real; record the rate and whether a full triage is worth it. | sample, seed and rate recorded; each fix has its test | [x] |
| S8 | Probe ruff's bugbear family (`B`): count findings by rule without changing the gate, read each one in the bug-shaped rules, and adopt only rules whose findings were real, fixed in the same change. | counts and the adopted rules recorded; a planted case per adopted rule fails | [x] |
| S5 | **Operator:** after S6–S8 and about a week of gate runs (watch for diagnostics that look new only because an edited line moved their column), review S3b's defect count and S7's rate, then close the plan into `docs/python-environment.md`, or select a follow-up (more ruff rule families, a formatter on new files only, a coverage floor). | decision recorded; plan deleted per "Maintaining plans" | [ ] |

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
  from git. `ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py
  --write-baseline` rewrites the
  baseline with that same scope.

## S3b outcome (2026-12-03)

Four read-only reviewers classified the 207 diagnostics in four groups by
file. Each was told to build the triggering input where the code is pure,
rather than argue unreachability. Every claimed defect was then checked
against the code and reproduced by a test that fails without its fix.

| Class | Count |
| --- | --- |
| Real defect, fixed | 4 |
| Real, but only on an already-failing path (a worse error message) | 2 |
| Not a runtime issue (the checker merged a dict's value types) | 68 |
| False positive (an invariant the checker cannot follow) | 133 |

The four defects:

- **`controller_idle_percent` (`bgperf2.py`), a hidden busy host.** mpstat
  follows the locale. Under a comma-decimal locale (en_DK, de_DE, fr_FR) the
  idle regex failed and the sampler thread died on its first sample, so
  `min_idle` stayed at its starting 100. By design that reads as "no
  host-load finding" (`host_evidence()`), so a saturated controller went
  unreported. (First written up here as "a wrong result, measured by
  nothing"; S6 corrected that.) Never hit on this host (en_US). mpstat now runs under
  `LC_ALL=C`, and an unreadable sample is skipped with one warning. Tests:
  `tests/test_controller_idle.py`.
- **`--local-address-prefix` /31 or /32, a late crash.** `gen_conf()` puts
  the default target below the broadcast address, which a /31 or /32 lacks.
  So `bench` raised a TypeError after it had already removed the previous
  run's containers. At /30, or with host bits set (`10.10.0.4/29`), the default
  target rendered on the monitor's address. `check_local_address_prefix()`
  computes the same defaults and refuses only those two outcomes, so explicit
  `--target-local-address`/`--monitor-local-address`, and prefixes such as
  `10.10.5.0/16` whose defaults differ, run as before. (S4's review caught a
  first version that refused every prefix over /29 and any host bits.) It runs
  at every entry point that generates a scenario: `bench` and `config` without
  `-f`, and batch before the first cell, skipping targets that name a scenario
  `file`. The triage report also claimed IPv6 prefixes lacked a broadcast
  address. netaddr 1.3.0 gives them one, so they never crashed there. They
  are refused anyway, before containers go: the flag is documented IPv4 and
  its addresses double as 32-bit BGP router IDs. Unreadable explicit
  addresses are refused by name rather than as a netaddr traceback.
  Tests: `tests/test_local_address_prefix.py`. The diagnostic at the
  `broadcast - 1` line stays in the baseline: the guard runs earlier, at the
  entry point, where the checker cannot see it.
- **`scripts/push.py` and `scripts/sink_parity_check.py` under `-OO`.**
  `__doc__.split(...)` failed at startup when docstrings were stripped.
  Nothing here runs them that way. Test: `tests/test_scripts_optimized.py`.

Also found: `tests/test_types.py` misread its own report when the baseline
shrinks, because basedpyright prints an `updated ...` line before the JSON. So
the stale-entry case reported a missing venv. The toy-project test now covers
that path.

The error-path pair is `comparison_pressure.py:65-66`: a missing
`MemAvailable` or `some avg10` line still raises the intended `ContractError`,
but with a message about `NoneType` rather than the missing field. Left as is.

Two caveats for S5:

- Most false positives were reasoned from the code, not run; only the
  defects and a handful of false positives were constructed.
- The two defects that mattered (a busy controller going unreported, and a
  crash after containers are removed) were out of the unit suite's reach: it
  does not run the mpstat sampler (`tests/test_controller_threads.py` says so)
  and no test used a subnet smaller than /28.

S4 notes:

- The hook lives in `scripts/baseline_write_guard.py`, not `.claude/hooks/`.
  basedpyright auto-excludes `**/.*` even for files named on its command line,
  so a hook there was not type-checked. The S3 file-count test caught it.
- The hook's rule is textual. A command carrying `--writebaseline` or
  `--write-baseline` is denied unless it also carries
  `ALLOW_BASELINE_WRITE=1`. Two review rounds broke a version that parsed out
  the program being run: line continuations, `env -u`, `timeout`,
  `bash -c`, `$(...)` and quoted separators each slipped past it or tripped it.
  The cost of the textual rule is denying a command that only mentions a flag;
  the denial says how to proceed.
- `tests/test_types.py --write-baseline` refuses without the variable too, so
  the hook is not the only enforcement.

Follow-ups found while reviewing the fixes. Each predates this plan and is for
S5 to schedule or drop:

- **Subnet capacity.** The guard checks only that the target and monitor fit.
  A /29 or /28 with more testers and receivers than it holds still passes, and
  `gen_conf()` hands out addresses past the subnet, which fails late in Docker.
  An exact check needs `gen_conf()`'s layout (testers, receivers and the
  addresses it skips) at every entry point.
- **A batch target with `local_address_prefix: null`** passes the checks and
  fails at its first cell. `batch_local_address_prefix()` returns the stored
  `None`.
- **An mpstat that is never readable** (a different sysstat layout) still
  leaves `min_idle` at 100, with one warning line. Publishing it as unmeasured
  would need the stats writers to carry a reason.

## S6 outcome (2026-12-03)

- **Null batch subnet: fixed.** `check_batch_prefix_length()` refuses
  `local_address_prefix:` with no value before the first cell, rather than
  reading it as the default. Test in `tests/test_local_address_prefix.py`.
- **Unsampled `min_idle`: dropped, by an existing decision.** `host_evidence()`
  and the stats-row sentinel helper already say that `min_idle` at 100 is
  left as it is, because "an idle host and an unsampled one lead to the same
  finding: none". `summary.py` deliberately does not treat it as unsampled.
  Publishing it as unmeasured would change the stats-row contract (column 14,
  the graphs, the summary statistics and the comparison report's saturation
  test) against that decision. The sampler fixes already remove the ways it
  died, so the remaining case is an mpstat whose layout never parses, and it
  prints a warning.
- **Subnet capacity: dropped.** It fails loudly, if late, and an exact check
  would duplicate `gen_conf()`'s address layout at every entry point.
- **From S6's review:**
  - The subnet guard now refuses explicit IPv6 addresses, and defaults that
    run past the end of the address space.
  - Batch refusals name the YAML keys, not the CLI flags.
  - `--write-baseline` reports failure when basedpyright did not write.
  - The hook's `ALLOW_BASELINE_WRITE=1` must be a whole word.
  - The sampler warns again after a recovery.
  - The never-readable `min_idle` limit is stated in its docstring.

## S7 outcome (2026-12-03)

The population was 292 diagnostics outside `tests/`: 191
`reportArgumentType`, 55 `reportCallIssue` and 46
`reportAttributeAccessIssue`. The sample was 50 of them (28, 13 and 9), drawn
with `random.Random(20261203).sample()` from the sorted
`path:line:col rule message` lines of a baseline-free run. Two agents
classified 25 each, as in S3b, and constructed inputs where the code is pure.

| class | count |
|---|---|
| real | 1 |
| error path only | 0 |
| typing (inference or stub gap) | 44 |
| false positive | 5 |

The one real defect:

- **openbgp policy lists, a late crash.** `openbgp.py`'s four filter
  generators were stubs that returned None. `bench -t openbgp` with `-a`, `-c`,
  `-e` or `-x` (or the same batch keys) raised `TypeError: write() argument
  must be str, not None` in `write_config()`, after `bench()` had removed the
  previous run's containers. `check_target_workload()` now refuses those flags
  for openbgp at every entry point. A scenario file with `policy:` is refused
  in `write_config()` before the file is written. The stubs and the policy
  loop, which wrote BIRD syntax that openbgpd cannot read anyway, are gone.
  The sample flagged one of four sibling lines; the baseline lost all four.
  Tests: `tests/test_openbgp_policy.py`.

S7's review, of the whole branch, raised four more points:
- **Fixed:** a prefix written with host bits near the top of its block puts
  the default monitor outside the subnet (`10.10.0.6/29` gives 10.10.0.8).
  It is now refused. The review also asked to refuse explicit addresses
  outside the subnet, but that layout is supported
  (`prefix_length.walk_exclusions()` steps over them), so they are left
  alone.
- **Fixed:** a target and monitor collision now gives a hint that fits its
  cause.
- **Fixed:** the sampler pauses after any skipped sample, not only after a
  failed mpstat.
- **Fixed:** batch refusals name the YAML keys, which are passed in rather
  than rewritten into the text afterwards.

Rate: 1 in 50 (2%). A 95% interval runs from about 0.05% to 11%, or roughly
0 to 30 of the 292. S3b's rate was about the same: 4 real in 207 (2%).

Whether a full triage pays is for S5 to decide.
- **Cost:** classifying the 50 took two agents about 180k tokens and under
  three minutes each. The other ~240 lines would be about 900k tokens, plus a
  check of each claimed defect.
- **Likely yield:** about five defects. Every defect found so far was a crash
  or a hidden condition reached only by an unusual input, not a wrong
  number in a normal run.
- **Alternative:** triage a file's baseline entries when that file is next
  edited for another reason. That costs nothing extra, but it finds defects
  only in files that happen to be touched.
- **Recommendation:** run the full triage once, as its own step. It is cheap
  compared with an operator reading one late crash.

## S8 outcome (2026-12-04)

ruff's `B` family over the tracked files gave 56 findings. Every one in the
rules below was read, and the zip and closure findings were classified by an
agent:

| rule | src | tests | verdict |
|---|---|---|---|
| B005 `.strip()` with a multi-character string | 1 | 0 | real, adopted |
| B017 `pytest.raises(Exception)` | 0 | 3 | real test weakness, adopted |
| B026 star-arg after a keyword | 1 | 0 | latent, adopted |
| B023 loop variable in a closure | 8 | 1 | all FP: each closure is used in its own iteration |
| B905 `zip()` without `strict=` | 13 | 19 | 0 real: 28 equal by construction, 4 meant to be unequal |
| B904 `raise` in `except` without `from` | 6 | 0 | traceback style only; not adopted |
| B007 unused loop variable | 3 | 1 | style; not adopted |

Fixes:
- **`eos.py`:** `.strip('(engineering build)')` stripped that character set
  from both ends, so a version ending in one of those characters lost it.
  `4.33.0F-dbg` read as `4.33.0F-`. It is now a `removesuffix`. Test:
  `tests/test_eos_version.py`.
- **`recipe_worker.py`:** `start(container=container, *args)` reads as if
  `*args` came after `container`, but Python binds it first. It is now
  written `start(*args, container=container)`, which binds the same way. No
  caller passes extra arguments today. Passing `container` by position
  instead broke a test fake that accepts only keywords; the gate caught it.
- **Three tests named their exceptions.**
  - `test_image_resolves_before_containers_are_torn_down` passed on any
    error after resolution. It now stops the run at resolution with its own
    exception.
  - The other two expect `JSONDecodeError` and `MeasurementEventError`.

`ruff.toml` selects `B005`, `B017` and `B026`, each with a planted case in
`tests/test_lint.py`. One near-miss for S5: `tests/test_tester_attributes.py:86`
zips two neighbour lists with no length check of its own. The lists are equal
today, and `strict=True` there would turn a future silent skip into a
failure.

From S8's review:
- A defaulted monitor on the broadcast address (`10.10.0.5/29`) is refused,
  like one outside the subnet. This also refuses a /31 or /32 that gives only
  `--target-local-address`, because the default monitor then lands outside
  it. That is intended: such a run could not attach the monitor anyway. It
  must give `--monitor-local-address` too.
- `bench -t openbgp -f` with a scenario `policy:` is refused before the
  teardown.
- The hook accepts `export ALLOW_BASELINE_WRITE=1;` and quoted forms.
- A new idle sampler retires older ones. A sampler that missed a
  set-then-cleared `controller_stop` used to keep running mpstat beside the
  new one.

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
