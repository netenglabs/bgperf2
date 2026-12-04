# CLAUDE.md

This file provides guidance to coding agents working in this repository. `AGENTS.md` is a **symlink
to this file**, so Codex and anything else that looks for that name reads exactly this — there is no
second, shorter copy to keep aligned.

It used to be a separate hand-written summary, and that failed the way a second copy of anything
fails: silently. By the time it was noticed it carried five absolute paths to a machine this
repository is not checked out on (including the `git -C <path>` rule, so an agent obeying it ran git
against a directory that does not exist), two duplicated Beads blocks from a `bd setup` that appends
rather than replaces, and no mention at all of the last seven change sets — every workload control,
repetitions, order control and `summary.py`. None of that looked wrong from inside the file. A
document that is confidently out of date is worse than no document, because it is followed.

So: **do not recreate a condensed agent file.** That rule is about a second *copy* — a summary
living beside the thing it summarises, free to drift in silence. It is not a rule against this file
having parts, and it has two:

- **this file**, always loaded: the rules, the shape of the system, and an index naming every
  invariant there is;
- **`docs/invariants/*.md`**, which hold the argument for each of those invariants and the
  measurement that settled it. They were *moved* there, not duplicated; nothing was left behind but
  the index line, and a `PreToolUse` hook names the right document whenever the source it governs is
  about to be edited, so following it is not the model's to skip. **That last part holds for Claude
  Code only** — Codex reads this file through the `AGENTS.md` symlink but loads neither
  `.claude/skills/` nor the hook, so it must open the invariant documents named in the index below itself.


What made the old `AGENTS.md` dangerous was that it could go on looking right while saying something
different from the source. An index line cannot, because it names a document and a rule rather than
restating one, and `tests/test_docs_index.py` fails if a document is missing, unindexed, or no
longer governs anything. If this file is still too long for some harness, shorten *this* one — do
not fork it.


## rules

commit-message:
  max-length: 144
  format: conventional
  no-body: false

code-review:
  before-commit: required

**Run `/code-review` on the staged/working diff before every `git commit`**, and act on what it
finds before committing — fix it, or say plainly why you are committing anyway. Skip only for
commits that change no code at all (docs-only, or moving files without editing them).

The hosted quality workflow and local hooks cover the pure layers; their Python
suite deliberately cannot touch Docker. A real `bench` remains a separate
end-to-end check, and nobody runs one per commit. Code review remains required
alongside those automated checks. See `docs/python-environment.md` for CI scope.

type-baseline:
  rewrite: announced

**Fix a new type diagnostic rather than baselining it.** `tests/test_types.py` fails on any
basedpyright diagnostic outside `.basedpyright/baseline.json` and on any entry that no longer
occurs. Rewriting the baseline is the only way to add entries, so it is a decision, not a fix:
run `ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py --write-baseline`, review the
baseline diff, and say why in the commit. A `PreToolUse` hook
(`scripts/baseline_write_guard.py`) denies any command carrying `--writebaseline` or
`--write-baseline` without `ALLOW_BASELINE_WRITE=1` in it, and the script refuses on its own too.

git:
  never-cd: required

**Never `cd` into a directory to run git — use `git -C <dir> ...`.** It works from any cwd, leaves
the shell's working directory alone, and matches the permission rules already allowed here, so it
does not trigger a fresh approval prompt for every command. This applies to *any* repo, including
scratch clones outside the project. A `PreToolUse` hook in `.claude/settings.json` denies
`cd ... && git ...`, so the shortcut will simply fail rather than prompt.

## What this is

bgperf2 benchmarks BGP daemons by running them in Docker containers, blasting routes at them from
generator containers, and measuring how long they take to converge plus their CPU/memory cost. Forked
from osrg/bgperf with significant changes.

## Setup and commands

```bash
python3.14 scripts/bootstrap.py
source venv/bin/activate          # or prefix commands with venv/bin/python

./bgperf2.py doctor               # verify docker version + which bgperf/* images exist
./bgperf2.py images               # which daemon versions are built, and from which git ref
./bgperf2.py verify               # start each built image, check it reports its own version
./bgperf2.py verify -t frr_c      # just one daemon
./bgperf2.py prepare              # build all daemon images (slow; compiles from source)
./bgperf2.py prepare -t frr_c --versions 10.4,10.5   # just these, for one daemon
./bgperf2.py update <image> --version 10.7           # add one version image
./bgperf2.py dockerfile frr_c --version 8.0          # print a recipe without building it
./bgperf2.py bench -t bird -n 10 -p 1000    # one run: 10 peers x 1000 prefixes
./bgperf2.py bench -t frr_c --version 10.1  # a specific release
./bgperf2.py batch -c benchmarks/example.yaml  # matrix of runs -> CSV + PNG graphs
./bgperf2.py batch -c x.yaml --resume          # skip cells already recorded, same sequence
./bgperf2.py batch -c x.yaml --list-cells      # cells in run order with --cells keys; no Docker
./bgperf2.py batch -c x.yaml --cells KEY...    # run only these cells, then report
./bgperf2.py batch -c x.yaml --report          # rebuild CSV/summary/graphs from <test>.cells/
./bgperf2.py config -o out.yml    # emit scenario.yaml without running
```

