# Fixed-input MRT performance with bench and batch

Use the normal performance CLI for routine full-table measurements. A native
cell uses the existing benchmark lifecycle directly; it does not export a
portable recipe, spawn a recipe worker or package/verify one portable result per
repetition. Recipes remain available for portable reproduction and investigation.

Implemented at `8b81540`, with exact full image-ID preflight in `0e7ea9d`. One
live fixed-input 24-peer batch qualified the interface and its fail-closed
lifecycle: serial admission/replay, exact-prefix capture, owned cleanup and
stop-on-failure after a failed final prefix identity. That does not qualify
every daemon/workload combination or a performance comparison. The run record
is in Git history at `docs/plans/native-mrt-performance.md`.

Select a source-only [MRT workload specification](mrt-recipes.md#input-bound-mrt-recipes)
before measurement. It binds the complete input's byte size/SHA-256, ordered
source peers and ASNs, offered counts, role ASNs and explicit expected prefix set.
The same schema and fixed-peer injector implementation serve both interfaces.

For one fresh cell:

```sh
venv/bin/python bgperf2.py -d /absolute/work bench \
  -t bird -g bgpdump2 -n 24 -p 1104164 --monitor sink \
  --image sha256:TARGET_ID \
  --generator-image sha256:GENERATOR_ID --observer-image sha256:OBSERVER_ID \
  --mrt-spec /absolute/workload.json --mrt-spec-sha256 WORKLOAD_SHA256 \
  --pin target=0-7,monitor=8-9,testers=10-15 \
  --results-dir /absolute/fresh-results
```

Replace each ID/hash with its full immutable digest. The topology peer count
must equal the workload length; `-p` is the largest declared source-entry count,
not the expected observer set size. Only fresh generated bgpdump2/sink transit
is supported with this opt-in: no `-r`, custom `-f` scenario, filters, receivers,
churn or policy reload. Existing commands without MRT binding retain their behavior.

Native batch target entries carry `mrt_spec`, `mrt_spec_sha256`, `image`,
`generator_image`, `observer_image`, `tester_type: bgpdump2`,
`mrt_injector: bgpdump2` and `mrt_file` (the bound input path), alongside the
usual target name/version/label/thread settings. Each test declares the usual
neighbor/prefix axes, monitor, placement and repetitions/order/seed. Workload
hashes and all image IDs are validated before the first worker; the target's
complete binding is part of the existing batch cell identity. For example:

```sh
venv/bin/python bgperf2.py -d /absolute/work batch \
  -c /absolute/performance.yaml --results-dir /absolute/fresh-results \
  --stop-on-failure
```

`--stop-on-failure` is opt-in for ordinary batches and stops after a failed row
has been recorded. Exact-input validation or lifecycle uncertainty raises before
a successor; it never creates a successful row. There is no automatic retry.
Do not reuse a results identity to replace evidence. Explicit ordinary batch
resume retains its existing cell/source compatibility requirements.

## Native evidence and measurement boundary

Every native MRT cell gets a new `bgperf_bench_<uuid>` identity, separate work
and artifact directories, and a compact `<attempt>.mrt.json` result receipt in
the batch results directory. It retains selected images, workload hash/path,
engine identity, the original stats row, whole-input verification before/after,
complete attempt-bound producer offering witnesses and exact final prefix-set
differences. The observer snapshot is retained in work. Owned containers and the
unique network are removed before the next cell; source work is retained.

The convergence rules, whole-second elapsed boundary and CPU/memory sampling
remain the existing lifecycle's. Input checks and final prefix capture are
outside its timed boundary. Observed ranges remain descriptive; final identity
and encode-side offering do not certify full attribute fidelity or wire drain.
Failure, cancellation, missing capture or cleanup uncertainty remains explicit;
interruption can lack an after-input check and never attests success.

## Inspecting receipts and containers

Run the public diagnostics command on a saved MRT or synthetic native results
directory. It emits JSON on stdout and returns zero when inspection succeeds,
including when the native result records a failure. Use `--attempt` to select
one full attempt ID. Add `--work-dir` with the parent of the saved work
directories to include per-container state, OOM/exit information, inspect/log
paths and role log paths. Copied results work offline.

```sh
venv/bin/python bgperf2.py diagnose --results-dir results --work-dir work
venv/bin/python bgperf2.py diagnose --results-dir results --attempt "$attempt"
```

Each `attempts` entry retains the native status, error, warnings and cancel
reason. `delivery` reports count and final set identity. `generator` reports
row errors/timeouts and the original bounded tester-health samples with their
source, logfile and line. An exact observer set and a failed generator-health
check can coexist. A stopped run can lack a row, final prefix snapshot or
recorded cause. Unavailable measurements are null. Only explicit recorded
reasons identify a deadline.

On the host, `--host` lists running containers and Docker bridges overlapping
the default IPv4 benchmark subnet. `busy` is true if either list is nonempty.
A nonzero exit means the inventory failed. Inspecting containers for one
attempt requires its original paths. For historical receipts with relative paths, run from the original working directory. Use `--live` for state or add
a fresh `--snapshot-dir` to retain full Docker inspect records, timestamped
logs and the network inspection. A live snapshot samples running containers
sequentially and leaves them running.

```sh
venv/bin/python bgperf2.py diagnose --host
venv/bin/python bgperf2.py diagnose --results-dir /data/results --attempt "$attempt" --live
venv/bin/python bgperf2.py diagnose --results-dir /data/results --attempt "$attempt" \
  --live --snapshot-dir /data/diagnostics/before-stop
venv/bin/python bgperf2.py diagnose --results-dir /data/results --attempt "$attempt" \
  --cleanup-owned --snapshot-dir /data/diagnostics/recovery-01
```

Explicit cleanup acquires the attempt lease and any durable batch controller
lease, checks container IDs, attempt names, work mounts and bridge membership,
and requires matching owner labels on current resources. It preserves bridge membership before stopping any container, pre-stop/post-stop inspection, and final logs. It hashes, reads
back and flushes the evidence before removing containers and the attempt bridge.
Recovery retains an empty legacy bridge when no owned container records its network ID. This can leave an older batch waiting for its original bridge ownership to be established, including after interrupted log capture. The first snapshot retains the bridge inspection for that review.
Preservation failures retain the objects and partial snapshot. Retry with a
new destination. The limit per Docker log is 128 MiB. Historical controllers
without an attempt lease require their recorded host and an inactive controller
PID. Cleanup leaves the original native receipt and batch accounting intact.
Durable batch reconciliation remains available through [batch recovery](native-batches.md).

## Optional operational supervisor

`--control-dir /absolute/existing/control` on native bench/batch offers an
external supervisor a bounded local handshake. It carries no lab policy.
Controlled MRT cells use the explicit bindings above. Bounded generated BIRD/sink
synthetic transit is also supported; see [native throughput controls](native-throughput.md).

The engine atomically writes `current.json` with the attempt identity and its
fresh child directory. It waits at most 1,800 seconds for
`admission-release.json` containing that exact attempt ID. Just before replay,
it writes the existing `pre-replay-ready.json` request and waits at most 125
seconds for an identical `pre-replay-release.json`. The normal measurement
lifecycle starts after release. Stop requests interrupt both waits. `done.json`
is written only after owned cleanup, with the terminal disposition.

A lab supervisor may apply its committed quiet-admission, memory/disk/CPU,
swap and campaign limits while one engine batch process runs. Keep analysis,
rendering, builds and tests off an active measurement host. Admission and the
finite run budget belong to that supervisor; they are not inferred from a
successful timing or a snapshot taken before measurement.
# Exploratory peer scaling

Set `exploratory: true` on a native MRT batch target (or use `bench
--exploratory`) for initial peer-count exploration. It allows 600 seconds of
zero observer delivery instead of the default 15. Positive delivery, complete
source offering and the existing exact-prefix audit still determine success.
The selected policy is recorded in the target/cell identity and native receipt.

A completed lifecycle whose observation/audit fails returns a **FAILED** row
after owned cleanup, retaining the receipt error and raw evidence. Ordinary
batch execution can then continue independent cells; `--stop-on-failure` still
stops when explicitly requested. Setup, input-integrity, cancellation, cleanup,
phase-journal and storage failures still stop execution. This mode supplies no
automatic retry and does not reinterpret failed rows as accepted timings.

Host CPU, paging and observation warnings are the caller's operational policy.
They must remain visible when reporting exploratory results. Use repeated,
controlled selections for reference timings or a claimed capacity boundary.


## Relative-performance quick looks

For explicitly selected `exploratory: true` native MRT cells, an otherwise
converged run with complete producer offering and zero generator errors/timeouts
may retain a missing-prefix difference of at most one percent as a visible
warning. Both the final snapshot and count must meet the ordinary convergence
threshold; unexpected prefixes and larger shortfalls still fail. The exact
snapshot, missing count/sample and warning stay in the result receipt, and the
CSV flags column names the difference. This is a relative-performance observation,
not exact-prefix correctness qualification. It lets a small, repeatable export
policy difference remain visible without stopping that daemon's peer ladder.
Strict native cells and old results retain their existing exact-identity rules.

### Reference observer

For an explicitly exploratory observer comparison, `--monitor gobgp` accepts
its immutable `--observer-image` with the same fixed MRT injector and workload.
The receipt says `observer_validation: count-only` and warns that prefix identity
is unchecked; it does not create an exact-prefix snapshot. Strict MRT still
requires the sink. Do not pool timings across observer types.

Holo benchmarks withhold target-side neighbor counters because its native
query traverses the RIB and can dominate full-table processing. The observer
and complete source offering still determine completion; per-peer target
receipt is unavailable, as explained in [target observations](invariants/target-state.md#holo-neighbor-polling-cost).
