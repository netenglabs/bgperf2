# Repeated-view full-table peer scaling

Status: repeated-view implementation validated; exploratory execution selected
Strand: 6 — test capabilities; measurements remain strand 3
Updated: 2026-11-21
Next: validate explicit exploratory startup and failed-observation continuation, then run a freshly selected fifty-peer reference
Blocked on: none for development; full-table batch selection remains with the consuming study
Done when: a maintained command expands a hash-bound source workload to hundreds of distinct sessions, checks preserve per-session offering and exact prefix identity, and a local small replay is recorded

The concrete use is comparing full-table peer capacity across frozen daemon
configurations. Existing source-view selection stops at 128 unique indexes;
that is an apparatus scope, not a target capacity limit. Reuse native bench and
durable batch; no new scheduler, automatic retries, daemon tuning or image builds.

Add a separate workload schema for up to 1,024 ordered replay sessions. A source
index may repeat only with identical ASN and offered count. Each list position
is a separate generator/session with its own address and completion witness.
Original source attributes and ASN are retained; copies do not create new real
path diversity. Keep the prior schema's unique-index and 128-peer rules intact.

Provide one offline command to repeat a complete ordered source-view cycle at
explicit peer counts. Require complete cycles so the observer prefix union and
relative source mix remain fixed. Preserve the input identity, expected prefix
set and profile description; record source workload SHA and generated hashes.
No target output selects the expectation and no routes-per-peer division occurs.

Validate refusal/compatibility, large topology addresses and each session's
independent witness. Run one small deterministic replay with installed immutable
images on an idle local host, retaining terminal outcome and owned cleanup.
Do not extrapolate that functional check to hundreds-peer source capacity.

The research selection owns peer ladder, resource allocation, exploratory versus
repeated points, deadlines and capacity interpretation. This change supplies a
workload, not automatic maximum discovery or a new performance verdict.

The four-session replay and six ten-peer CPU observations passed. The first
fifty-peer original remained unqualified after the default 15-second startup
rule and a host CPU stop. Under new user authorization, an opt-in exploratory
native MRT target uses the existing 600-second startup allowance and returns
finished audit failures as FAILED rows after cleanup. Strict defaults and all
closed originals remain unchanged. The lab observes interference/paging rather
than terminating these new exploratory observations. Input integrity, actual
noncompletion, safe cleanup and finite deadlines remain explicit.