Requires Docker (user must be in the `docker` group), and `sysstat` for `mpstat` — `bench` shells out
to `mpstat` and `free`, and will crash without them. A default `bench` also needs the `bgperf/sink`
image, since the sink became the default monitor (measurement plan 7d, 2026-10-02). A host whose
images were built before that refuses the run until `./bgperf2.py prepare -t sink` builds it.

```bash
python3.14 scripts/bootstrap.py --check
venv/bin/python -m pytest tests/ -q        # no Docker needed
venv/bin/python -m pytest tests/test_convergence.py -q
venv/bin/python -I scripts/push.py         # pre-push gate offline, then push (docs/local-delivery-checks.md)
```

The test suite deliberately needs **no Docker daemon and no privileges** — it covers the pure layers
(stats row/header contract, convergence rules, host-contention detection, CLI-output parsers,
module imports). Tests replace the eager Docker runtime client before importing
`bgperf2` and fail unmocked runtime operations. Ordinary CLI imports still initialize
that client; changing runtime initialization is separate engine work.
There is no coverage of the container orchestration itself, so a real `bench` is still the only
end-to-end check. Use `-n1 -p1` for the fastest one.

`pytest.ini` narrows pytest's collection globs to `test_*` / `Test[A-Z]*`. Several production
names start with "test" — `measurements.TesterEventRecorder`, `measurements.TesterOffering`,
`measurements.tester_metrics`, `bird.tester_offering` — and the defaults (`test*`, `Test*`) try to
collect them as soon as a test module imports them. Keep new test functions on the `test_` prefix:
a pattern with no glob character is a *prefix* match in pytest, so widening this back out to
`test` would re-admit every `tester_*` name.

The venv is tied to a specific interpreter — a distro Python upgrade orphans it. Move the old `venv` aside, then run
`python3.14 scripts/bootstrap.py` to create and verify a fresh locked environment.
See [the environment guide](docs/python-environment.md).

## Architecture

### Portable recipe contracts

`recipes.py` is the standalone contract entry point for export, validation,
inspection and offline planning of one selected batch cell. Its explicit `check`
command uses `recipe_preflight.py` for read-only local prerequisite probes.
`recipe_prepare.py` plans selected immutable image acquisition locally; only
explicit `prepare --pull` may pull missing repository digests after disclosure.
Both share `recipe_preflight.py` probes and guards without initializing the engine
runtime. `recipe_run.py` and `recipe_worker.py` provide explicit bounded recipe
execution using the existing lifecycle; `recipe_results.py` packages and verifies
local evidence. `recipe_targets.py` owns strict external target/build identities
and the explicit trusted-local-source builder; `recipe_diagnostics.py` owns
bounded owned-resource diagnostics. `recipe_investigation.py` records one
functional pair and verifies its bundled evidence/prose without statistical
performance decisions. Read `docs/investigations.md` before changing those
contracts or their trust/accounting boundaries. Read `docs/recipes.md`
before changing its recipe/result schemas or status meanings. It currently
supports the documented synthetic IPv4 `bird`, `frr_c`, `openbgp`, `rustybgp`, `rustbgpd`, `holo`, `zebra-rs`, `bio-routing` or `maghemite` target,
with BIRD generators and sink observer; recipe
execution requires the explicit `run` operation. Declared identities are not verified images or
host qualification, and experiment status is separate from reproduction outcome.

Read `docs/frr-maintainer-workflow.md` for the supplied-image FRR scope. FRR uses its
existing compiled adapter and container names. Daemon-crash witnesses and target thread controls remain BIRD-only.
Read `docs/frr-source-workflow.md` for the
`frr-local/v1` trusted local build and correctness revision-search extension.
`scripts/frr_workflow_smoke.py` exercises FRR contracts with simulated runtimes.
`scripts/first_run.py` is the newcomer entry point to the maintained FRR source
simulation. Its prerequisites, expected result and own-input handoff are in
`docs/first-run.md`; it runs no daemon, build, download or benchmark.

