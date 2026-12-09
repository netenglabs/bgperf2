# Scaled Internet tables from real MRT

Status: proposed
Strand: 2 — input fidelity (MRT)
Updated: 2026-12-08
Next: write the offline prefix-replication transform and check it on the frozen ten-view input
Blocked on: —
Done when: a 2× and a 5× ten-view input with a source-derived expected prefix set exist, and one quick-look run per selected daemon at 2× has a recorded outcome

## Question

How do daemons cope with a routing table two and five times the size of today's
Internet table, with real attributes and real path overlap? The synthetic S5m
test (five million disjoint prefixes with simple attributes) showed zebra-rs
failing on every host and OpenBGPD taking 470 s, but it barely exercises
best-path selection, so it can't say how full tables will behave as they grow.

## Approach

Transform the existing frozen ten-view input offline. Copy every IPv4 prefix
k times into address space that doesn't overlap the original, keeping its
length, AS_PATH, communities and other attributes unchanged. Apply **the same
mapping to every view**, so a prefix that ten peers share becomes k prefixes
that ten peers share, and the work of choosing among competing paths grows with
the table.

- Mapping: copy *j* rewrites the first octet through a fixed per-copy
  permutation. Drop copies that collide with an original or with an earlier
  copy (same prefix and length), and record the collision count. The target is
  k × the original unique count, within a few percent.
- The output is a new TABLE_DUMP_V2 file with its own size/hash identity. The
  original input is unchanged.
- The expected observer set is derived from the transformed file by the existing
  source-derived expected-set path ([mrt-recipes.md](../mrt-recipes.md)), not
  by multiplying the old set.
- This is a stress test, not a forecast: the copies inherit today's
  prefix-length and attribute distribution, and the address space is unrealistic.

## Steps

1. Transform script under `scripts/`, with tests: a mapping/collision unit test
   and a round-trip of a small MRT fixture through `inspect_mrt.py`. Budget: an
   evening.
2. Produce 2× and 5× files from the frozen ten-view input; inspect both and
   record entry counts, collisions and hashes.
3. Quick look locally at 2×, ten peers: BIRD 2, BIRD 3, FRR, OpenBGPD,
   rustbgpd. Today's ten-peer peaks suggest 2× fits in this computer's 60 GiB
   for BIRD and OpenBGPD. Check FRR and rustbgpd against the available-memory
   floor before launch.
4. 5×, and the heavier daemons (zebra-rs, Bio, RustyBGP, Holo), queue in strand 3
   on a rented host only if 2× shows something worth following.

## Notes

- The MRT path replays through bgpdump2 and avoids the synthetic generator's
  slow step. Generating five million synthetic routes spends about two minutes
  parsing YAML in pure Python (measured locally 2026-12-08: Mako render 6.5 s,
  `yaml.safe_load` 110 s).
- IPv6 is out of scope until strand 6 selects IPv6 workloads.