Read the target adapter scope in `docs/recipes.md` before changing the OpenBGPD,
RustyBGP, rustbgpd, Holo, zebra-rs, Bio-Routing or Maghemite adapters. Their
supplied or pinned images run permit-all IPv4 only; local-source builds and
revision search remain BIRD/FRR-only, and unsupported filters, thread overrides
and custom files refuse early. rustbgpd is distinct from RustyBGP. Preserve each
adapter's counter meaning (accepted, received/pre-policy or unavailable) and
never infer counts from requested tags or unused API/library code. Build, API
or session compatibility is not route-export admission: Maghemite's frozen
source does not redistribute learned routes, so it supports only receive-side
contracts.

`recipe_assertions.py` evaluates named observable correctness witnesses against
verified packages. `recipe_comparison.py` freezes and executes explicit serial
repeated comparisons through the recipe runner; `recipe_comparison_report.py`
bundles and independently reconstructs descriptive statistics, confounders and
prose. Read `docs/comparisons.md` before changing these contracts. Comparison
planning and reporting are offline, and calibrated regression policy remains
disabled pending a separately selected calibration. `scripts/comparison_smoke.py`
exercises the public workflow using strictly simulated runtimes.

`comparison_session.py` and `comparison_pressure.py` own staged serial reviews
and optional explicit operational pressure screens; read
`docs/comparison-execution.md` before changing their accounting or stop behavior.
`recipe_bisection.py` owns bounded deterministic local-source revision searches,
explicit recovery and portable boundary evidence. Read `docs/bisection.md`
before changing its predicates, cache identity, journal or confirmation rules.
Planning and reporting never authorize builds or measurements, and performance
predicates remain unsupported.

`recipe_minimization.py` owns strict plans, canonical reduced recipes, selected
assertion classification and bounded greedy search. `recipe_minimization_session.py`
owns charged reservations, explicit single-step execution through the existing
runner, result-only recovery and portable report reconstruction;
`minimization_cli.py` supplies the standalone CLI. Read `docs/minimization.md`
before changing these contracts. Offline operations never launch a worker;
performance minimization, builds and source-history selection are unsupported.

`recipe_source_range.py` prepares explicit local first-parent histories into
owned checkouts and frozen plans; read `docs/source-range.md` before changing
its Git isolation, object checks or preparation verifier. `recipe_handoff.py`
binds those plans to an unexecuted maintainer command graph; read
`docs/maintainer-handoff.md` before changing its destination, budget or argv
contracts. `docs/maintainer-checkout.md` is the real-local-Git preparation entry
point; its maintained example runs no daemon source or workload.

### Pure batch cells

`batch_cells.py` owns the version-preserving YAML loader, target-version
expansion, prefix-scope normalization, matrix construction and historical cell
identity/key functions. It imports no runtime client. `bgperf2.py` retains its
existing validation and compatibility entry points; raw target dictionaries,
normalized workloads and legacy identities must remain distinct. The same pure
helpers support portable recipe contracts without initializing Docker.

### Run orchestration

`run_lifecycle.py` owns `bench()`, its observation loop, `finish_bench()` and
`abandon_run()`. The CLI keeps compatibility entry points and passes its module
as the runtime dependency object, so adapter registries, stop state and test
substitutions remain shared. The extraction preserves existing ordering,
measurement boundaries and cleanup behavior; it does not introduce stage
records, a new result schema or a new failure policy.

### The three roles

Every `bench` run creates containers on a dedicated Docker bridge network (`<bench-name>-br`):

- **target** — the daemon under test. One per run.
- **monitor** — the *measurement instrument*, peered with the target, counting how many prefixes
  the target has re-advertised to it. This is what "recved" means in the output. **Since
  2026-10-02 (measurement plan 7d) it is the sink by default** (`sink/`, `bgperf/sink`): a
  purpose-built counter that writes its own timestamped count to a log in its bind-mounted
  directory, which the controller reads on the host. `--monitor gobgp` (batch: `monitor: gobgp`)
  selects the old instrument, a GoBGP that `bench` polls with `gobgp neighbor -j` once a second.
  It is kept as the reference a surprising sink result can be re-checked against.
  Historical campaign configs now live in research and preserve their explicit monitor.
  Engine examples under `benchmarks/` run independently of those private records.
- **testers** — one or more route generators peered with the target. BIRD (default) or ExaBGP for
  synthetic prefixes; bgpdump2 or ExaBGP-mrtparse for MRT file playback. GoBGP is **only** the
  selectable monitor (and its export receivers) — it was removed as a target and as an MRT
  generator on 2026-09-29 as too slow, and `GoBGPTarget` survives solely as `RustyBGPTarget`'s
  config writer.

Routes flow tester → target → monitor. Timing is measured at the monitor, so it captures full
propagation, not just reception.

### Config generation flow

`gen_conf()` builds a `scenario.yaml` describing AS numbers, addresses, router IDs, per-neighbor
prefix lists, and monitor `check-points`. It is **Mako-templated** — `gen_mako_macro()` injects a
`gen_paths(n)` helper so the file stays small for large prefix counts. `bench` renders it with Mako,
then parses it as YAML. `-f` passes a hand-written scenario instead.

Each container class then translates that scenario into its own native config format and writes it
to a host directory bind-mounted into the container (`<--dir>/<bench-name>/<role>/`, so
`/var/tmp/bgperf2/<role>/` by default). Startup is
uniform: `exec_startup_cmd()` writes a `start.sh` into that directory and execs it inside the
container. To debug a target that won't come up, run its `start.sh` by hand and read the output:

```bash
docker exec bgperf_bird_target /root/config/start.sh
```

### Class hierarchy

`base.py` defines `Container` → `Target` and `Tester`. Each daemon module contributes a *base* class
(holding `GUEST_DIR`, the `dockerfile` string, and a `build_image` classmethod with a default
`bgperf/<name>` tag) plus a *target* class that mixes it with `Target`:

```
class BIRDTarget(BIRD, Target)          # bird.py
class FRRoutingCompiledTarget(FRRoutingCompiled, FRRoutingTarget)
class RustyBGPTarget(RustyBGP, GoBGPTarget)   # reuses GoBGP's config writer
```

MRO order matters — the daemon base comes first so its `GUEST_DIR`/`dockerfile` win. Testers use the
same trick (`class Bgpdump2Tester(Tester, Bgpdump2, MRTTester)`).

**To add a daemon target**, implement: `build_image` (the Dockerfile lives inline as a class
attribute), `write_config`, `get_startup_cmd`, `get_version_cmd`, and `get_neighbors_state`, and set
`IMAGE_REPO`. Then register it in two dicts at the top of `bgperf2.py` — `TARGET_CLASSES` (which
feeds the `-t` choices, `bench()`'s dispatch, and `remove_target_containers()`) and
`BUILDABLE_IMAGES`/`PREPARE_IMAGES` if it builds from source.

`build_image` should take `(force, tag, checkout, nocache, version)` and default `tag` to
`cls.image_tag()`, so `build_version()` can drive it.

### Versions

Multi-version testing lives in `Container` (`base.py`). Each daemon declares `IMAGE_REPO`,
optionally `VERSIONS` (what `prepare` builds), `DEFAULT_REF`, and overrides `resolve_ref()` to map a
user-facing version onto that project's ref naming — FRR `10.1` → `stable/10.1`, BIRD `2.19.2` →
`v2.19.2`. Images are `<IMAGE_REPO>:<sanitized version>`, or `:latest` when no version is given.

`img_exists()` is tag-aware. It used to compare only the repository half of `RepoTags[0]`, which is
why the old FRR builds faked version tags with path-like names (`bgperf/frr_c/stable_8`) — those
still work if passed explicitly as `image:`, but nothing builds them any more.

Different versions can need different *build instructions*, not just a different checkout, so the
inline Dockerfiles are format strings over `BUILD_VARS` (`{ubuntu_version}`, `{extra_setup}`,
`{configure_extra}`, `{ref}`), and `VERSION_BUILD_VARS` overrides those per version prefix. A
literal brace in one of those recipes has to be doubled. When a version needs a wholly different
recipe, `dockerfiles/<name>/<version>.dockerfile` replaces the inline one and receives `BGPERF_REF`
/ `BGPERF_VERSION` as docker build args.

`./bgperf2.py images` lists versions and their refs; `./bgperf2.py dockerfile <name> --version X`
renders a recipe without building it (`Container.render_dockerfile`, which short-circuits
`build_dockerfile` via `_RenderOnly`). `doctor` reports built vs not-built versions per daemon.

A bare `prepare` builds only the unversioned images; version lists are opt-in behind `-t`, since
`FRRoutingCompiled.VERSIONS` alone is four full compiles. It prints its plan and skips what exists.


### The invariants index

The documents under `docs/invariants/` hold the rules for the measurement and orchestration
layers. They were **moved** out of this file, not summarised away: the argument and the measurement
that settled each one are in the document, and a `PreToolUse` hook
(`.claude/hooks/invariants-guard.sh`) names the relevant file whenever one of the sources it
governs is about to be edited, so the pointer is not the model's to skip. Each line below exists so
you know a rule is there; none of them is the rule.

Each document states the sources it governs on its own `**Read this before editing:**` line, and
**that line is the mapping** — the guard reads it rather than carrying a copy, so a document that
starts governing another module says so in one place. The first version of the guard did carry its
own table, and review found it had already drifted from three documents and matched four modules
nowhere at all; `tests/test_docs_index.py` now runs the guard against every module every document
claims.

**`docs/invariants/workload-controls.md`** — `bgperf2.py` argument guards, `check_batch_test()`,
`bench_output_prefix()`; `prefix_length.py` (synthetic prefix walks); `cpu_pinning.py` (pure CPU-list and pinning helpers);
`recipes.py`, `recipe_minimization.py`, `recipe_worker.py`, `recipe_preflight.py` (portable CPU layout and recipe controls); `base.py`'s `gen_conf()`/`gen_paths()`/`scenario_neighbors()`; `churn.py`;
`policy.py`; `import_policy.py` (generated import policy, expected counts); `policy_render.py`
(its BIRD and FRR text); `bird.py`; `frr.py` (the import policy and its policy-loaded check).

- Session count and table size are one axis. `--prefix-scope total`, `--path-diversity D`,
  `--receivers N`, `--churn-prefixes C`/`--churn-bursts B`, `--policy-reload-blocks N`,
  `--prefix-length L`, `--tester-attributes`, `--policy-rules N` and `--threads N` are the controls that separate
  them, and each is refused
  for a named list of things. The `/32` walk is historical and never changes.
  `-s/--single-table` is refused outright: no target has honoured it since 2021.
- **A rule that refuses something must be applied at every entry point, and there are four**:
  `bench`, `bench -f`, `config`, and `batch`, which synthesizes args and bypasses argparse *and*
  `bench`'s own guards. The peer-scaling change got this wrong seven times in review.
- A batch *test* key written under a *target* is refused; a batch target's defaults are **read**
  through `batch_target_field()` and never written into the target dict, because that dict is the
  cell identity. A default needs its own guard.
- Every dimension a batch iterates must reach `bench_output_prefix()`, or two cells overwrite each
  other's artifacts.
- No call that asks the world may run before the guards that read only the command line.
- `--pin` names every role the run has, on disjoint cores, or is refused; it is refused under
  `-r/--repeat` in both directions.

**`docs/invariants/batch-passes.md`** — `bgperf2.py`'s `expand_batch_cells()`/`batch_report_rows()`/
`create_batch_graphs()`/`report_batch_from_cell_results()`/`load_batch_cell_results()`, `native_batch.py`, `native_mrt.py`, `summary.py`, `graphs.py`.

- A repetition repeats the whole matrix, not each cell, and is part of a run's *name*, never a
  column beside it.
- A cell id says what the cell is, never when it ran; execution order is not report order.
- Nothing absent is published as a zero: a withheld statistic is `null` with its reason beside it,
  and an unsampled extreme is not an observation.
- **A pass that failed and a pass that has not run are never described by one clause**, at any level
  of aggregation. Collapsed three times.
- `summary.py` reads the stats row by column name and must not import `bgperf2`.
- A batch run in pieces (`--cells`, `--report`) reports exactly what one invocation reports; a
  missing cell is named, never filled, and the graphs wait for it.
- Cell results are the only record: `--resume` skips recorded cells, continues a drawn seed, and
  refuses results the config no longer lists or that ran under another sequence. SIGTERM records nothing for the cell in flight and exits
  143. The separately selected durable native mode owns attempt records,
  calibration dependencies and explicit recovery; host-reclaim watching remains
  with infrastructure tooling. See [the public guide](docs/native-batches.md).

**`docs/invariants/target-state.md`** — `frr.py`, `bird.py`, `gobgp.py`, `base.py`'s
`sample_target_state()`, `measurements.py`'s `target_table_section()`/`delivery_metrics()`.

- **Never read a BIRD stats table positionally.** BIRD 3 inserts columns, which made every BIRD 3
  target report `accepted` 0 for every neighbour, silently.
- FRR's End-of-RIB log read must stay incremental and key its restart reset on **inode**: a 1 GB
  `bgpd.log` cost 4.14s per 1s poll and the run never finished.
- One CLI read per poll serves the neighbour counters and the table witness both — two reads are
  two execs and, worse, two instants.
- A daemon with no gauge reports `None`, never 0. FRR withholds `best_paths` deliberately.
- `monitor_required_reached` is the monitor's count against the check-point; a second rule for it
  was built, verified and backed out. `delivery_metrics()` is the sound version and carries ten
  named refusals. Campaign acceptance of that measurement lives with research analysis.

**`docs/invariants/tester-offering.md`** — `measurements.py`'s `TesterOffering`,
`TesterEventRecorder`, `tester_metrics()`, `tester_fleet_metrics()`; `Tester.offering_stats()`;
`tester.py`; `mrt_tester.py`; `bird.py`; `bgpdump2.py`; `exabgp.py`.

- **Both poll loops stamp the sample before the read**, and the published resolution is the gap the
  loop achieved, not the one it asked for.
- `post_injection_tail_s` is signed and nothing clamps it.
- A span nothing crossed is not a rate of zero.
- One `docker exec` per poll, not one per peer; every configured peer appears in every poll, with
  `offered=None` where the read failed.
- A BIRD 2.19 offered count is queue-side; bgpdump2's prefix counts are encode-side and its octet
  count wire-side. Any generator logging to a redirected stdout needs `stdbuf -oL`.
  `--tester-trace-io` inflates the walk time it measures by 56%.
- Both tester-health scans go through `scan_log_lines()` and **stop at the last complete line**;
  the generator is still writing, and a truncated `Invalid route` reads as a protocol error.

**`docs/invariants/export-timing.md`** — `monitor.py`'s `Receiver`, `measurements.py`'s
`ExportEventRecorder`, and `bgperf2.py`'s `controller_export_stats()`/`finish_bench()`.

- A receiver is not a route source and not a second monitor; `Receiver.stats()` is refused.
- One serialised round for the whole fan-out, never a thread per receiver, and **every** round waits
  at least as long as it took.
- This sampler, and the per-role cgroup poll, do not go through the run's queue.
- Export timing and a post-convergence workload are not measured in the same run; a run asking for
  both keeps the fan-out and withholds the timing by name.
- What still cannot be separated is table selection, and that is said out loud rather than folded
  into an interval that quietly contains it.

**`docs/invariants/findings.md`** — `findings.py`, the only thing allowed to name a limiting
component, and `bgperf2.py`'s `write_event_artifact()`, which catches for it.

- `inconclusive` (the deciding measurement was never made) and `unresolved` (it was made and
  something forbids attributing it) are different refusals and must not be collapsed.
- Half the offered table must cross the measured interval before that interval may be read as the
  generator's send — or the generator must have timed its own send.
- A confounder withholds the verdict, not the evidence.
- `tester` says the run was waiting for the generators, never that the generator was the weak
  component: a throttled generator and one blocked writing to an undrained target are the same
  measurement, and three controlled runs of one shape all return it.

**`docs/invariants/host-and-environment.md`** — `recipe_preflight.py`, `recipe_prepare.py`, `recipe_run.py`, `recipe_minimization_session.py`, `recipe_worker.py`, `recipe_diagnostics.py`, `recipe_receive.py`, `contention.py`, `role_cpu.py`, the controller
threads, and the `-d` warnings.

- **Measure CPU as a delta between two `/proc` samples, never `ps -eo pcpu`**, which fails in both
  directions.
- **Never allowlist interpreters**; exclude bgperf2's own tree by pid, exclude kernel threads, and
  charge a first-seen process rather than skipping it. Each of those three made the feature report
  a clean machine while it was busy.
- Every daemon a target can run must be in `BGPERF_PROCESSES`, or that target's own load is
  published as contention.
- The names travel with the number, and only ever together.
- The controller threads are governed by the `controller_stop` Event and must actually stop — they
  once did not, and bgperf was manufacturing the contention it reports.
- Per-role CPU is a cgroup delta, summed only when every member was read, and changes no verdict.
- The bench directory must not be in RAM, and must not be on the root filesystem.

**`docs/invariants/provenance-and-verify.md`** — `recipe_preflight.py`, `recipe_prepare.py`, `recipe_targets.py`, `Container.version_string()`,
`collect_provenance()`, `verify`, and every module carrying a version command (`rustybgp.py` and
`openbgp.py` included — both had the bug this document is about).

- `version_string()` is the only thing to call for a version; it never guesses, and its parsers
  match a banner rather than taking a fixed word.
- A version command belongs on the **daemon base class**, not the `*Target` subclass, or the monitor
  and testers cannot answer.
- `verify` probes through `TARGET_CLASSES` **and** `TESTER_CLASSES`, never the daemon base class,
  and a green result over zero checks must exit non-zero.
- The three provenance columns stay last in the stats row.

**`docs/invariants/convergence.md`** — `convergence.py`'s `ConvergenceTracker`, and the `bench()`
loop that feeds it.

- Five rules hold it up and each was broken once: stability is tracked on **every** sample;
  regression is measured against the **high-water mark**, not the previous sample; a count more
  than `DROP_FRACTION` below its peak is never reported CONVERGED however steady it looks; and the
  target's own table witness excuses a monitor decline the target does not share — but a monitor
  count of zero never attests, and a run the witness alone is keeping alive still ends.
- The target's per-neighbour counters **shorten** the assurance window; they are not what makes
  convergence possible. Either checkpoint opens the gate, neither does not, and a run decided on one
  witness says so — and, when the generators report their offering, waits until every one has
  completed.


## Targets and images

Open-source daemons are built from source into `bgperf/<name>` images by `prepare`/`update`.

FRR is only ever `frr_c` — compiled from a git checkout, with `prepare` building master plus the
releases in `FRRoutingCompiled.VERSIONS`.

**If your `bgperf/frr_c:*` images predate 2026-08-08, rebuild them: `prepare -f -t frr_c`.** They
were compiled with `--enable-gcov`, which links gcov coverage instrumentation into `bgpd` itself, so
those images benchmark an instrumented binary against everyone else's optimized one. Measured on FRR
10.7.0, same source, 4 peers × 25k prefixes: **103% CPU instrumented vs 45% clean**, and ~12% more
memory. Convergence time was unchanged at that size — the run is not CPU-bound there — so the
distortion sits in the CPU and memory columns, which is exactly where it is hardest to notice.
`prepare` skips any tag that already exists, so nothing invalidates these automatically; a batch
mixing a freshly built version with a cached one silently compares the two kinds of binary.

**If your `bgperf/exabgp*` or `bgperf/bgpdump2` images predate 2026-09-02, rebuild them:
`prepare -f -t exabgp -t exabgp_mrtparse -t bgpdump2`.** Their recipes changed — the exabgp pair moved
off archived Debian buster onto bookworm, and bgpdump2 gained the `autoreconf` its link needs — and
`prepare` skips a tag that already exists, so a cached image keeps the old base image with nothing
looking wrong. ExaBGP still implements no version command, so for the exabgp pair the `tester
version` column records `UNKNOWN` either way and the manifest cannot tell the two builds apart —
same trap as the gcov one above.

**bgpdump2 does report itself**, and reports the commit it was compiled from: `2.0.14 (a019184)`.
The version half alone would not be identity — upstream has said `Version: 2.0.14` for every master
commit this project has built, so two images made months apart are indistinguishable by it, which
is the gcov trap one layer up. The commit is read at probe time from the clone the image still
carries at `/root/bgpdump2` (`Bgpdump2.VERSION_CLONE`), deliberately rather than baked into the
recipe at build time: `prepare` skips an existing tag, so anything added to the Dockerfile is
missing from every image already built, whereas reading the clone identifies the images you have
now. An image whose clone was pruned reports `2.0.14 (commit unknown)` — said out loud, because
`2.0.14` on its own looks pinned and is not. `Bgpdump2.DAEMON_BINARY` is set too, so `verify` runs
the gcov check on the generator: an instrumented blaster sends more slowly than a clean one, and
the run would publish that as the target's convergence time.

That rebuild left the exabgp pair **unpinned at both layers**, which is a known open issue rather
than a settled decision. `FROM python:3-bookworm` floats to whatever Python major is current
(buster was frozen at 3.9 once it was archived), and `pip_spec('')` installs plain `exabgp`, so two
`prepare -t exabgp` runs months apart produce testers on a different interpreter *and* a different
ExaBGP release. With no version command, provenance records `UNKNOWN` for both and nothing can tell
them apart — the gcov trap again, one layer up. Pinning `python:3.11-bookworm` and a concrete
`exabgp==` would close it, at the cost of rebuilding those images.

**Both traps above are the same shape — `prepare` skips a tag that already exists, so a recipe
change is invisible until someone remembers to force a rebuild — and `prepare`/`doctor`/`images` now
catch it going forward** rather than needing a date memorised by hand; see
`docs/invariants/provenance-and-verify.md`'s "Recipe drift" section for the mechanism and its
reasoning. One consequence worth stating here: every image built before that mechanism shipped —
including every image the two paragraphs above describe — reports as unverifiable rather than as
current, so an untouched pre-existing image is *not* a clean bill of health from it; only a rebuild,
or the date/measurement checks above, settle those.

The old `frr` target (a wrapper over the prebuilt `frrouting/frr:v7.5.1` image) was removed. **`frr.py` still exists and must stay**: its
`FRRoutingTarget` holds all the FRR config generation, `get_neighbors_state`, and End-of-RIB parsing,
which `FRRoutingCompiledTarget` inherits. Only the image build and CLI target went away.

OpenBGPD is the one open-source target that is **repackaged rather than compiled**: the image is
`FROM openbgpd/openbgpd:<tag>`, so a "version" is an upstream Docker tag (7.3 through 9.2 exist) and
the inherited passthrough `resolve_ref()` is already correct. Two consequences that do not apply to
the compiled daemons:

- The upstream image starts the daemon itself — its entrypoint is `multirun bgpd bgplgd haproxy` on
  the image's own `/etc/bgpd.conf`. bgperf's `start.sh` then died with `cannot bind to
  0.0.0.0:179: Address in use`, the target never peered, and the run hung in "Waiting N seconds for
  monitor" forever. The recipe sets `ENTRYPOINT []` so the container idles like every other image
  and `exec_startup_cmd()` is what starts bgpd, on the config under test.
- `PULL_BASE = True`, because here the base image *is* the daemon. Docker does not re-pull a `FROM`
  it already has, so a locally cached `openbgpd/openbgpd:latest` kept `bgperf/openbgp:latest` at 8.8
  long after 9.2 shipped — a run recording a version nobody asked for, with nothing looking wrong.
  It is off for everyone else, where the base image is only a toolchain.

  Read it through `Container.pulls_base(tag)`, never the flag directly. It applies to the
  **unversioned tag only**: `FROM openbgpd/openbgpd:9.2` is immutable so a pull can find nothing
  new, and `pull` is *fatal* when the registry is unreachable even though the image is already
  local — which would turn an offline `prepare -t openbgp` into a failure it never used to be.
  `prepare` also rebuilds such a tag unconditionally, since "already built" says nothing about
  whether it is current, and passes `force` to match — `build_dockerfile()` skips an existing tag
  otherwise, so it would be planned and then quietly not built.

Note that `batch_cell_args()` assigns `args.target` straight from the yaml, so it bypasses argparse's `choices`
validation — `tests/test_static.py` checks the benchmark configs instead.

Commercial NOSes (Junos cRPD, Arista cEOS, SR Linux) are never built. Download them out of band and
tag them as `crpd:latest` / `ceos:latest` — or as `crpd:<version>` to select them with `--version`
like any other daemon. These write root-owned files into the bench directory (`/var/tmp/bgperf2` by
default), which bgperf2 then cannot clean up; `sudo rm -rf /var/tmp/bgperf2` when that happens. Their licenses prohibit publishing results.


## Conventions

### Development plans and project boundaries

The [public roadmap](docs/roadmap.md) is the authoritative index of open engine
plans and delivered capabilities; [engine decisions](docs/decisions.md) holds
milestone status and the decisions in force. `docs/plans/` holds open plans
only, each starting with the status header (`Status`, `Strand`, `Updated`,
`Next`, `Blocked on`, `Done when`). Read the relevant plan before implementation.
When a plan completes, distill its durable contracts, limits and outcomes into
the guide next to the code and delete the plan rather than archiving it; the
deleting commit's message records the plan's final commit SHA. Run records go to
the consuming project's evidence store. The current direction is
accessible performance comparisons for a general BGP audience, with maintainer
workflows as advanced options. Feature expansion is paused pending a concrete
need from use of the existing comparison workflow; policy, IPv6 and other
workload expansion remain deferred until explicitly selected.

Current measurement contracts and invariants remain in this repository.
Downstream projects own their deployments, campaigns, research and evidence;
they consume documented CLI commands and versioned artifacts. No external
repository, private plan, historical campaign continuation skill or particular
checkout layout is required to build, test, configure, run or contribute to
bgperf2. A plan is not proof that a capability is implemented or an authorization
to run benchmarks, provision infrastructure or publish results.

Beads is retired. Do not initialize it or use its issue/session synchronization
commands. Track work in Markdown and Git history. Do not commit or push without
current user authorization.

### Code conventions

- Container names are fixed strings (`bgperf_<name>_target`, `bgperf_monitor`) declared as
  `CONTAINER_NAME` class attributes; testers use a `CONTAINER_NAME_PREFIX` plus an index.
- Policy/filter fragments live in `filters/*.conf` and are read verbatim at config-write time.
  `nos_templates/*.j2` are Jinja2 templates for the commercial NOSes (rendered via
  `Target.get_template`). Note the two template engines coexist: Mako for scenarios, Jinja2 for NOS
  configs.
- Stats flow through a single `queue.Queue` fed by daemon threads (one per container plus two for
  host-level CPU/memory). Consumers dispatch on the `who` key.
- `batch()` runs `bench()` in-process by synthesizing an `argparse.Namespace` per cell of the matrix,
  so any new `bench` argument must also be added to the field lists in `batch_cell_args()` or it will be
  missing at runtime.
- Graph column indices in `create_batch_graphs()` are positional into the stats row built by
  `create_output_stats()`, and `stats_header()` names those columns by position too. All three must
  agree; `tests/test_stats_contract.py` enforces it. They drifted once already, silently shifting
  every batch CSV by one column.
- Resource files are resolved from `REPO_ROOT` (defined in `base.py`), not the working directory, so
  bgperf2 can run from anywhere. Generated output goes to `--results-dir` (default `results/`).
