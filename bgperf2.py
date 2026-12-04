#!/usr/bin/env python3
#
# Copyright (C) 2015, 2016 Nippon Telegraph and Telephone Corporation.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import argparse
import run_lifecycle
# `X as X` marks a name this module does not use itself but re-exports:
# run_lifecycle reads it as `runtime.X` from this module, or a test patches or
# calls it here. Removing one breaks real runs while the unit tests pass.
from batch_cells import (DEFAULT_PATH_DIVERSITY, DEFAULT_RECEIVERS,
                         UNMARKED_MONITOR, PREFIX_SCOPES, MRT_TESTER_TYPES,
                         SYNTHETIC_TESTER_TYPES, TESTER_TYPES,
                         MAX_SUGGESTED_PEERS as MAX_SUGGESTED_PEERS,
                         _is_positive_count,
                         _divisors_near as _divisors_near,
                         resolve_prefix_scope, cell_monitor,
                         construct_batch_cells, batch_cell_id, batch_cell_key,
                         BatchLoader, expand_target_versions)
import glob
import hashlib
import signal
import json
import os
import random
import sys
import threading
import yaml
import time
import shutil as shutil
import netaddr
import datetime
from collections import defaultdict
from pathlib import Path
from argparse import ArgumentParser
from itertools import islice, product
from pyroute2 import IPRoute as IPRoute
from socket import AF_INET as AF_INET
from psutil import virtual_memory
import subprocess
from subprocess import check_output
from lazy_runtime import module as lazy_module
plt = lazy_module('matplotlib.pyplot')
np = lazy_module('numpy')
from base import *
from exabgp import ExaBGP, ExaBGP_MRTParse
from gobgp import GoBGP
from bird import BIRD, BIRDTarget
from frr import FRRoutingTarget
from frr_compiled import FRRoutingCompiled, FRRoutingCompiledTarget
from rustybgp import RustyBGP, RustyBGPTarget
from rustbgpd import RustBGPD, RustBGPDTarget
from holo import Holo, HoloTarget
from zebra_rs import ZebraRS, ZebraRSTarget
from bio_routing import BioRouting, BioRoutingTarget
from maghemite import Maghemite, MaghemiteTarget
from openbgp import OpenBGP, OpenBGPTarget
from flock import Flock, FlockTarget
from srlinux import SRLinuxTarget
from junos import JunosTarget
from eos import EosTarget
from tester import (ExaBGPTester, BIRDTester, carries_policy_blocks,
                    check_policy_blocks)
from mrt_tester import ExaBGPMrtTester
from bgpdump2 import Bgpdump2, Bgpdump2Tester
from monitor import Monitor, Receiver, SinkMonitor, SinkReceiver
from sink import SINK_CLOCK_OFFSET_LIMIT_NS, Sink
from convergence import ConvergenceTracker as ConvergenceTracker
from role_cpu import (ROLE_CPU_INTERVAL_S, RoleCpuRecorder as RoleCpuRecorder,
                      cgroup_dir_for_pid,
                      read_effective_cpuset, read_members)
from stop import CellCancelled, StopRequested, StopSignal
from prefix_length import (DEFAULT_PREFIX_LENGTH,
                           resolve_prefix_length as _resolve_prefix_length,
                           announced_prefix_length, walk_exclusions)
from import_policy import (scenario_policy_blocks,
                           resolve_tester_attributes as _resolve_tester_attributes,
                           resolve_import_policy as _resolve_import_policy,
                           DEFAULT_POLICY_RULES, POLICY_MATCHES, POLICY_HITS,
                           SCENARIO_KEY as IMPORT_POLICY_KEY,
                           expected_counts as policy_expected_counts,
                           scenario_import_policy,
                           count_failure as policy_count_failure)  # noqa: F401 -- runtime.policy_count_failure
from policy import (DEFAULT_POLICY_RELOAD_BLOCKS,
                    PolicyReloadConfigurationError, PolicyReloadTracker,
                    policy_reload_counts, rejected_block_indexes,
                    rejected_peer_asns)
from churn import (ChurnBurstTracker, ChurnConfigurationError,
                   DEFAULT_CHURN_BURSTS, DEFAULT_CHURN_PREFIXES,
                   churn_operation_counts)
from contention import (describe_contention, foreign_cpu_report,
                        free_space_bytes, is_memory_backed, own_process_tree,
                        sample_processes)
from findings import (FINDINGS_SCHEMA, POLICY_VERSION, derive_findings,
                      describe_findings as describe_findings, policy_failure)
from measurements import (EVENT_ARTIFACT_SCHEMA, ChurnEventRecorder,
                          ExportEventRecorder as ExportEventRecorder,
                          MonitorEventRecorder as MonitorEventRecorder,
                          PolicyReloadEventRecorder,
                          TesterEventRecorder as TesterEventRecorder,
                          event_artifact, export_poll_can_stop,
                          monitor_metrics as monitor_metrics, natural_key,
                          SinkDates, sink_event_dates,
                          tester_fleet_metrics,
                          tester_metrics)
from settings import dckr
from summary import describe_batch_summary, summarize_batch
from queue import Empty as QueueEmpty, Queue as Queue
from mako.template import Template
from packaging import version
from docker.types import IPAMConfig as IPAMConfig, IPAMPool as IPAMPool
import re
import statistics

# The daemons bgperf2 can build images for, keyed by the name used on the
# command line (`update <name>`) and in batch yaml. Adding a daemon here is
# what makes `prepare`, `update`, `doctor` and --version know about it.
BUILDABLE_IMAGES = {
    'exabgp': ExaBGP,
    'exabgp_mrtparse': ExaBGP_MRTParse,
    'gobgp': GoBGP,
    'bird': BIRD,
    'rustybgp': RustyBGP,
    'rustbgpd': RustBGPD,
    'holo': Holo,
    'zebra-rs': ZebraRS,
    'bio-routing': BioRouting,
    'maghemite': Maghemite,
    'openbgp': OpenBGP,
    'flock': Flock,
    'frr_c': FRRoutingCompiled,
    'bgpdump2': Bgpdump2,
    # The purpose-built monitor (measurement plan Phase 7), probed by `verify`
    # through MONITOR_CLASSES as the class that runs it.
    'sink': Sink,
}

# What `prepare` builds, in order. Flock and the commercial NOSes are left out:
# they are downloaded rather than compiled.
PREPARE_IMAGES = ['exabgp', 'exabgp_mrtparse', 'gobgp', 'bird', 'rustybgp', 'rustbgpd', 'holo', 'zebra-rs', 'bio-routing', 'maghemite',
                  'openbgp', 'frr_c', 'bgpdump2', 'sink']

# Targets `bench -t` accepts. The class both selects the daemon's behaviour and
# supplies the image naming used to resolve --version.
# The class each image runs as when it is a load generator rather than the
# target. `verify` probes through these so it exercises the MRO bench really
# builds -- probing a daemon base class is exactly the blind spot that let
# rustybgp read its version with GoBGP's parser: correct on the base, wrong
# through the real subclass.
TESTER_CLASSES = {
    'exabgp': ExaBGPTester,
    'exabgp_mrtparse': ExaBGPMrtTester,
    'bgpdump2': Bgpdump2Tester,
    'bird': BIRDTester,
}

# GoBGP is only ever the measurement instrument -- the monitor, and the export
# receivers, which subclass it. It was removed as a target and as an MRT
# generator on 2026-09-29: too slow to be worth benchmarking, and as a
# generator it became the bottleneck itself. Its image is still built and must
# still be probed, and through the class that really runs it, for the same
# reason TESTER_CLASSES exists.
#
# The sink is the purpose-built replacement (measurement plan Phase 7). It is
# probed as `SinkMonitor`, not `Sink`, for the same reason: that class mixes
# the monitor role into the daemon, and an MRO is exactly where rustybgp's
# version parser went wrong.
MONITOR_CLASSES = {
    'gobgp': Monitor,
    'sink': SinkMonitor,
}

# Which of them a run measures with (`--monitor`; batch: `monitor:`, a *test*
# key). The sink is the default since measurement plan 7d. GoBGP stays
# selectable as the reference a sink result can be re-checked against, one cell
# at a time -- the bridge block that would have compared the two up front (7c)
# was dropped by the operator in favour of re-benching.
MONITOR_TYPES = tuple(MONITOR_CLASSES)
DEFAULT_MONITOR = 'sink'
# The class each monitor's export receivers run as. A receiver is a monitor
# nothing reads (`monitor.Receiver`), so it follows the run's instrument.
RECEIVER_CLASSES = {
    'gobgp': Receiver,
    'sink': SinkReceiver,
}


def run_monitor(args):
    '''The monitor a run measures with, from `--monitor` or its default.'''
    return getattr(args, 'monitor', None) or DEFAULT_MONITOR


def batch_test_monitor(test):
    '''The monitor a batch test measures with: its `monitor:`, or the default.

    The one reading of a test, for `expand_batch_cells()` and
    `check_batch_monitor_images()` both, so the image checked is the image
    run. (A cell or a parsed cell id is read with `cell_monitor()`, which is a
    different question: there an absent key is the unmarked instrument.)
    '''
    return test.get('monitor') or DEFAULT_MONITOR


TARGET_CLASSES = {
    'bird': BIRDTarget,
    'frr_c': FRRoutingCompiledTarget,
    'rustybgp': RustyBGPTarget,
    'rustbgpd': RustBGPDTarget,
    'holo': HoloTarget,
    'zebra-rs': ZebraRSTarget,
    'bio-routing': BioRoutingTarget,
    'maghemite': MaghemiteTarget,
    'openbgp': OpenBGPTarget,
    'flock': FlockTarget,
    'srlinux': SRLinuxTarget,
    'junos': JunosTarget,
    'eos': EosTarget,
}


def target_image(target, version=None, image=None):
    '''Resolve the docker image a bench run should use.

    An explicit --image always wins -- it is the escape hatch for an image
    bgperf2 did not build. Otherwise the version selects a tag, and a missing
    one raises ImageNotBuilt with the command that would create it.
    '''
    if image:
        return image
    return TARGET_CLASSES[target].require_image(version)


def run_name(args):
    '''Name a run for the CSV and for graph filenames.

    An explicit label wins; otherwise a version has to appear in the name or
    two versions of the same daemon are indistinguishable in the results.

    A repetition is part of a run's identity, not a footnote to it: this is the
    CSV's name column and the label on every graph bar, and `bench_output_prefix()`
    builds each of the run's filenames from it, so two passes of one cell sharing
    a name leaves two rows nothing can tell apart and has the second replace the
    first's files. `batch()` sets `repetition` only when a test asks for more than
    one pass, so a single-pass batch keeps the names it has always had -- and the
    cell id agrees with it, or resume can mix the two.
    '''
    name = args.target
    if 'label' in args and args.label:
        name = args.label
    else:
        version = getattr(args, 'version', None)
        if version:
            name = '{0} {1}'.format(args.target, version)
    repetition = getattr(args, 'repetition', None)
    if repetition:
        name = '{0} #{1}'.format(name, repetition)
    return name


def bench_output_prefix(args):
    '''The filename stem every artifact a run writes is built from.

    One function because a run's evidence is only preserved if every piece of
    it is named by the same dimensions: `<prefix>.events.json`,
    `<prefix>.versions.json` and the per-run PNGs are written with `os.replace`
    or a plain `open(..., 'w')`, so any dimension the batch iterates and this
    stem omits means the last cell along it silently replaces the others.

    `filter_test` is one of those dimensions -- `benchmarks/2026-filters.yaml`
    runs the same target and table under three policies -- and it is appended
    only when set, so an unfiltered run keeps the name it has always had.
    '''
    parts = [run_name(args).replace(' ', '_'),
             str(getattr(args, 'tester_type', None)),
             str(args.prefix_num),
             str(args.neighbor_num)]
    filter_test = getattr(args, 'filter_test', None)
    if filter_test:
        parts.append(str(filter_test).replace(' ', '_'))
    # Path diversity is the other dimension a batch can hold constant per test
    # while two tests in one config differ along it, and nothing else in this
    # stem carries it -- the peer count and the per-peer prefix count are the
    # same for a disjoint run and a run whose peers compete. Appended only when
    # it is not the default, so an existing run keeps the name it has always
    # had.
    diversity = getattr(args, 'path_diversity', None) or DEFAULT_PATH_DIVERSITY
    if diversity != DEFAULT_PATH_DIVERSITY:
        parts.append('pd{0}'.format(diversity))
    # The export fan-out is the same kind of dimension and carried the same
    # way: nothing else in this stem moves with it, so two tests differing only
    # in `receivers` would write every per-run artifact over each other.
    receivers = getattr(args, 'receivers', None) or DEFAULT_RECEIVERS
    if receivers != DEFAULT_RECEIVERS:
        parts.append('rx{0}'.format(receivers))
    # And the prefix length, on the same rule: a /24 table and a /32 table of
    # one shape are the same peers and the same per-peer count everywhere else
    # in this stem. Only away from /32, so every existing name is unchanged.
    prefix_length = getattr(args, 'prefix_length', None) or DEFAULT_PREFIX_LENGTH
    if prefix_length != DEFAULT_PREFIX_LENGTH:
        parts.append('pl{0}'.format(prefix_length))
    # And the generator's per-block attributes, on the same rule: a run that
    # carries them and one that does not are the same table everywhere else in
    # this stem, and the comparison between them is the reason the flag exists.
    if getattr(args, 'tester_attributes', False):
        parts.append('ta')
    # And the import policy, on the same rule: its three dimensions are the
    # whole difference between a policy cell and its attributes-only baseline.
    policy_rules = getattr(args, 'policy_rules', None) or DEFAULT_POLICY_RULES
    if policy_rules:
        match = getattr(args, 'policy_match', None)
        hit = getattr(args, 'policy_hit', None)
        if match not in POLICY_STEM_MATCH or hit not in POLICY_HITS:
            # Only resolve_import_policy_args() makes these whole; a caller
            # that skipped it must not get a name for a policy nobody chose.
            raise ValueError(
                '--policy-rules {0} needs a resolved --policy-match and '
                '--policy-hit to name its run, got {1!r} and {2!r}'.format(
                    policy_rules, match, hit))
        parts.append('po{0}{1}{2}'.format(
            policy_rules, POLICY_STEM_MATCH[match], hit))
    # And the churn workload, on the same rule: two tests in one batch config
    # differing only in how much of the table they withdraw, or in how many
    # times, are the same peers and the same per-peer prefix count everywhere
    # else in this stem. The burst count is part of it because a longer
    # sequence is a different run, not more of the same one -- the artifact
    # holds one entry per burst.
    churn_prefixes = getattr(args, 'churn_prefixes', None) or DEFAULT_CHURN_PREFIXES
    if churn_prefixes != DEFAULT_CHURN_PREFIXES:
        parts.append('ch{0}x{1}'.format(
            churn_prefixes,
            getattr(args, 'churn_bursts', None) or DEFAULT_CHURN_BURSTS))
    # And the policy reload, on the same rule: two tests differing only in how
    # much of the table the new policy rejects are the same peers and the same
    # per-peer prefix count everywhere else in this stem, so without it each
    # would overwrite the other's events, versions and PNGs.
    reload_blocks = (getattr(args, 'policy_reload_blocks', None)
                     or DEFAULT_POLICY_RELOAD_BLOCKS)
    if reload_blocks != DEFAULT_POLICY_RELOAD_BLOCKS:
        parts.append('pr{0}'.format(reload_blocks))
    # And the core layout: a pinned run and an unpinned run of one cell are
    # the same workload everywhere else in this stem -- the comparison Phase 3
    # of the daemon comparison exists to make -- so without it the second
    # would replace the first's artifacts.
    pin = getattr(args, 'pin', None)
    if pin:
        parts.append(pin_stem(pin))
    # And the instrument: one cell measured with each monitor -- a sink result
    # re-checked under GoBGP -- is the same workload everywhere else in this
    # stem, so without it the second would replace the first's artifacts.
    # Marked away from UNMARKED_MONITOR, so the default (the sink) is the
    # marked one and every GoBGP artifact keeps its pre-Phase-7 name.
    monitor = run_monitor(args)
    if monitor != UNMARKED_MONITOR:
        parts.append('mon-{0}'.format(monitor))
    return '_'.join(parts)


def path_diversity_groups(neighbor_num, diversity):
    """How many distinct prefix blocks a fleet of this shape announces.

    The one place this arithmetic lives, because two things a hundred lines
    apart have to agree about it: the block `gen_conf()` gives each neighbour,
    and the monitor's check-point. The monitor counts what the target
    *re-advertises*, which is one best path per prefix -- so the check-point is
    the number of distinct prefixes, `groups * p`, and not the number offered,
    `n * p`. Wrong in one direction it is a run that can never converge and
    polls until `STUCK_SAMPLES`; wrong in the other it reports CONVERGED on a
    fraction of the table, which is the failure with no symptom.

    It refuses an inexact division rather than truncating it. Every operator
    path reaches `resolve_path_diversity()` first and gets a message naming
    peer counts that work, so a raise here is a rule that was applied nowhere
    -- and the alternative is a fleet whose last group announces a block with
    fewer competing paths than the rest, silently.
    """
    if not _is_positive_count(diversity) or neighbor_num % diversity:
        raise ValueError(
            'path diversity {0!r} does not divide {1!r} peers into equal '
            'groups'.format(diversity, neighbor_num))
    return neighbor_num // diversity


def _diversity_divisors_near(neighbor_num, diversity):
    """Group sizes closest to the one asked for that divide this fleet.

    Both ends are usable here and neither needs the bounding
    `_divisors_near()` applies to peer counts: 1 is the disjoint workload
    bgperf has always run and `neighbor_num` itself is every peer announcing
    one shared block, so both are answers rather than degenerate advice. The
    search is over the divisors of a peer count rather than of a full-table
    RIB, so it is cheap enough to enumerate whole.
    """
    divisors = [d for d in range(1, neighbor_num + 1) if neighbor_num % d == 0]
    below = max((d for d in divisors if d < diversity), default=None)
    above = min((d for d in divisors if d > diversity), default=None)
    return [d for d in (below, above) if d]


def resolve_path_diversity(diversity, neighbor_num, tester_type=None,
                           prefix_scope=None):
    """How many peers announce each prefix block, checked before any container.

    `gen_conf()` has only ever generated disjoint prefixes, so every peer under
    test announces routes nobody else has and the target never runs a best-path
    selection between competing paths. That is not what a router does with a
    full table: the same prefix arrives from several neighbours and the work is
    choosing between them, holding the losers, and re-running the choice when
    one is withdrawn. A benchmark that never presents a second path for a
    prefix measures reception and re-advertisement and calls it convergence.

    Above 1 the peers are dealt into groups of `diversity` and each group
    announces one shared block, so the fleet offers `n * p` paths for
    `(n / diversity) * p` distinct prefixes.

    Four things are refused rather than interpreted, and each is silent if it
    is not:

    - **An MRT generator**, where `gen_conf()` synthesises no paths at all --
      the diversity of an MRT run is whatever the file holds -- and the monitor
      check-point comes straight from `-p`. Accepting it would print a
      diversity into the manifest of a run that had none.
    - **`--prefix-scope total`**, because `the whole table` then has two
      readings that differ by exactly this number: the paths offered, and the
      distinct prefixes the target ends up holding. Both are defensible and
      neither is written down, so the combination is refused rather than
      guessed at -- the reading would reach the `prefixes per peer` column, the
      cell identity and every artifact name.
    - **More diversity than there are peers**, which cannot be honoured at all.
    - **An inexact division**, for the same reason `resolve_prefix_scope()`
      refuses one: the remainder group announces a block with fewer competing
      paths than the rest, so `diversity` is a number true of none of the
      table, and the monitor's check-point stops being `groups * p`.

    Returns the diversity itself. `path_diversity_groups()` turns it into the
    block count, which is the number the monitor and the accounting care about.
    """
    if diversity is None:
        return DEFAULT_PATH_DIVERSITY
    if not _is_positive_count(diversity):
        raise ValueError(
            '--path-diversity must be a whole number of 1 or more, got '
            '{0!r}'.format(diversity))
    if diversity == DEFAULT_PATH_DIVERSITY:
        # The workload bgperf has always run, and the default every existing
        # command line and batch config carries implicitly. None of the
        # refusals below may fire on it or they refuse runs that predate this
        # flag entirely.
        return DEFAULT_PATH_DIVERSITY
    if tester_type in MRT_TESTER_TYPES:
        raise ValueError(
            "--path-diversity does not apply to the '{0}' tester: it plays "
            'back an MRT file, so its paths are whatever that file holds and '
            'none of them are generated here'.format(tester_type))
    # A *recognised* scope that is not the default. An unrecognised one is a
    # typo, and blaming the combination for it sends the operator to remove the
    # diversity -- after which the same `prefix_scope: totl` produces the
    # "unknown prefix scope" it should have produced first time. A refusal has
    # to name the fault, not the nearest rule it happens to trip.
    if prefix_scope in PREFIX_SCOPES and prefix_scope != 'per-peer':
        raise ValueError(
            '--path-diversity {0} and --prefix-scope {1} are not defined '
            'together: under path diversity a fleet offers n * p paths for '
            '(n / {0}) * p distinct prefixes, so `the whole table` has two '
            'readings that differ by {0} and neither is written down. State '
            'the per-peer count under the default per-peer scope '
            'instead'.format(diversity, prefix_scope))
    if not _is_positive_count(neighbor_num):
        raise ValueError(
            '--path-diversity needs a whole number of peers to group, got '
            '{0!r}'.format(neighbor_num))
    if diversity > neighbor_num:
        raise ValueError(
            '--path-diversity {0} asks {0} peers to announce each block and '
            'there are {1}'.format(diversity, neighbor_num))
    if neighbor_num % diversity:
        # There is always advice: `diversity` is at least 2 here and 1 divides
        # every peer count, so the downward end is never empty.
        groups = _diversity_divisors_near(neighbor_num, diversity)
        raise ValueError(
            '--path-diversity {0} does not divide {1} peers into equal groups '
            '({2} left over). The remainder group would announce a block with '
            'fewer competing paths than the rest, so {0} paths per prefix '
            'would be true of none of the table; use {3} instead, or a peer '
            'count that {0} divides'.format(
                diversity, neighbor_num, neighbor_num % diversity,
                ' or '.join(str(d) for d in groups)))
    return diversity


def resolve_receivers(receivers):
    """The validated export fan-out, checked before any container starts.

    Deliberately unconstrained by the things `--path-diversity` and
    `--prefix-scope` are constrained by. A receiver is a *target-side* session:
    it is not a route source, so it does not interact with the generator, and
    an MRT run has the same reason to want export fan-out as a synthetic one.
    The only rules are that it is a count, and that a run whose sessions come
    from a scenario file states them there rather than here -- which is
    `bench()`'s and `check_batch_test()`'s to refuse, since only they know
    whether a file was named.
    """
    if receivers is None:
        return DEFAULT_RECEIVERS
    if (not isinstance(receivers, int) or isinstance(receivers, bool)
            or receivers < 0):
        raise ValueError(
            '--receivers must be a whole number of 0 or more, got '
            '{0!r}'.format(receivers))
    return receivers


# The roles `--pin` gives cores to, in the order the canonical form writes
# them. `receivers` is a role only on a run that has receivers.
from cpu_pinning import (parse_cpu_list, format_cpu_list as format_cpu_list, resolve_pin,
                         format_pin, parse_pin, pin_cpusets, pin_stem)


def host_cpus():
    '''The CPU ids Docker will accept in a cpuset: the host's online CPUs.

    Read from sysfs rather than `os.sched_getaffinity()`, which is this
    process's own mask and says nothing about what a container may be given.
    '''
    try:
        with open('/sys/devices/system/cpu/online') as f:
            return parse_cpu_list(f.read().strip())
    except (OSError, ValueError):
        return frozenset(range(os.cpu_count() or 1))


def pinned_tester_containers(names, cpuset_of):
    '''The tester containers among `names` that carry a cpuset.'''
    prefixes = tuple(cls.CONTAINER_NAME_PREFIX for cls in TESTER_CLASSES.values())
    return sorted((name for name in names
                   if name.startswith(prefixes) and cpuset_of(name)),
                  key=natural_key)


def reused_generator_prefix_lengths(names, binds_of, length):
    '''Reused generators announcing a length other than `length`.

    `{'<container>:<config>': announced length}`, for the tester containers
    among `names`. Each is read through the directory *that container* has
    bind-mounted, from `binds_of(name)` (Docker's `HostConfig.Binds`), never
    through this run's `--dir`/`--bench-name`: container names are fixed, so
    the generators `-r` reuses may have been started by a run in another
    directory. Reading only theirs also leaves alone a config some other
    generator left in a role directory this run does not reuse.

    Each config is read up to its first route by
    `prefix_length.announced_prefix_length()`, which raises for a route it
    cannot read. A synthetic generator (BIRD, ExaBGP) none of whose configs
    yields a route raises too: its directory was cleaned or never mounted,
    and the daemon is still announcing what it was started with, so finding
    nothing is not evidence of nothing stale. An MRT generator's configs hold
    no synthetic routes and are not required to.
    '''
    synthetic = (BIRDTester.CONTAINER_NAME_PREFIX,
                 ExaBGPTester.CONTAINER_NAME_PREFIX)
    stale = {}
    for name, paths in _reused_generator_configs(names, binds_of):
        read = False
        for path in paths:
            try:
                with open(path, errors='replace') as f:
                    announced = announced_prefix_length(f)
            except OSError:
                continue
            if announced is None:
                continue
            read = True
            if announced != length:
                stale['{0}:{1}'.format(name, os.path.basename(path))] = \
                    announced
        if not read and name.startswith(synthetic):
            raise ValueError('{0} has no readable generator config in the '
                             'directory it mounts'.format(name))
    return stale


def _reused_generator_configs(names, binds_of):
    '''`(container, [config path, ...])` for each tester container in `names`,
    read through the directories it bind-mounts, in natural name order.'''
    prefixes = tuple(cls.CONTAINER_NAME_PREFIX for cls in TESTER_CLASSES.values())
    for name in sorted((n for n in names if n.startswith(prefixes)),
                       key=natural_key):
        paths = []
        for bind in binds_of(name) or ():
            host_dir = bind.split(':', 1)[0]
            if not os.path.isabs(host_dir):
                # A named volume, not a directory on this host.
                continue
            paths.extend(sorted(glob.glob(
                os.path.join(glob.escape(host_dir), '*.conf'))))
        yield name, paths


def reused_generators_with_attributes(names, binds_of):
    '''Reused generator configs that carry per-block policy attributes.

    The other direction of the `--tester-attributes` refusal under `-r`: a run
    without the flag reusing generators a `ta` run started would send the
    attributes under a stem and manifests that say it did not. Read through
    each container's own bind mount, as `reused_generator_prefix_lengths()`
    reads, which has already refused a synthetic generator with nothing
    readable.
    '''
    carrying = []
    for name, paths in _reused_generator_configs(names, binds_of):
        for path in paths:
            try:
                with open(path, errors='replace') as f:
                    if carries_policy_blocks(f):
                        carrying.append('{0}:{1}'.format(
                            name, os.path.basename(path)))
            except OSError:
                continue
    return carrying


def surplus_receiver_names(container_names, wanted):
    """Receiver containers a previous run left that this one does not want.

    `Container.run()` removes and recreates a container it finds by name, so
    receivers 0..wanted-1 are rebuilt and re-peered on every run exactly as the
    monitor is -- including under `-r/--repeat`, which reuses the *tester*
    containers and has never reused the monitor. What that does not cover is a
    run asking for fewer receivers than the last one built: `--repeat` skips
    `remove_old_containers()`, so the surplus stays up, and a
    dynamic-neighbour target's `neighbor range 10.0.0.0/8` accepts every one of
    them. The target would then export to sessions the artifact name, the
    manifest and the `min free mem` column know nothing about.

    Named by index rather than counted, because the count is what is wrong in
    that situation: a container whose index is at or above `wanted` is one this
    run did not ask for, whether or not it is still running.
    """
    surplus = []
    for name in container_names:
        if not name.startswith(Receiver.CONTAINER_NAME_PREFIX):
            continue
        index = name[len(Receiver.CONTAINER_NAME_PREFIX):]
        # An unparseable suffix is not this scheme's container; leaving it
        # alone is safer than removing something on a guess.
        if index.isdigit() and int(index) >= wanted:
            surplus.append(name)
    return surplus


SINGLE_TABLE_REFUSAL = (
    '{0} is refused: no target implements it, so it would change nothing that '
    'runs. BIRD, the only daemon that ever read it, has built one shared table '
    'with or without it since it moved to dynamic neighbours in 2021, and every '
    'other target never read it at all. Remove it; see bgperf2-0ma.')


def refuse_single_table(value, where):
    """Refuse a request for single-table mode, wherever it arrives.

    The flag reached nothing: `BIRDTarget` held the only code that read it, in
    a per-neighbour path nothing had run since 2021, and even that dropped the
    `sorted` and `secondary` it computed. A flag that quietly does nothing is
    read next time as one that did something -- the baseline published `bird
    -s` and `bird` as two configurations that were one -- so it is refused at
    all four entry points rather than accepted. A YAML `false` or an absent
    key is not a request, so an older file that spells the default out still
    runs; anything else truthy is -- including a quoted `"false"`, which the
    old code also read as true and published as `-s`.
    """
    if value:
        raise ValueError(SINGLE_TABLE_REFUSAL.format(where))


def render_scenario(text):
    return yaml.safe_load(Template(text).render())


def refuse_scenario_single_table(scenario, where):
    """The same refusal, for a parsed scenario's own `single-table` key."""
    target = scenario.get('target') if isinstance(scenario, dict) else None
    refuse_single_table(
        target.get('single-table') if isinstance(target, dict) else None, where)


def scenario_receivers(conf):
    """The receiver list a parsed scenario declares, checked before it is used.

    `resolve_receivers()` guards every path that *builds* a scenario; this
    guards the one path that is handed one. An operator mirroring the CLI flag
    into a scenario file as `receivers: 3` otherwise reached
    `enumerate(conf['receivers'])` and `scenario_neighbors()`'s `extend` as a
    bare `TypeError: 'int' object is not iterable`, and each entry has to carry
    the three fields every target's `gen_neighbor_config()` reads or the
    failure is a `KeyError` inside a config writer instead.
    """
    receivers = conf.get('receivers')
    if receivers is None:
        return []
    if not isinstance(receivers, list):
        raise ValueError(
            "scenario `receivers` must be a list of sessions, got {0!r}. It is "
            'not a count: each entry is one session, like the monitor '
            'entry'.format(receivers))
    required = ('as', 'router-id', 'local-address')
    for index, receiver in enumerate(receivers):
        if not isinstance(receiver, dict):
            raise ValueError(
                'scenario receiver {0} must be a session, got {1!r}'.format(
                    index, receiver))
        missing = [key for key in required if key not in receiver]
        if missing:
            raise ValueError(
                'scenario receiver {0} is missing {1}. A receiver carries the '
                'same fields as the monitor entry'.format(
                    index, ', '.join(missing)))
    return receivers


def describe_export_fanout_cost(receivers, monitor):
    """What the fan-out costs the host, said out loud before the run.

    Under the GoBGP monitor each receiver is a full GoBGP holding its own copy
    of the table, on the
    same host, and `min free mem (GB)` is host-wide -- so the fan-out lands in
    a published column, and `findings.py` turns a low value into the
    `low_free_memory` confounder, which withholds `limiting_component`
    entirely. A run can therefore be told its intervals include page pressure
    caused by memory it consumed on purpose.

    Deliberately not an estimate of how much, for the reason
    `LOG_SPACE_FLOOR_GB` is not one: what a GoBGP holds per route depends on
    the paths, and a number this function invented would be quoted back as
    though it had been measured. It names the mechanism and leaves the
    arithmetic to whoever knows the table.

    Under the sink each receiver holds a prefix set instead: far less, but
    still bgperf2's own memory in the same column, so the sentence names what
    is held rather than going quiet.
    """
    if not receivers:
        return None
    held = ('a set of the table\'s prefixes' if monitor == 'sink'
            else 'a full copy of the table')
    return ('export fan-out: {0} receiver{1} will each hold {2} on this host. '
            'That memory is bgperf2\'s own and is counted in the published '
            '`min free mem` column, where a low value becomes the '
            'low_free_memory confounder and withholds the '
            'verdict'.format(receivers, '' if receivers == 1 else 's', held))


def resolve_churn(churn_prefixes, churn_bursts, neighbor_num, prefix_num,
                  tester_type=None, filter_test=None):
    """The validated churn workload, checked before any container starts.

    Every run bgperf2 has published measures a table arriving at a daemon that
    has never seen it, and a router spends almost none of its life doing that.
    A churn burst withdraws a bounded block of each peer's prefixes and puts it
    back, so the target has to remove routes from a loaded table, re-run
    best-path selection for every prefix that had a competing path, and
    withdraw and re-advertise on every export session -- the work BIRD 3's
    worker threads exist to parallelise, and the work nothing here has been
    able to ask for.

    Four things are refused rather than interpreted, and each is silent if it
    is not:

    - **A burst count with no block to churn.** `--churn-bursts 5` on its own
      reads as a run that will do five bursts and does none: nothing is
      withdrawn, the sequence never starts, and the stem and the manifest would
      record a churn workload the run did not have.
    - **A block larger than what a peer announces.** `split_churn_paths()`
      would have nothing to leave in the stable protocol past the whole list,
      and the arithmetic is against the *per-peer* count, so this is checked
      after `--prefix-scope total` has been divided out.
    - **Any generator but the synthetic BIRD one.** The block is switched with
      that generator's own `birdc disable`/`enable` on a static protocol
      bgperf2 wrote. An MRT injector plays a file back once and has no such
      handle; ExaBGP's config here is equally static. Accepting it would start
      a sequence whose withdrawals no generator performs, and the only symptom
      would be a stall five minutes in that reads as a stuck target.
    - **A policy filter.** A burst completes when the monitor's count has
      fallen by the whole distinct block, and a policy that drops part of that
      block means the target never held it -- so the count cannot fall that
      far, the burst stalls, and a correctly filtered run is published as a
      failed one. Defining churn under a filter means deciding what fraction of
      a filtered block a burst is entitled to expect, which is its own change
      set with its own tests.

    Returns `(per-peer churn prefixes, bursts)`. Zero prefixes is no churn at
    all, and every existing command line and batch config carries it.
    """
    if churn_bursts is None:
        churn_bursts = DEFAULT_CHURN_BURSTS
    if churn_prefixes in (None, DEFAULT_CHURN_PREFIXES):
        if churn_bursts != DEFAULT_CHURN_BURSTS:
            raise ValueError(
                '--churn-bursts {0} has nothing to churn: a burst withdraws '
                'and re-announces a block of prefixes, so set '
                '--churn-prefixes as well'.format(churn_bursts))
        return DEFAULT_CHURN_PREFIXES, DEFAULT_CHURN_BURSTS
    if not _is_positive_count(churn_prefixes):
        raise ValueError(
            '--churn-prefixes must be a whole number of 1 or more, got '
            '{0!r}'.format(churn_prefixes))
    if not _is_positive_count(churn_bursts):
        raise ValueError(
            '--churn-bursts must be a whole number of 1 or more, got '
            '{0!r}'.format(churn_bursts))
    if tester_type != 'bird':
        raise ValueError(
            "--churn-prefixes does not apply to the {0!r} tester: a burst is "
            "issued with the generator's own `birdc disable`/`enable` on a "
            'static protocol bgperf2 wrote, and only the synthetic bird '
            'generator has one. Use -g bird'.format(tester_type))
    if filter_test:
        raise ValueError(
            '--churn-prefixes and --filter_test {0} are not defined together: '
            "a burst completes when the monitor's count has fallen by the "
            'whole churn block, and a policy that drops part of that block '
            'makes that count unreachable -- so the burst would stall and a '
            'filtered run would be published as a failed one'.format(
                filter_test))
    if not _is_positive_count(prefix_num):
        raise ValueError(
            '--churn-prefixes needs a whole number of prefixes per peer to '
            'take a block from, got {0!r}'.format(prefix_num))
    if churn_prefixes > prefix_num:
        raise ValueError(
            '--churn-prefixes {0} is larger than the {1} prefix(es) each peer '
            'announces'.format(churn_prefixes, prefix_num))
    if not _is_positive_count(neighbor_num):
        raise ValueError(
            '--churn-prefixes needs a whole number of peers to churn, got '
            '{0!r}'.format(neighbor_num))
    return churn_prefixes, churn_bursts


def policy_reload_target_supported(target):
    """Whether this target daemon can be told to re-evaluate a loaded table.

    Asked of the class that really runs the image rather than of a list of
    names kept here, for the reason `verify` probes through `TARGET_CLASSES`:
    a second list is a second thing to forget when a daemon gains the
    mechanism.
    """
    cls = TARGET_CLASSES.get(target)
    return bool(cls and getattr(cls, 'SUPPORTS_POLICY_RELOAD', False))


def resolve_policy_reload(blocks, neighbor_num, diversity=None, target=None,
                          tester_type=None, filter_test=None,
                          churn_prefixes=None, churn_bursts=None,
                          repeat=False):
    """The validated policy reload, checked before any container starts.

    Every workload before this one measures a target *acquiring* routes. A
    reload measures the other thing a router spends its life doing: carrying a
    full table while the policy over it changes. The daemon re-reads its
    configuration, re-evaluates its import policy against routes it already
    holds, and withdraws the rejected ones from every export session, with the
    BGP sessions staying up throughout.

    The workload is stated in **blocks** -- the prefix blocks
    `--path-diversity` deals the fleet into, one per peer at the default -- and
    the policy rejects the last `blocks` of them. Whole blocks, because a block
    is what the monitor can see: rejecting some peers of a shared block leaves
    the prefix behind a surviving path, so the target does real best-path work
    and the count does not move, and a reload that cannot be observed to
    complete is one that stalls.

    Five things are refused rather than interpreted:

    - **A target that has no mechanism.** The reload is that daemon's own
      reconfigure command over the config file bgperf2 wrote, and only BIRD has
      one here. Accepting another would converge a run and then find out, with
      the only symptom a stall that reads as a stuck target.
    - **An MRT generator.** The policy selects a block by the peer AS bgperf2
      assigned, and an MRT injector replays the AS paths in the file; `-p` is
      the whole table there rather than a per-peer count, so neither the
      selection nor the expected count survives.
    - **A policy filter.** The target's import filter is already the policy
      under test, and the reload's filter is written into the same place -- so
      a run would be changing two policies at once and attributing the result
      to one. Composing them means deciding what a reload *on top of* `transit`
      rejects, which is its own change set with its own expected counts.
    - **A churn workload.** Both run against the converged table off the same
      monitor samples, so running both means fixing an order, and the second
      would take the first's outcome as its baseline. Nothing in the row, the
      stem or the manifest would say which order ran. Deferred deliberately,
      like `--prefix-scope total` under `--path-diversity`.
    - **`-r/--repeat`.** The count the reload completes on is
      `blocks x prefixes per peer`, and under repeat the per-peer count on the
      command line is not necessarily the count the reused generators are
      announcing -- bgperf2 regenerates the scenario but keeps whatever tester
      containers it finds. Measured: `-n 4 -p 1000 -r` behind a `-p 10000` run
      converged at 40,000, expected the policy to leave 39,000, and the
      rejected peer took 10,000 with it. The collapse guard named it
      correctly, which is the point -- it named it after a full run, and this
      is knowable from the command line. Churn is refused here too, for a
      different reason.
    - **A block count the fleet cannot supply**, including every block:
      `rejected_block_indexes()` refuses that, because a target left holding
      nothing cannot be told from one that lost its sessions.

    `bench` and `batch` are the entry points. `config` deliberately does not
    take the flag at all: a reload is a runtime action on the target and
    changes no part of the scenario, so `config` has nothing to emit for it and
    offering it there would print a scenario that reads as though it encoded a
    workload it does not.

    Returns the validated block count. Zero is no reload, and every existing
    command line and batch config carries it.
    """
    if blocks in (None, DEFAULT_POLICY_RELOAD_BLOCKS):
        return DEFAULT_POLICY_RELOAD_BLOCKS
    if not _is_positive_count(blocks):
        raise ValueError(
            '--policy-reload-blocks must be a whole number of 1 or more, got '
            '{0!r}'.format(blocks))
    if target is not None and not policy_reload_target_supported(target):
        raise ValueError(
            '--policy-reload-blocks does not apply to the {0!r} target: the '
            "reload is the daemon's own reconfigure over the config bgperf2 "
            'wrote, and only {1} has one here'.format(
                target,
                ', '.join(sorted(name for name in TARGET_CLASSES
                                 if policy_reload_target_supported(name)))))
    if tester_type in MRT_TESTER_TYPES:
        raise ValueError(
            '--policy-reload-blocks does not apply to the {0!r} tester: the '
            'policy rejects a block by the peer AS bgperf2 assigned, and an '
            'MRT injector replays the AS paths in the file. -p is the whole '
            'table there too, so the count the reload should leave is not '
            '{1} x -p'.format(tester_type, blocks))
    if filter_test:
        raise ValueError(
            '--policy-reload-blocks and --filter_test {0} are not defined '
            "together: the target's import filter is already the policy under "
            'test and the reload is written into the same place, so the run '
            'would change two policies at once and attribute the result to '
            'one'.format(filter_test))
    if repeat:
        raise ValueError(
            '--policy-reload-blocks cannot be used with -r/--repeat: the count '
            'the reload completes on is blocks x prefixes per peer, and repeat '
            'reuses the generator containers as they are -- so -p need not be '
            'what they are announcing')
    churn = churn_flags_set(churn_prefixes, churn_bursts)
    if churn:
        raise ValueError(
            '--policy-reload-blocks and {0} are not defined together: both run '
            'against the converged table off the same monitor samples, so one '
            'would take the other\'s outcome as its baseline and nothing in '
            'the row or the artifacts would say which ran first'.format(
                ' and '.join(churn)))
    # `path_diversity_groups()` is the one place the block arithmetic lives,
    # and it refuses a diversity that does not deal the fleet into equal
    # groups. Reached through it rather than repeated, so the block a peer is
    # given and the block a policy rejects cannot drift apart.
    groups = path_diversity_groups(
        neighbor_num, diversity or DEFAULT_PATH_DIVERSITY)
    try:
        rejected_block_indexes(groups, blocks)
    except PolicyReloadConfigurationError as e:
        raise ValueError(str(e)) from None
    return blocks


def describe_policy_reload_workload(blocks, neighbor_num, prefix_num,
                                    diversity=None, mechanism=None):
    """What the reload will do, before the run rather than after it."""
    if not blocks:
        return None
    groups = path_diversity_groups(
        neighbor_num, diversity or DEFAULT_PATH_DIVERSITY)
    peers = blocks * (diversity or DEFAULT_PATH_DIVERSITY)
    return ('policy reload: once converged, an import policy rejecting {0} of '
            '{1} prefix block(s) -- {2} peer(s), {3} distinct prefix(es) -- is '
            'installed and applied with {4}. The sessions stay up, so what is '
            'measured is a loaded table being re-evaluated, not a second '
            'delivery'.format(blocks, groups, peers, blocks * prefix_num,
                              mechanism or "the target's own reload command"))


def unrun_policy_reload_evidence(args, status):
    """The reload section of a run that asked for one and issued none.

    A `run.policy_reload_blocks: 2` with no `policy_reload` section at all
    reads as a run that asked for no reload, which is the ambiguity the
    artifact exists to remove. The fallback lives here rather than at the
    branch that needs it for the reason the churn one does: that branch is
    inside `bench()`'s monitor loop, which no Docker-free test can drive, so a
    fix written there passes the whole suite even when it has been deleted.
    """
    if not (getattr(args, 'policy_reload_blocks', None)
            or DEFAULT_POLICY_RELOAD_BLOCKS):
        return None
    return {'reload_complete': False,
            'incomplete_reason': (
                'the run did not converge, so no policy reload was issued'
                if status == 'failed' else 'no policy reload was issued')}


def churn_flags_set(churn_prefixes, churn_bursts):
    """Which churn flags this run states, for the paths that refuse them all.

    One function because the refusals that key on "did the operator ask for
    churn" have to see *both* flags. `resolve_churn()` is only reached where a
    scenario is generated, so a path that refuses churn by looking at the block
    alone lets the burst count through in silence -- and a flag that does
    nothing quietly is the failure `--receivers`, `--path-diversity` and
    `--prefix-scope` all have explicit refusals for.
    """
    stated = []
    if (churn_prefixes or DEFAULT_CHURN_PREFIXES) != DEFAULT_CHURN_PREFIXES:
        stated.append('--churn-prefixes')
    if (churn_bursts or DEFAULT_CHURN_BURSTS) != DEFAULT_CHURN_BURSTS:
        stated.append('--churn-bursts')
    return stated


def unrun_churn_evidence(args, status):
    """The churn section of a run that asked for bursts and issued none.

    A run that never converged never reaches the sequence, and an artifact with
    `run.churn_prefixes: 4` and no `churn` section at all reads as a run that
    asked for no churn -- which is the ambiguity `event_artifact()` publishes
    the section from evidence alone to remove.

    Derived here rather than at the one call site that needs it today. That
    call site is inside `bench()`'s monitor loop, which no Docker-free test can
    drive, so a fix written there is one an unrelated edit can undo with the
    suite still green -- which is exactly how it was written first, and review
    caught it by deleting the argument and watching 1,067 tests pass.
    `write_event_artifact()` is the single place every run's document is built,
    so a path that forgets to say why no burst ran cannot exist.
    """
    if not (getattr(args, 'churn_prefixes', None) or DEFAULT_CHURN_PREFIXES):
        return None
    return {'sequence_complete': False,
            'incomplete_reason': (
                'the run did not converge, so no churn burst was issued'
                if status == 'failed' else 'no churn burst was issued')}


def describe_churn_workload(churn_prefixes, churn_bursts, neighbor_num,
                            groups):
    """What the bursts will do, said out loud before the run starts.

    The two operation counts differ by exactly the path diversity, and a reader
    who sees only one of them mis-sizes the workload by that factor. Printed
    rather than left to the artifact because the artifact is written at the end
    -- and a run that stalls in its third burst is one an operator wants to be
    able to recognise while it is happening.
    """
    if not churn_prefixes:
        return None
    counts = churn_operation_counts(neighbor_num, churn_prefixes, groups)
    return ('churn: {0} burst(s), each withdrawing and re-announcing {1} '
            'path(s) across {2} peer(s) for {3} distinct prefix(es) the '
            'monitor can see'.format(
                churn_bursts, counts['offered_withdrawals'], neighbor_num,
                counts['distinct_withdrawals']))


def resolve_prefix_length(length, tester_type=None, distinct_prefixes=None,
                          local_address_prefix=None, prefix_list_num=0,
                          filter_test=None, addresses=()):
    '''`prefix_length.resolve_prefix_length()` with this tool's MRT generators.'''
    return _resolve_prefix_length(length, tester_type, distinct_prefixes,
                                  local_address_prefix, MRT_TESTER_TYPES,
                                  prefix_list_num, filter_test, addresses)


# How the refusals name the three settings: the command-line flags, or the
# batch file's keys.
LOCAL_ADDRESS_FLAGS = ('--local-address-prefix', '--target-local-address',
                       '--monitor-local-address')
LOCAL_ADDRESS_KEYS = ('local_address_prefix', 'target_local_address',
                      'monitor_local_address')


def check_local_address_prefix(prefix, addresses=(None, None),
                               names=LOCAL_ADDRESS_FLAGS):
    '''Refuse a peering subnet whose target or monitor address `gen_conf()`
    cannot place, before any container is touched.

    `addresses` is `run_peering_addresses()`: the target and monitor
    addresses the run gave explicitly. For the ones it did not give, this
    computes what `gen_conf()` will: the target below the broadcast address,
    the monitor at the address as written plus two. `names` are what the
    messages call the prefix and the two addresses.

    - A defaulted target on a /31 or /32 has no broadcast address, so
      `gen_conf()` raised a TypeError after `bench()` had already removed the
      previous run's containers.
    - The target and the monitor, each given or defaulted, can land on one
      address: a /30 (`10.10.0.0/30`), a prefix written with host bits set
      (`10.10.0.4/29`), or an explicit address equal to the other's default.
    - A prefix written with host bits near the top of its block puts the
      default monitor outside the subnet (`10.10.0.6/29` puts it on
      10.10.0.8), where Docker cannot attach it, or on its broadcast address
      (`10.10.0.5/29` puts it on 10.10.0.7), which is no host's address. An explicit address outside
      the subnet is left alone: that layout is supported.
    - The flag is documented IPv4, and the addresses double as BGP router
      IDs, which are 32-bit, so an IPv6 prefix renders a scenario no daemon
      can run. It was never supported; now it is refused before the
      containers go rather than after.

    Only those are refused, plus addresses that do not parse. A prefix such as
    `10.10.5.0/16`, whose defaults fit, runs as it always has. Not checked:
    whether the subnet also holds every tester and receiver of the run (see
    docs/plans/static-checks.md, S6 outcome). `None` is left to the caller.
    '''
    prefix_name, target_name, monitor_name = names
    if prefix is None:
        return
    try:
        network = netaddr.IPNetwork(prefix)
    except (netaddr.AddrFormatError, ValueError, TypeError):
        raise ValueError('{0} must be an IPv4 prefix such as 10.10.0.0/16, '
                         'got {1!r}'.format(prefix_name, prefix)) from None
    if network.version != 4:
        raise ValueError('{0} must be an IPv4 prefix: its addresses are also '
                         'the BGP router IDs, got {1}'.format(prefix_name, prefix))

    def given(name, value):
        try:
            address = netaddr.IPAddress(value)
        except (netaddr.AddrFormatError, ValueError, TypeError):
            address = None
        if address is None or address.version != 4:
            raise ValueError('{0} must be an IPv4 address, got '
                             '{1!r}'.format(name, value))
        return address

    def default(role, base, offset):
        # netaddr raises IndexError past either end of the address space.
        try:
            return base + offset
        except IndexError:
            raise ValueError(
                '{0} {1} leaves no room for the default {2} address; use '
                'another prefix or give it explicitly'.format(
                    prefix_name, prefix, role)) from None

    target_given, monitor_given = addresses
    broadcast = network.broadcast
    if target_given:
        target = given(target_name, target_given)
    elif broadcast is None:
        raise ValueError(
            '{0} {1} has no broadcast address, and the target defaults to the '
            'address below it: give {2}, or a prefix of /29 or shorter (the '
            'default is 10.10.0.0/16)'.format(prefix_name, prefix, target_name))
    else:
        target = default('target', broadcast, -1)
    monitor = (given(monitor_name, monitor_given) if monitor_given
               else default('monitor', network.ip, 2))

    # Only a defaulted address: an explicit one outside the subnet is a
    # supported layout (`prefix_length.walk_exclusions()` steps over it).
    if not monitor_given and (monitor not in network or monitor == broadcast):
        raise ValueError(
            '{0} {1} puts the default monitor on {2}, {3}: write the prefix '
            'as its network address ({4}), or give {5}'.format(
                prefix_name, prefix, monitor,
                'the broadcast address' if monitor == broadcast
                else 'outside the subnet, where Docker cannot attach it',
                network.cidr, monitor_name))

    if target == monitor:
        if target_given or monitor_given:
            fix = 'give the {0} a different address'.format(
                'monitor' if monitor_given else 'target')
        elif network.ip != network.network:
            fix = 'write the prefix as its network address ({0})'.format(network.cidr)
        else:
            fix = 'use a larger subnet, such as a /29, or give {0}'.format(target_name)
        raise ValueError(
            '{0} {1} puts the target and the monitor on one address, {2}: '
            '{3}'.format(prefix_name, prefix, target, fix))


def run_peering_addresses(args):
    '''The target and monitor addresses a run configured explicitly.

    What `prefix_length.walk_exclusions()` keeps a shorter walk clear of
    beside the peering subnet. Read from the args, so `gen_conf()`, `config`,
    `bench()` and the batch check name the same addresses.
    '''
    return (getattr(args, 'target_local_address', None),
            getattr(args, 'monitor_local_address', None))


def recorded_prefix_length(args):
    '''The length a run's manifests record, or None where bgperf2 built none.

    A scenario file states its own prefixes and an MRT generator plays back
    the file's, so neither run had a synthetic length; recording the default
    would file an MRT run with the `/32` synthetic ones.
    '''
    if (getattr(args, 'file', None)
            or getattr(args, 'tester_type', None) in MRT_TESTER_TYPES):
        return None
    return getattr(args, 'prefix_length', None) or DEFAULT_PREFIX_LENGTH


def resolve_tester_attributes_args(args):
    '''`import_policy.resolve_tester_attributes()` over one run's arguments.

    Called after the prefix scope is resolved, so the fleet it checks is the
    per-peer count the generator will actually be given.
    '''
    return _resolve_tester_attributes(
        getattr(args, 'tester_attributes', False),
        getattr(args, 'tester_type', None),
        getattr(args, 'path_diversity', None),
        getattr(args, 'churn_prefixes', None),
        getattr(args, 'filter_test', None),
        getattr(args, 'policy_reload_blocks', None),
        getattr(args, 'neighbor_num', None),
        getattr(args, 'prefix_num', None),
        scenario_filter_flags(args))


# How each match type is spelled in a run's stem: `po1000asplast`. Fixed-width
# and free of the `-` the stem's other parts are joined with.
POLICY_STEM_MATCH = {'prefix': 'pfx', 'as-path': 'asp', 'community': 'com'}


def target_policy_matches(target):
    '''The match types a target's adapter renders, or None for no renderer.'''
    cls = TARGET_CLASSES.get(target)
    return getattr(cls, 'IMPORT_POLICY_MATCHES', None) if cls else None


def resolve_import_policy_args(args):
    '''`import_policy.resolve_import_policy()` over one run's arguments.

    Called where `resolve_tester_attributes_args()` is, after the scope, so the
    fleet it checks is the per-peer count the generator will be given. Sets
    `policy_rules`, `policy_match` and `policy_hit` to their resolved values,
    and turns `tester_attributes` on for a policy run.
    '''
    rules, match, hit = _resolve_import_policy(
        getattr(args, 'policy_rules', None),
        getattr(args, 'policy_match', None),
        getattr(args, 'policy_hit', None),
        getattr(args, 'target', None),
        target_policy_matches(getattr(args, 'target', None)),
        getattr(args, 'tester_type', None),
        getattr(args, 'path_diversity', None),
        getattr(args, 'churn_prefixes', None),
        getattr(args, 'filter_test', None),
        getattr(args, 'policy_reload_blocks', None),
        getattr(args, 'receivers', None),
        scenario_filter_flags(args),
        getattr(args, 'neighbor_num', None),
        getattr(args, 'prefix_num', None),
        getattr(args, 'target_config_file', None))
    args.policy_rules, args.policy_match, args.policy_hit = rules, match, hit
    if rules:
        args.tester_attributes = True


def refuse_import_policy_flags(args, reason):
    '''Exit naming every policy flag a run set where no policy can go.'''
    named = [flag for flag, field in (('--policy-rules', 'policy_rules'),
                                      ('--policy-match', 'policy_match'),
                                      ('--policy-hit', 'policy_hit'))
             if getattr(args, field, None) not in (None, DEFAULT_POLICY_RULES)]
    if named:
        sys.exit('{0}: {1}'.format(', '.join(named), reason))


def check_scenario_import_policy(scenario):
    '''Refuse a scenario file whose target carries a generated policy.

    Before the teardown. The policy's checkpoints and count guard are built
    from the command line in phase 1, so a file carrying one would run it
    against whatever check-points the file states.
    '''
    if IMPORT_POLICY_KEY in ((scenario or {}).get('target') or {}):
        raise ValueError(
            'the scenario target carries {0!r}, which only `bench` without -f '
            'may write: its checkpoints and count guard come from the '
            'command line'.format(IMPORT_POLICY_KEY))
    # Its companion on the neighbours too: left behind by an edited policy
    # scenario, it would hold `received` to a count the file does not offer.
    for tester in (scenario or {}).get('testers') or []:
        for name, neighbor in ((tester or {}).get('neighbors') or {}).items():
            if 'offered-check-point' in (neighbor or {}):
                raise ValueError(
                    "neighbour {0} carries 'offered-check-point', which only "
                    'an import policy run writes'.format(name))


def policy_row_values(args, size=None):
    '''The stats row's `policy rules`, `policy match`, `policy hit` and
    `policy bytes`. `size` is the target's `import_policy_size`; a policy run
    whose target recorded none (a remote target) leaves `policy bytes` blank
    rather than publishing a size nobody measured.'''
    rules = getattr(args, 'policy_rules', None) or DEFAULT_POLICY_RULES
    if not rules:
        return [DEFAULT_POLICY_RULES, '', '', '']
    return [rules, args.policy_match, args.policy_hit,
            size.bytes if size is not None else '']


def recorded_import_policy(args):
    '''The policy a run's manifests record: its arguments and expected count.

    `None` where the run had none, including `-f` and MRT playback, which
    refuse it. The expected count is the one the run was checked against.
    '''
    rules = getattr(args, 'policy_rules', None) or DEFAULT_POLICY_RULES
    if not rules or getattr(args, 'file', None):
        return None
    expected = policy_expected_counts(rules, args.neighbor_num,
                                      args.prefix_num)
    return {'rules': rules, 'match': args.policy_match,
            'hit': args.policy_hit, 'expected_accepted': expected.accepted,
            'expected_accepted_per_peer': expected.accepted_per_peer[0]}


# The scenario `filter` matrix: each nonzero count puts a policy on the target.
SCENARIO_FILTER_FLAGS = (('as_path_list_num', '-a/--as-path-list-num'),
                         ('prefix_list_num', '-e/--prefix-list-num'),
                         ('community_list_num', '-c/--community-list-num'),
                         ('ext_community_list_num',
                          '-x/--ext-community-list-num'))


def scenario_filter_flags(source):
    '''The scenario-filter flags a run (args) or batch target (dict) sets.'''
    if isinstance(source, dict):
        def read(field):
            return batch_target_field(source, field)
    else:
        def read(field):
            return getattr(source, field, 0)
    return tuple(flag for field, flag in SCENARIO_FILTER_FLAGS
                 if read(field))


def check_scenario_policy_blocks(scenario):
    '''Refuse `policy-blocks` a scenario file's generators cannot send as given.

    Before the teardown, unlike the generator's own check: a hand-edited
    count, a churn block beside them, or a generator other than BIRD (which
    would drop them without a word) is otherwise found only after the previous
    run's containers are gone.
    '''
    for tester in scenario.get('testers') or []:
        for neighbor in (tester.get('neighbors') or {}).values():
            blocks = neighbor.get('policy-blocks')
            if not blocks:
                continue
            name = neighbor.get('router-id', '?')
            if tester.get('type') != 'bird':
                raise ValueError(
                    'neighbour {0} carries policy-blocks but its {1!r} '
                    'generator cannot send them; only the BIRD generator '
                    'can'.format(name, tester.get('type')))
            try:
                check_policy_blocks(blocks, neighbor.get('paths') or [],
                                    neighbor.get('churn-prefixes'))
            except (ValueError, KeyError, TypeError) as e:
                raise ValueError('neighbour {0}: {1}'.format(name, e)) from e


def recorded_tester_attributes(args):
    '''Whether a run's generator carried per-block attributes, or None where
    bgperf2 built no table (`-f`, or an MRT generator playing back a file).'''
    if (getattr(args, 'file', None)
            or getattr(args, 'tester_type', None) in MRT_TESTER_TYPES):
        return None
    return bool(getattr(args, 'tester_attributes', False))


def gen_mako_macro(prefix_length=DEFAULT_PREFIX_LENGTH, exclude=()):
    # A prefix length other than the historical /32 draws its walk from
    # `prefix_length.walk()`, the same code the capacity check counted, so
    # what a run announces and what it was checked against cannot drift. The
    # /32 preamble below is returned unchanged, byte for byte: it is the walk
    # every published synthetic run used, and it is not the same walk -- it
    # starts at 100.0.0.0 and does not skip reserved space.
    if prefix_length != DEFAULT_PREFIX_LENGTH:
        return '''<%
    import prefix_length as _bgperf_prefix_length
    from itertools import islice

    it = _bgperf_prefix_length.walk({0}, {1!r})
    blocks = {{}}

    def gen_paths(num, block=None):
        if block is None:
            return list(islice(it, num))
        if block not in blocks:
            blocks[block] = list(islice(it, num))
        return blocks[block]
%>
'''.format(int(prefix_length), tuple(str(e) for e in exclude))
    # `block` is what makes several peers announce competing paths for the same
    # prefixes: called without one, every call takes the next `num` addresses
    # off the shared iterator and the peers are disjoint, which is what bgperf
    # has always generated. Called with one, the first peer of a group cuts the
    # block and the rest of the group is handed the same list, so a group's
    # prefixes are identical and different groups stay disjoint. The argument
    # is omitted entirely at the default diversity, so what an existing run
    # *renders* is byte-identical to what it has always rendered -- only this
    # preamble differs, and nothing reads it but Mako.
    return '''<%
    import netaddr
    from itertools import islice

    it = netaddr.iter_iprange('100.0.0.0','160.0.0.0')
    blocks = {}

    def gen_paths(num, block=None):
        if block is None:
            return list('{0}/32'.format(ip) for ip in islice(it, num))
        if block not in blocks:
            blocks[block] = list('{0}/32'.format(ip) for ip in islice(it, num))
        return blocks[block]
%>
'''

def rm_line():
    #print('\x1b[1A\x1b[2K\x1b[1D\x1b[1A')
    pass


def gc_thresh3():
    gc_thresh3 = '/proc/sys/net/ipv4/neigh/default/gc_thresh3'
    with open(gc_thresh3) as f:
        return int(f.read().strip())


def checkable_versions(cls, built):
    '''{sanitized_tag: version} for every built tag recipe_status() can
    safely be asked about, shared by doctor() and images() so the rule for
    which built versions get checked cannot read differently between them.

    built_versions() returns sanitized tag suffixes, which are not always
    invertible to the version resolve_ref()/render_dockerfile() need --
    sanitize_tag() is lossy ('stable/10.1' and a literal 'stable_10.1'
    sanitize to the same tag). A built tag recovered from cls.VERSIONS is the
    one case with a trustworthy, pre-sanitize string still on record; an
    `update --version <ref>` outside that list is built but left out here
    rather than rendered against a guessed ref and reported stale for a
    recipe that never changed. Two *distinct* VERSIONS entries that sanitize
    to the same tag are themselves ambiguous, so both are excluded too,
    rather than trusting whichever a dict comprehension kept last -- but an
    entry repeated verbatim is not ambiguous, just redundant, and must not be
    excluded on the strength of colliding with itself.
    '''
    # Deduplicated by version string first -- an accidental literal repeat in
    # VERSIONS is not an ambiguity, it is the same answer twice, and treating
    # it as one would silently drop that version from every drift check with
    # nothing said, the exact failure mode this whole feature exists to close.
    distinct_tags = {v: sanitize_tag(v) for v in cls.VERSIONS}
    tags = list(distinct_tags.values())
    ambiguous = {t for t in tags if tags.count(t) > 1}
    checkable = {t: v for v, t in distinct_tags.items()
                 if t not in ambiguous and t in built}
    # 'latest' always means the unversioned build here, even if some
    # VERSIONS entry's sanitized tag collides with it (sanitize_tag() falls
    # back to 'latest' for a string with no tag-safe characters left, e.g.
    # '---') -- that collision is real in Docker too, since it is the exact
    # same image_tag(), so there is no way to tell the two apart from `built`
    # alone. This unconditionally wins over whatever the comprehension above
    # produced for that key, which is also why excluding 'latest' up front
    # in `ambiguous` would change nothing observable.
    if 'latest' in built:
        checkable['latest'] = None
    return checkable


def doctor(args):
    ver = dckr.version()['Version']
    if ver.endswith('-ce'):
        curr_version = version.parse(ver.replace('-ce', ''))
    else:
        curr_version = version.parse(ver)
    min_version = version.parse('1.9.0')
    ok = curr_version >= min_version
    print('docker version ... {1} ({0})'.format(ver, 'ok' if ok else 'update to {} at least'.format(min_version)))

    # Fetched once and threaded through -- built_versions()/img_exists()/
    # recipe_status() each scan this same listing, and asking Docker for it
    # again per daemon per version would turn one health check into dozens of
    # API round trips.
    images_list = dckr.images()

    for name in PREPARE_IMAGES:
        cls = BUILDABLE_IMAGES[name]
        built = cls.built_versions(images_list)
        print('{0} image'.format(name), end=' ')
        if img_exists(cls.image_tag(), images_list):
            try:
                status, _ = cls.recipe_status(images=images_list)
            except Exception as e:
                # A broken render (a template placeholder BUILD_VARS no
                # longer sets, say) must cost this one line, not the rest of
                # the report -- doctor used to need only img_exists() here,
                # pure string work that could not raise. Never paired with
                # 'ok': a reader scanning for that word must not get a false
                # positive on a line reporting the check itself is broken.
                print('... recipe check failed: {0}'.format(e))
            else:
                if status == 'ok':
                    print('... ok')
                elif status == 'unknown':
                    # Never paired with 'ok' -- unknown is not a clean bill
                    # of health, and a reader (or a script) scanning for
                    # that word must not get a false positive here either.
                    print('... recipe unknown -- built before recipe tracking')
                else:
                    print('... recipe changed since built -- bgperf2 update {0}'.format(name))
        else:
            print('... not found. if you want to bench {0}, run `bgperf2 prepare -t {0}`'.format(name))

        # Which versions exist matters as much as whether the daemon does --
        # a batch naming a version that was never built cannot run at all.
        extra = [v for v in built if v != 'latest']
        if extra:
            print('    versions built: {0}'.format(', '.join(extra)))
            checkable = checkable_versions(cls, built)
            stale, unknown, errored = [], [], []
            for v in extra:
                if v not in checkable:
                    continue
                try:
                    status = cls.recipe_status(checkable[v], images=images_list)[0]
                except Exception as e:
                    # Surfaced rather than dropped -- silently skipping a
                    # version whose render is broken hides a real bug in the
                    # recipe machinery from the one command meant to catch
                    # drift, and looks identical to a version nobody built.
                    errored.append((v, e))
                    continue
                if status == 'stale':
                    stale.append(v)
                elif status == 'unknown':
                    # Must not read as ok -- the top-level daemon line above
                    # only speaks for the unversioned tag, so a specific old
                    # version can still be unverified under it.
                    unknown.append(v)
            if stale:
                # `update`, not `prepare -f`: prepare()'s `wanted` always
                # prepends the unversioned tag regardless of --versions, so
                # `-f` there would force-rebuild it too even though it was
                # never checked here, let alone flagged. `update` with
                # --versions touches exactly the tags named. The remedy also
                # needs the trustworthy version string (checkable[v]), not
                # the built tag itself -- resolve_ref() would otherwise be
                # handed a sanitized tag it does not recognise for any
                # version sanitize_tag() actually rewrites.
                print('    recipe changed since built: {0}   '
                      '(bgperf2 update {1} --versions {2})'.format(
                          ', '.join(stale), name,
                          ','.join(str(checkable[v]) for v in stale)))
            if unknown:
                print('    recipe unknown (built before recipe tracking): {0}'.format(
                    ', '.join(unknown)))
            if errored:
                print('    recipe check failed: {0}'.format(
                    ', '.join('{0} ({1})'.format(v, e) for v, e in errored)))
        missing = [v for v in cls.VERSIONS if sanitize_tag(v) not in built]
        if missing:
            print('    not built: {0}   (bgperf2 prepare -t {1})'.format(', '.join(missing), name))

    for name in ['flock', 'srlinux', 'junos', 'eos']:
        cls = TARGET_CLASSES[name]
        tags = cls.built_versions(images_list)
        print('{0} image ... {1}'.format(
            name, '{0} ({1})'.format(cls.IMAGE_REPO, ', '.join(tags)) if tags else 'not found'))

    print('/proc/sys/net/ipv4/neigh/default/gc_thresh3 ... {0}'.format(gc_thresh3()))


VERIFY_CONTAINER_PREFIX = 'bgperf_verify_'

# Signature of a gcov-instrumented binary, as an ERE for grep -E inside the
# image (no image is required to ship nm or strings). '.gcda' only counts where
# a non-letter follows it: a bare '\.gcda' also matches Go's runtime.gcdata and
# reported every gobgp image as instrumented.
GCOV_PATTERN = r'__gcov|\.gcda([^a-zA-Z]|$)'


def looks_like_sha(ref):
    '''A git object name, as opposed to a release number or a branch.'''
    return bool(re.fullmatch(r'[0-9a-f]{6,40}', ref))


def expect_version_in_banner(cls, version):
    '''Should the daemon's banner be expected to carry this version label?

    Only for a release the daemon names. resolve_ref() passes anything it does
    not recognize through as a raw ref, so `update gobgp --version master` is
    supported and produces bgperf/gobgp:master -- whose banner says '3.38.0' and
    never the word 'master'. Demanding a match there fails a perfectly good
    image, so a branch or a bare sha is not checked at all.
    '''
    version = str(version)
    return bool(re.fullmatch(r'\d+(\.\d+)+', version)) or version in cls.VERSIONS


def version_matches(reported, version, ref):
    '''Does `reported` look like it came from the build `version` names?

    The version is matched on a numeric boundary, not as a bare substring: a
    plain `in` makes '3.1' match 'BIRD version 3.13', so an image tagged 3.1 but
    built from v3.13 would verify clean -- the same 10.1-vs-10.10 confusion
    BatchLoader exists to prevent, in the one check meant to catch a wrong ref.
    A following '.' is still fine, because FRR 10.7 legitimately reports 10.7.0.

    The resolved ref is tried too, since a daemon's banner is not obliged to
    carry the label bgperf files it under: rustybgp 2026-02 reports
    'rustybgpd v0.2.0-0cc685c882', naming the commit rather than the label. A
    sha is matched as a prefix -- the daemon prints a longer abbreviation than
    the one written in VERSION_REFS.
    '''
    def anchored(needle):
        return re.search(r'(?<![\d.])' + re.escape(needle) + r'(?!\d)', reported)

    if anchored(version):
        return True
    for cand in (ref, ref.rsplit('/', 1)[-1], ref.lstrip('v')):
        if not cand:
            continue
        if looks_like_sha(cand):
            if cand in reported:
                return True
        elif anchored(cand):
            return True
    return False


def probe_image(cls, tag):
    '''Start a throwaway container from `tag` and ask the daemon about itself.

    Returns a list of (ok, label, detail). The container runs `sleep` rather
    than the image's own command: nothing here needs the daemon running, and
    starting it would need a config and, for some images, privileges.
    '''
    results = []
    name = VERIFY_CONTAINER_PREFIX + sanitize_tag(tag).replace('/', '_')
    if ctn_exists(name):
        dckr.remove_container(name, force=True)
    # entrypoint=[] clears the image's own: `command` is *appended* to an
    # ENTRYPOINT, not run instead of it, and exabgp and bgpdump2 both set
    # ENTRYPOINT ["/bin/bash"] -- so the container would run `bash sleep 600`,
    # fail to open a script called 'sleep', and exit while dckr.start() still
    # reported success. Every later exec would then fail with "not running" and
    # a healthy image would read as unprobeable.
    dckr.create_container(image=tag, command=['sleep', '600'], entrypoint=[],
                          detach=True, stdin_open=True, name=name)
    try:
        dckr.start(container=name)

        # The probe deliberately goes through the class bench instantiates, not
        # the daemon base class: rustybgp's version parser was only wrong via
        # RustyBGPTarget's MRO, and was correct when the base was asked directly.
        probe = cls.__new__(cls)
        probe.name = name

        if cls.VERSION_NEEDS_DAEMON:
            results.append((None, 'version', 'needs a running daemon; not probed'))
        else:
            try:
                cls.get_version_cmd(probe)
                implemented = True
            except NotImplementedError:
                implemented = False
            if not implemented:
                # A declared gap, not a broken image: some testers never grew a
                # version command. Worth showing -- provenance records UNKNOWN
                # for them -- but failing on it would make `verify` always red
                # and so worth nothing.
                results.append((None, 'version',
                                'no version command implemented; provenance records UNKNOWN'))
            else:
                reported = probe.version_string()
                ok = not reported.startswith(VERSION_UNKNOWN)
                results.append((ok, 'version', reported))

        if cls.DAEMON_BINARY:
            results.extend(check_binary(name, cls.DAEMON_BINARY))
    finally:
        dckr.remove_container(name, force=True)
    return results


def check_binary(container, path):
    '''Build-hygiene checks on the daemon binary itself.

    gcov instrumentation is the one that has actually bitten: every frr_c image
    carried it for years, so FRR was timed as an instrumented binary against
    everyone else's optimized one -- 103% CPU against 45% on identical source.
    It is invisible at runtime apart from 'profiling: ... .gcda' lines in the
    log, which read as noise.

    Detected by grep on the binary so no image needs nm or strings. The pattern
    matches the gcov runtime symbol prefix, plus '.gcda' only where a non-letter
    follows: a bare '\\.gcda' also matches Go's runtime.gcdata and reported
    every gobgp image as instrumented. Both halves were checked against a
    purpose-built pair -- gcc -fprofile-arcs -ftest-coverage scores 2, the same
    source without it scores 0 -- because a detector that never fires is worse
    than none.
    '''
    # `|| true` because grep exits 1 when the count is zero, which an earlier
    # `test -f X && grep ... || echo MISSING` turned into a bogus MISSING for
    # every clean binary.
    script = ('if [ -f {path} ]; then grep -acE \'{pat}\' {path} || true; '
              'else echo MISSING; fi').format(path=path, pat=GCOV_PATTERN)
    i = dckr.exec_create(container=container, cmd=['sh', '-c', script], stderr=True)
    out = dckr.exec_start(i['Id'], stream=False, detach=False).decode('utf-8').strip()
    if out == 'MISSING':
        return [(False, 'binary', '{0} not found in the image'.format(path))]
    try:
        hits = int(out.split()[-1])
    except (ValueError, IndexError):
        return [(None, 'binary', 'could not be checked: {0!r}'.format(out))]
    if hits:
        return [(False, 'instrumentation',
                 'gcov-instrumented ({0} matches in {1}); rebuild it, '
                 'benchmarks are not comparable'.format(hits, path))]
    return [(True, 'instrumentation', 'clean')]


def verify(args):
    '''Check that every built image reports its own version correctly.

    The test suite deliberately cannot touch Docker, so nothing else covers the
    seam where a parser meets a real container -- and that is where the bugs
    have been: rustybgp read its version with GoBGP's parser and recorded
    UNKNOWN on every run, openbgpd looked for bgpctl under a path that does not
    exist in the image. Both pass every unit test. A full bench catches them,
    but nobody runs one per change; this takes a second per image.
    '''
    names = args.target or sorted(BUILDABLE_IMAGES)
    versions = parse_versions(getattr(args, 'versions', None))
    if versions and len(names) != 1:
        sys.exit('--versions needs exactly one -t/--target: version names mean different '
                 'things to different daemons')

    # Fetched once and threaded through -- see checkable_versions()'s
    # comment in doctor()/images() for why one listing beats one per tag.
    images_list = dckr.images()

    failed = []
    checked = 0
    for name in names:
        buildable = BUILDABLE_IMAGES[name]
        # Probe through every class that really runs this image -- the target
        # and the tester have different MROs, and it was an MRO that broke
        # rustybgp. De-duplicated so a daemon that is only ever one role is
        # still probed once, via the base class.
        roles = []
        for label, table in (('target', TARGET_CLASSES), ('tester', TESTER_CLASSES),
                             ('monitor', MONITOR_CLASSES)):
            cls = table.get(name)
            if cls is not None and cls not in [c for _, c in roles]:
                roles.append((label, cls))
        if not roles:
            roles = [('image', buildable)]

        built = buildable.built_versions(images_list)
        wanted = versions or [None if v == 'latest' else v for v in built]
        if not wanted:
            print('{0} ... nothing built'.format(name))
            continue

        print(name)
        for v in wanted:
            shown = v or 'latest'
            try:
                tag = buildable.image_tag(v)
            except VersionNotSupported:
                # Only reachable for an explicitly named version, so it is a
                # bad request rather than something to pass over quietly.
                msg = '{0} has no selectable versions'.format(name)
                print('  {0:<12} {1:<28} FAIL  {2}'.format(shown, '-', msg))
                failed.append(('{0}:{1}'.format(name, shown), msg))
                continue
            if not img_exists(tag, images_list):
                # Never built is only an error when this version was asked for
                # by name: reporting success for a version nothing checked is
                # the one result a caller must not be able to trust.
                if versions:
                    print('  {0:<12} {1:<28} FAIL  not built'.format(shown, tag))
                    failed.append((tag, 'not built'))
                else:
                    print('  {0:<12} {1:<28} not built'.format(shown, tag))
                continue
            checked += 1
            for role, cls in roles:
                try:
                    results = probe_image(cls, tag)
                except Exception as e:
                    print('  {0:<12} {1:<28} FAIL  could not probe as {2}: {3}'.format(
                        shown, tag, role, e))
                    failed.append((tag, 'as {0}: {1}'.format(role, e)))
                    continue

                for ok, label, detail in results:
                    mark = 'ok  ' if ok else ('--  ' if ok is None else 'FAIL')
                    print('  {0:<12} {1:<28} {2}  {3} {4}: {5}'.format(
                        shown, tag, mark, role, label, detail))
                    if ok is False:
                        failed.append((tag, '{0} {1}: {2}'.format(role, label, detail)))

                # A tag that names a release should report that release. This
                # catches an image built from the wrong ref, or a repackaged one
                # whose upstream tag moved underneath it.
                reported = next((d for ok, l, d in results if l == 'version' and ok), None)
                if (v and reported and expect_version_in_banner(buildable, v)
                        and not version_matches(reported, str(v), buildable.resolve_ref(v))):
                    msg = 'tagged {0} but reports {1!r}'.format(v, reported)
                    print('  {0:<12} {1:<28} FAIL  {2} version: {3}'.format(shown, tag, role, msg))
                    failed.append((tag, msg))

    print()
    if failed:
        print('{0} problem(s) across {1} image(s):'.format(len(failed), checked))
        for tag, msg in failed:
            print('  {0:<28} {1}'.format(tag, msg))
        sys.exit(1)
    if not checked:
        # "all ok" over nothing checked is worse than saying so.
        sys.exit('nothing was checked -- no matching images are built')
    print('{0} image(s) checked, all ok'.format(checked))


def images_ref(cls, version):
    '''The ref `images` shows for one version, never an exception.

    `images` lists every tag built locally, including ones no `prepare` or
    `update` made -- a hand-tagged `bgperf/rustbgpd:0.81.0-admission-02-original`.
    The strict adapters (rustbgpd, Holo, Bio-Routing, Maghemite) refuse such a
    version in resolve_ref(), which is right for a build and wrong for a
    listing: one refusal used to end the whole listing with a traceback,
    hiding every daemon after it. The refusal is shown in the ref column.
    '''
    try:
        return cls.resolve_ref(version)
    except ValueError as e:
        return '(no ref: {0})'.format(e)


def images(args):
    '''Show what can be benched right now, and what each version resolves to.

    'which versions do I have built' is the question you ask before writing a
    batch config, and `docker images` cannot answer the second half of it --
    that bgperf/frr_c:10.1 came from stable/10.1.
    '''
    images_list = dckr.images()
    for name in sorted(BUILDABLE_IMAGES):
        cls = BUILDABLE_IMAGES[name]
        built = cls.built_versions(images_list)
        print('{0} ({1})'.format(name, cls.IMAGE_REPO))
        known = list(dict.fromkeys(['latest'] + list(cls.VERSIONS) + built))
        checkable = checkable_versions(cls, built)
        for v in known:
            version = None if v == 'latest' else v
            try:
                tag = cls.image_tag(version)
            except VersionNotSupported:
                continue
            # built_versions() returns sanitized tags, so a version containing a
            # character sanitize_tag() rewrites ('stable/8' -> 'stable_8') would
            # otherwise always read as not built. doctor already compares this way.
            tag_key = sanitize_tag(v)
            is_built = tag_key in built
            note = ''
            # checkable's value, not the loop's own `version` -- a v that
            # reached `known` only via built_versions() can still sanitize to
            # the same tag as a genuine cls.VERSIONS entry (sanitize_tag() is
            # lossy) without being that entry's own string, and rendering
            # against v itself would then compare the wrong recipe.
            trusted_version = checkable.get(tag_key)
            # checkable only ever keys a tag already confirmed present in
            # built, so this already implies is_built.
            if tag_key in checkable:
                try:
                    status, _ = cls.recipe_status(trusted_version, images=images_list)
                    if status != 'ok':
                        note = '  (recipe {0})'.format(status)
                except Exception as e:
                    note = '  (recipe check failed: {0})'.format(e)
            print('  {0:<12} {1:<28} {2:<18} {3}{4}'.format(
                v, tag, images_ref(cls, version),
                'built' if is_built else 'not built', note))
        print()

    print('downloaded out of band (tag them yourself):')
    for name in ['srlinux', 'junos', 'eos']:
        cls = TARGET_CLASSES[name]
        tags = cls.built_versions(images_list)
        print('  {0:<10} {1:<28} {2}'.format(
            name, cls.IMAGE_REPO, ', '.join(tags) if tags else 'nothing tagged'))


def dockerfile(args):
    '''Print the recipe a version would build, without building it.'''
    cls = BUILDABLE_IMAGES[args.image]
    print(cls.render_dockerfile(args.version))


def parse_versions(value):
    '''Split a --versions list. Accepts commas and/or whitespace.'''
    if not value:
        return []
    return [v for v in re.split(r'[,\s]+', value.strip()) if v]


def prepare(args):
    '''Build daemon images.

    Bare `prepare` builds one image per daemon, tracking its default branch.
    Version images are opt-in behind -t, because a daemon's whole version list
    is hours of compiling -- `doctor` names what is missing and how to get it.
    '''
    names = args.target or PREPARE_IMAGES
    versions = parse_versions(getattr(args, 'versions', None))
    # One explicit list cannot span daemons -- `-t bird -t frr_c --versions 10.4`
    # would build bgperf/bird:10.4 from the nonexistent ref v10.4.
    if versions and len(names) != 1:
        sys.exit('--versions needs exactly one -t/--target: version names mean different '
                 'things to different daemons')

    for name in names:
        if name not in BUILDABLE_IMAGES:
            sys.exit('{0} is not built by bgperf2; known images: {1}'.format(
                name, ', '.join(sorted(BUILDABLE_IMAGES))))

    # Fetched once and threaded through -- see checkable_versions()'s
    # comment in doctor()/images() for why one listing beats one per tag.
    images_list = dckr.images()

    plan = []
    stale_skipped = []
    check_failed = []
    for name in names:
        cls = BUILDABLE_IMAGES[name]
        # The unversioned image tracks the daemon's default branch; the version
        # tags sit beside it so a batch can compare releases.
        wanted = [None] + list(versions or (cls.VERSIONS if args.target else ()))
        for v in wanted:
            tag = cls.image_tag(v)
            # A PULL_BASE daemon's unversioned tag is repackaged straight from a
            # moving upstream tag, so "already built" says nothing about whether
            # it is current -- skipping it is what let bgperf/openbgp:latest sit
            # at 8.8 for months after 9.2 shipped. Rebuild it every time and let
            # the layer cache make that cheap when upstream has not moved.
            existed = img_exists(tag, images_list)
            if args.force or not existed or cls.pulls_base(tag):
                plan.append((cls, v, tag, existed))
            else:
                # `prepare` is the command an operator actually runs day to
                # day -- `doctor`/`images` are a separate step easy to
                # forget, and a tag skipped here is exactly the "prepare
                # skips an existing tag" trap CLAUDE.md records three times
                # over. `v` is always trustworthy here (None, an explicit
                # --versions entry, or a raw cls.VERSIONS member), never a
                # sanitized built tag, so this needs none of
                # checkable_versions()'s guessing-back.
                try:
                    if cls.recipe_status(v, images=images_list)[0] == 'stale':
                        stale_skipped.append((name, v, tag))
                except Exception as e:
                    # Surfaced, not dropped -- doctor()/images() print
                    # 'recipe check failed' for the identical failure, and
                    # this is the command that actually runs unattended.
                    check_failed.append((tag, e))

    for name, v, tag in stale_skipped:
        # `update`, not `prepare -f` on this same invocation: `wanted`
        # always prepends the unversioned tag regardless of --versions, so
        # `-f` here would force-rebuild it too even when only one specific
        # version was ever flagged stale. `update <name> --versions <v>`
        # rebuilds exactly the one tag named.
        remedy = 'bgperf2 update {0}'.format(name) + (' --versions {0}'.format(v) if v else '')
        print('recipe changed since built, not rebuilt: {0}   ({1})'.format(tag, remedy))
    if check_failed:
        print('recipe check failed: {0}'.format(
            ', '.join('{0} ({1})'.format(tag, e) for tag, e in check_failed)))

    if not plan:
        if not (stale_skipped or check_failed):
            # Said only when there is nothing more specific to say -- a
            # generic "-f" hint right after a precise `update` remedy above
            # would read as reassurance undercutting the warning, and "-f"
            # on this same invocation rebuilds more than the flagged tag
            # anyway (wanted always prepends the unversioned tag).
            print('everything requested is already built (use -f to rebuild)')
        return

    print('building {0} image(s):'.format(len(plan)))
    for cls, v, tag, existed in plan:
        print('  {0:<28} from {1}{2}'.format(
            tag, cls.resolve_ref(v), ' (refresh)' if existed and not args.force else ''))
    print()

    # A plan can be eight daemons and several hours. bird/gobgp/rustybgp all
    # track moving default branches, so one transient upstream breakage used to
    # be enough to lose every image after it -- keep going and report at the
    # end, but still exit non-zero so the failure cannot pass for success.
    failures = []
    for cls, v, tag, existed in plan:
        try:
            # pulls_base() implies force: build_dockerfile() skips an existing
            # tag otherwise, so the image would be planned and then not built,
            # and the re-pull it was planned for would never happen.
            cls.build_version(v, force=args.force or cls.pulls_base(tag),
                              nocache=args.no_cache)
        except ImageBuildFailed as e:
            # Refreshing an image we already have is best effort. Only a
            # PULL_BASE tag gets here unforced, and the whole point of that
            # rebuild is to reach the registry -- so being offline or rate
            # limited must not turn a working setup into a failed prepare and
            # a non-zero exit. Keep the image that is already on disk and say
            # so; the run stays reproducible either way, because the version
            # actually used is read from the container and recorded.
            if existed and not args.force:
                print('WARNING: could not refresh {0}, keeping the image already '
                      'on disk: {1}'.format(tag, e.message))
                continue
            print('FAILED: {0}'.format(e))
            failures.append((tag, e))

    if failures:
        print()
        print('{0} of {1} image(s) failed to build:'.format(len(failures), len(plan)))
        for tag, e in failures:
            print('  {0:<28} {1}'.format(tag, e.message))
        sys.exit(1)

    #don't do anything for srlinux, junos, eos because it's just a download out of band


def update(args):
    names = sorted(BUILDABLE_IMAGES) if args.image == 'all' else [args.image]

    # --versions used to shadow --version silently, so `--version 10.7
    # --versions 8.5,9.1` built 8.5 and 9.1 and never mentioned dropping 10.7.
    if args.version and args.versions:
        sys.exit('--version and --versions are redundant: pass one or the other')

    versions = parse_versions(args.versions) or [args.version]

    # A version string means something different to each project, so one list
    # cannot span them: `update all --version 10.7` would try v10.7 on bird and
    # gobgp and abort on flock partway through, after wasting real builds.
    if any(versions) and args.image == 'all':
        sys.exit('--version/--versions needs a single image, not `all`: version names mean '
                 'different things to different daemons')

    # --checkout only applies to the unversioned build; silently dropping it
    # would ship a mislabeled image (tagged 10.7, built from some other ref).
    if any(versions) and args.checkout:
        sys.exit('--checkout and --version are mutually exclusive: a version already selects '
                 'its ref (use --checkout alone to build a raw ref into the default tag)')

    for name in names:
        cls = BUILDABLE_IMAGES[name]
        for v in versions:
            if v:
                cls.build_version(v, force=True, nocache=args.no_cache)
            else:
                # No version: rebuild the default tag, honouring an explicit
                # --checkout for a ref that has no version name (a sha, say).
                cls.build_image(force=True, tag=cls.image_tag(),
                                checkout=args.checkout or cls.DEFAULT_REF,
                                nocache=args.no_cache)

# Containers of roles bgperf2 no longer runs. A host whose last run used one
# can still have it holding that role's address on the bench bridge, and the
# next run would fail to attach there with nothing in the teardown saying why.
# GoBGP stopped being a target and an MRT generator on 2026-09-29.
RETIRED_TARGET_CONTAINERS = ('bgperf_gobgp_target',)
RETIRED_TESTER_PREFIXES = ('bgperf_gobgp_mrttester_',)


def remove_target_containers():
    # Derived from TARGET_CLASSES so registering a target in one place is
    # enough. A target missing from this list leaves its container behind and
    # the next bench fails on the duplicate name -- FRRoutingTarget is included
    # explicitly because frr_c inherits its container name from it.
    names = {c.CONTAINER_NAME
             for c in set(TARGET_CLASSES.values()) | {FRRoutingTarget}}
    for name in sorted(names | set(RETIRED_TARGET_CONTAINERS)):
        if ctn_exists(name):
            print('removing target container', name)
            dckr.remove_container(name, force=True)

def remove_old_containers():
    if ctn_exists(Monitor.CONTAINER_NAME):
        print('removing monitor container', Monitor.CONTAINER_NAME)
        dckr.remove_container(Monitor.CONTAINER_NAME, force=True)

    for i, ctn_name in enumerate (get_ctn_names()):
        # Receivers are named like the testers and have to be removed like
        # them: batch() runs cell after cell in one process, so a receiver left
        # behind fails the next cell on a duplicate container name -- and a run
        # with fewer receivers than the last would otherwise inherit the
        # difference as sessions nobody configured.
        if ctn_name.startswith(Receiver.CONTAINER_NAME_PREFIX) or \
            ctn_name.startswith(ExaBGPTester.CONTAINER_NAME_PREFIX) or \
            ctn_name.startswith(ExaBGPMrtTester.CONTAINER_NAME_PREFIX) or \
            ctn_name.startswith(Bgpdump2Tester.CONTAINER_NAME_PREFIX) or \
            ctn_name.startswith(BIRDTester.CONTAINER_NAME_PREFIX) or \
            ctn_name.startswith(RETIRED_TESTER_PREFIXES):
            role = ('receiver'
                    if ctn_name.startswith(Receiver.CONTAINER_NAME_PREFIX)
                    else 'tester')
            print(f"removing {role} container {i} {ctn_name}")
            if i > 0:
                rm_line()
            dckr.remove_container(ctn_name, force=True)


MPSTAT_IDLE = re.compile(r'.*all\s+.*\d+\s+(\d+\.\d+)')


def mpstat_idle(text):
    '''The %idle of the `all` row of `mpstat 1 1`, or None if it is not there.'''
    lines = text.split('\n')
    found = MPSTAT_IDLE.match(lines[3]) if len(lines) > 3 else None
    return float(found.group(1)) if found else None


# Bumped by each controller_idle_percent(); an older sampler sees it and ends.
_idle_sampler_generation = [0]


def controller_idle_percent(queue):
    '''collect stats on the whole machine that is running the tests

    mpstat formats numbers in the caller's locale, so it runs under
    `LC_ALL=C`: in a comma-decimal locale the row read `3,70 ... 93,10`, the
    match failed and the thread died on its first sample. `min_idle` then
    stayed at its starting 100, which by design reads as "no finding" (see
    `host_evidence()`), so a saturated controller went unreported. An
    unreadable sample, or an mpstat that fails or is missing, is skipped and
    the loop goes on; the first skip of each run of skips is said. If no
    sample is ever readable (sysstat missing, an unknown layout), `min_idle`
    still stays at 100 and so still reads as no finding: the warning is the
    only trace (docs/plans/static-checks.md, S6 outcome).

    Starting a sampler retires any earlier one. `controller_stop` is cleared
    at the next run's start, and a thread that was inside mpstat's second
    when it was set and cleared would never see it. Before S6 a missing
    mpstat ended the thread at once; now it loops, so that race matters.
    Returns the thread.
    '''
    env = dict(os.environ, LC_ALL='C')
    _idle_sampler_generation[0] += 1
    mine = _idle_sampler_generation[0]

    def stats():
        warned = False

        while True:
            if controller_stop.is_set() or _idle_sampler_generation[0] != mine:
                return
            try:
                text = check_output(['mpstat', '1', '1'], env=env).decode(
                    'utf-8', errors='replace')
            except (subprocess.CalledProcessError, OSError) as e:
                # Missing, killed or failing: skipped like an unreadable
                # sample, with a pause so a missing binary does not spin.
                problem, idle = 'mpstat failed: {0!r}'.format(e), None
            else:
                problem = 'unreadable mpstat output: {0!r}'.format(text[:200])
                idle = mpstat_idle(text)
            if idle is None:
                if not warned:
                    print('controller idle: sample skipped, ' + problem)
                    warned = True
                # Pause on any skip: an mpstat that returns at once would
                # otherwise spin this thread on the controller it measures.
                controller_stop.wait(1)
                continue
            # A later failure after a good sample is said again.
            warned = False
            # A new dict per sample: the consumer may hold an earlier one.
            queue.put({'who': 'controller', 'idle': idle,
                       'time': datetime.datetime.now()})
            # dont' sleep because mpstat is already taking 1 second to run

    t = Thread(target=stats)
    t.daemon = True
    t.start()
    return t

PREFLIGHT_SAMPLE_SECONDS = 0.5


def warn_if_machine_is_busy():
    '''Say up front if something else is already using the machine.

    A run that starts on a busy box produces a plausible-looking row that
    cannot be compared with the others, and the only trace is a slightly low
    min_idle. Better to say so before spending the minutes.

    Two samples half a second apart, because CPU has to be measured as a delta
    -- see contention.py on why a lifetime average cannot answer this.
    '''
    try:
        first = sample_processes()
        # Time the real window, not the nominal sleep: walking /proc on a box
        # with thousands of processes -- exactly the busy machine this is
        # looking for -- adds enough to overstate the percentage and print a
        # spurious warning.
        started = time.time()
        time.sleep(PREFLIGHT_SAMPLE_SECONDS)
        second = sample_processes()
        complaint = describe_contention(first, second, time.time() - started,
                                        own_pids=own_process_tree(second))
    except Exception:
        return
    if complaint:
        print('WARNING: this machine is busy -- ' + complaint)
        print('         timings will not be comparable with runs made on an idle machine')


def warn_if_log_dir_is_in_ram(config_dir):
    '''Warn when the bench directory is tmpfs, because the logs go into RAM.'''
    try:
        with open('/proc/mounts') as f:
            mounts = f.read()
    except OSError:
        return
    # realpath, not abspath: /var/tmp is a symlink to /tmp on some images,
    # which is precisely the case this check is kept for, and abspath
    # normalizes without following symlinks -- so the path handed to
    # is_memory_backed() would match no tmpfs mount line and the warning would
    # be silently suppressed on exactly the host that needs it.
    if not is_memory_backed(os.path.realpath(config_dir), mounts):
        return
    print('WARNING: {0} is on a memory-backed filesystem, so tester and target '
          'logs consume RAM.'.format(config_dir))
    print('         A 50-peer 100k-prefix BIRD run writes several GB there, which '
          'lowers the recorded')
    print('         min free mem without the daemon using it. Pass -d/--dir with a '
          'disk-backed path.')


# Enough room for the largest log volume this project has measured: a 50-peer
# 100k-prefix BIRD run writes about 5GB of tester logs even after the log-class
# fix, and an FRR full-table MRT run puts bgpd.log past 1GB on its own. The
# floor is not an estimate of a particular run -- the two ends of that range
# differ by 30x and the estimate would have to know what each generator logs --
# it is the point below which a routine large cell can fill the filesystem.
#
# Which matters more than a failed run: /var/tmp is on the root filesystem on
# most hosts, so filling it takes Docker, journald and the rest of the machine
# with it, hours into a batch, and the artifacts of the cells that already
# finished are what gets lost.
LOG_SPACE_FLOOR_GB = 10


def warn_if_log_dir_is_short_on_space(config_dir):
    """Warn when the bench directory's filesystem has little room left."""
    free = free_space_bytes(config_dir)
    if free is None:
        return
    free_gb = free / float(1 << 30)
    if free_gb >= LOG_SPACE_FLOOR_GB:
        return
    print('WARNING: {0} has {1:.1f}GB free, under the {2}GB a large run can '
          'write.'.format(config_dir, free_gb, LOG_SPACE_FLOOR_GB))
    print('         Tester and target logs are bind-mounted there: a 50-peer '
          '100k-prefix BIRD run')
    print('         writes ~5GB, and a full-table MRT run puts bgpd.log past '
          '1GB. Pass -d/--dir with')
    print('         a path on a larger filesystem, or free space before '
          'starting.')


def mrt_skip_peers(args):
    '''MRT peer-table indexes injectors must not use, from bench or batch.

    Bench passes a comma string; a batch target may write a YAML list or a
    single integer. Anything else refuses rather than being read as nothing.
    '''
    value = getattr(args, 'mrt_skip_peers', None)
    if value is None or value == '':
        return set()
    items = value if isinstance(value, list) else str(value).split(',')
    try:
        peers = {int(str(i).strip()) for i in items}
    except ValueError:
        raise ValueError('mrt_skip_peers must be MRT peer indexes, got {0!r}'.format(value))
    if any(p < 0 for p in peers):
        raise ValueError('mrt_skip_peers must be non-negative, got {0!r}'.format(value))
    return peers


def warn_if_trace_io_reaches_no_generator(args, conf):
    '''Say when --tester-trace-io was asked for and nothing acts on it.

    Only bgpdump2 reads `trace-io`, so the flag is a no-op for a BIRD or ExaBGP
    generator, for the other MRT injectors, and for a `-f` scenario, which
    bypasses gen_conf() entirely. In every one of those the run finishes with
    `backpressure: available: false` and the same "no blocked-write counter"
    reason a genuinely mute generator gives -- so an operator who asked for the
    evidence and did not get it cannot tell which of the two happened.
    '''
    if not getattr(args, 'tester_trace_io', False):
        return
    if any(t and t.get('trace-io') and t.get('mrt_injector') == 'bgpdump2'
           for t in conf.get('testers') or []):
        return
    print('WARNING: --tester-trace-io does nothing for this run. Only bgpdump2 '
          'reports blocked')
    print('         writes, so backpressure will be recorded as unavailable, '
          'the same as for a')
    print('         generator that has no counter at all.')


def controller_foreign_cpu(queue, interval=5):
    '''Track CPU used by anything that is not part of the benchmark.

    min_idle already records that the machine was busy, but not who made it
    busy -- and bgperf's own load moves that number too, so it cannot separate
    "the daemon worked hard" from "something else was running".

    CPU is a delta across `interval`, so the first sample arrives one interval
    in. The tests pass a short one to stay fast.
    '''
    def stats():
        output = {'who': 'controller'}
        previous = sample_processes()
        previous_at = time.time()
        while True:
            # wait() rather than sleep() so the thread stops the moment the run
            # ends instead of lingering for the rest of its poll interval
            if controller_stop.wait(interval):
                return
            try:
                current = sample_processes()
            except Exception:
                # never let a sampling hiccup take down a running benchmark
                continue
            now = time.time()
            # The names come from the same pass as the total, so whatever is
            # published beside the number is what produced it. Recording only
            # the number is what left four MRT calibration runs on this host
            # with their verdict withheld by 1.1 cores of foreign CPU and
            # nothing saying whose -- the process was gone by the time anyone
            # looked, and the sample that saw it was the only place the answer
            # ever existed.
            output['foreign_cpu'], output['foreign_cpu_processes'] = (
                foreign_cpu_report(previous, current, now - previous_at,
                                   own_pids=own_process_tree(current)))
            output['time'] = datetime.datetime.now()
            queue.put(dict(output))
            previous, previous_at = current, now

    t = Thread(target=stats)
    t.daemon = True
    t.start()


def role_cpu_members(target, monitor, testers, receivers, repeat=False):
    """Each role's containers with their cgroup, and the roles that have none.

    Resolved once, before the bench clock starts: a `docker inspect` per
    container is tens of milliseconds, and fifty of them inside the clock
    would be the controller's cost published as the run's. A container whose
    cgroup cannot be found is left out of its role and the role is unmeasured
    by name, never summed without it.
    """
    roles = {'target': [target] if target is not None else [],
             'monitor': [monitor],
             'testers': list(testers),
             'receivers': list(receivers)}
    members, unmeasured = {}, {}
    if target is None:
        unmeasured['target'] = 'the target is remote; it has no container here'
    if repeat and not testers:
        # --repeat reuses the generators the previous run started, and this
        # run holds no handle on them. Named, so an empty role is not read as
        # generators that did no work.
        unmeasured['testers'] = ('-r/--repeat reuses the previous run\'s '
                                 'generator containers, which this run did not '
                                 'start')
    for role, containers in roles.items():
        resolved, failures = [], []
        for c in containers:
            try:
                pid = dckr.inspect_container(c.ctn_id)['State']['Pid']
                cgroup_dir = cgroup_dir_for_pid(pid)
            except Exception as exc:
                failures.append('{0}: {1}'.format(c.name, exc))
                continue
            resolved.append({'name': c.name, 'cgroup_dir': cgroup_dir,
                             'cpuset_requested': getattr(c, 'cpuset', None),
                             'cpuset_effective': read_effective_cpuset(cgroup_dir)})
        if failures:
            unmeasured[role] = 'no cgroup for ' + '; '.join(failures)
        elif resolved:
            members[role] = resolved
    return members, unmeasured


def controller_role_cpu(recorder, stop, interval=ROLE_CPU_INTERVAL_S,
                        reader=None):
    """Poll every role's cgroup into `recorder` until `stop` is set.

    Not through the run's queue, for the reason the receiver poll is not
    (docs/invariants/export-timing.md): `bench()`'s loop stops reading it at
    convergence and the post-convergence workloads skip anything that is not a
    monitor sample, so a CPU series fed through it would end where churn and
    the reload begin -- the stretch a per-role reading is most wanted for.
    This thread is the recorder's only writer and `finish_bench()` reads it
    after the join.

    Stamped before the read, on the rule both tester poll loops follow, and one
    last pass is taken when `stop` is set, so the series ends at the run's end
    rather than up to a poll before it.
    """
    read = reader or read_members

    def poll():
        while True:
            sampled_s = time.monotonic()
            try:
                usage, errors = read(recorder.members)
            except Exception as exc:
                # Never let a sampling hiccup take down a running benchmark;
                # every member counts as unread on this pass instead.
                usage = {}
                errors = {m['name']: '{0}: {1}'.format(type(exc).__name__, exc)
                          for ms in recorder.members.values() for m in ms}
            recorder.observe(sampled_s, usage, errors)
            if stop.is_set():
                return
            stop.wait(interval)

    t = Thread(target=poll)
    t.daemon = True
    t.start()
    return t


# Teardown patience for the final cgroup pass, not a measurement: reading a few
# dozen files takes well under a millisecond.
ROLE_CPU_TEARDOWN_WAIT_S = 5.0


def controller_memory_free(queue):
    '''collect stats on the whole machine that is running the tests'''
    def stats():
        output = {}
        output['who'] = 'controller'

        while True:
            if controller_stop.is_set():
                return
            free = check_output(['free', '-m']).decode('utf-8').split('\n')[1]
            g = re.match(r'.*\d+\s+(\d+)', free).groups()
            output['free'] = float(g[0]) * 1024 * 1024
            output['time'] = datetime.datetime.now()
            queue.put(output)
            controller_stop.wait(1)

    t = Thread(target=stats)
    t.daemon = True
    t.start()

# Stops the controller sampling threads at the end of a run. This used to be a
# plain module-level bool that finish_bench() assigned without `global`, so the
# assignment created a local and the threads never stopped -- and batch() calls
# bench() in-process once per cell, so a 40-run batch finished with 40 mpstat
# loops, 40 `free` loops and 40 `ps` loops still polling. bgperf was
# manufacturing the very contention it now reports, growing run over run.
# Runs are strictly sequential, so one module-level Event is enough.
controller_stop = threading.Event()

# Why this process is stopping, if it is. Module-level for the reason
# `controller_stop` is: runs are strictly sequential, and a batch's cell loop
# and the run inside it have to read the same answer.
#
# Deliberately *not* cleared per run, unlike `controller_stop`. A stop asked
# for during cell 7 must still be refused-upon at cell 8; clearing it between
# cells would let a batch answer a stop by starting another cell.
stop_signal = StopSignal()


def install_stop_handlers():
    """Make SIGTERM an orderly stop rather than a killed process.

    A host being shut down sends SIGTERM and then SIGKILL shortly after, which
    does not finish a cell -- an MRT cell runs for tens of minutes -- so this
    never tries to save the cell in flight. It marks the stop, and the loops
    that would otherwise keep running abandon what they are doing at their
    next check, stopping the samplers on the way out. What is kept is every
    cell result already written, and the guarantee that nothing half-done is
    recorded as done. The process then exits 143.

    **SIGINT is left alone.** Ctrl-C already raises `KeyboardInterrupt`, which
    unwinds immediately; routing it through here would make an interactive
    interrupt *slower* and less predictable than it is now.

    Only works from the main thread, which is where the CLI entry point runs.
    A failure to install is not worth failing a run over -- it leaves the
    process exactly as it behaved before this existed.
    """
    def handle(signum, frame):
        if stop_signal.request('SIGTERM'):
            print('\nSIGTERM: stopping at the next cell boundary; the cell in '
                  'flight is abandoned rather than recorded')

    try:
        signal.signal(signal.SIGTERM, handle)
    except (ValueError, OSError):
        pass


def monitor_sample_monotonic_s(info, fallback_clock=None):
    '''Read a producer timestamp, falling back for legacy queue messages.'''
    if 'monotonic_s' in info:
        return info['monotonic_s']
    return (fallback_clock or time.monotonic)()


# The cadence `Monitor.stats()` is asked for between two `gobgp neighbor -j`
# execs -- passed into that loop, not merely asserted about it, so the floor
# published with every monitor-owned resolution cannot drift away from the
# sleep the loop actually takes. It is the cadence asked for, and so the floor of the resolution
# rather than the resolution itself: a poll costs a read before it waits.
# Every derived interval is quantised by the gap the loop actually achieved,
# which each event carries instead of assuming this.
MONITOR_POLL_INTERVAL_S = 1

# The generators are polled at the monitor's own cadence, so the two sides of
# a run are read at the same resolution -- which is what makes the interval
# between a generator's completion and the monitor's required count a
# measurement rather than the difference between two instruments.
TESTER_POLL_INTERVAL_S = MONITOR_POLL_INTERVAL_S

# The receivers are polled at the monitor's cadence too, and for a sharper
# reason than the generators are: `monitor_delta_s` is the distance between one
# receiver's poll and one monitor poll, so reading the two sides at different
# cadences would make that number a property of the instruments rather than of
# the target. A round is one `docker exec` per receiver and cannot be batched
# -- each is its own container -- so the loop waits to a deadline measured from
# the sample and publishes the gap it achieved, exactly as the generator loop
# does.
RECEIVER_POLL_INTERVAL_S = MONITOR_POLL_INTERVAL_S

# How long the teardown waits for the receiver poll, as a floor plus an
# allowance per receiver. It has to scale, because a round is one serialised
# `docker exec` per receiver and `resolve_receivers()` bounds that count at
# nothing: a flat wait long enough for six receivers expires on fifty, and what
# it would drop is the closing round -- exactly the evidence that round exists
# to collect. Measured: ~0.63s per read on a loaded host (3.8s for six), and
# the teardown may have to wait out a round in flight *and* the closing one, so
# ~1.3s per receiver is the expected worst case and this is a wide margin on
# it. Patience rather than a measurement: it is taken after `total time` has
# been stopped, so it reaches no published column, and its only job is to stop
# a `docker exec` that never returns from hanging the teardown for ever.
# Sized for the GoBGP receivers. A sink receiver's read is a file read on the
# host, so under `--monitor sink` both this and the duty cycle are far more
# than a round needs, which costs nothing.
EXPORT_POLL_TEARDOWN_WAIT_S = 30
EXPORT_POLL_TEARDOWN_PER_RECEIVER_S = 5

# One round in this many: a round that overruns the cadence waits at least as
# long as it took, so the receiver poll can never spend more than half its time
# inside containers. It is a policy, not a measurement -- the instrument runs
# during the window `elapsed (s)` and `max cpu %` describe, and `gobgp` is in
# `contention.BGPERF_PROCESSES`, so nothing in the row would report it. The
# cost is paid in resolution, which every interval publishes.
EXPORT_POLL_MAX_DUTY = 2

# The starting value for the free-memory minimum, above any real reading so the
# first sample can only lower it. An untouched sentinel therefore means the
# sampler never fired, which host_evidence() reports as "not measured" rather
# than as a machine with a petabyte free.
UNSAMPLED_MIN_FREE = 1_000_000_000_000_000


def observe_tester_sample(info, recorders, errors):
    '''Feed one polled generator sample to its recorder.

    A recorder that rejects a sample -- a poll that went backwards, or one
    whose session keys changed -- is retired here with the reason kept for the
    artifact. The events it already holds stay usable, and a fault in the
    measurement wiring never ends a run that is otherwise producing a result.
    '''
    recorder = recorders.get(info['who'])
    if recorder is None or info['who'] in errors:
        return False
    try:
        # measurements.MeasurementEventError is a ValueError; the rest of what
        # observe() rejects (a bad counter, a value that is not an offering)
        # raises the plain builtin kinds.
        recorder.observe(info['monotonic_s'], info['tester_offering'])
    except (ValueError, TypeError) as e:
        errors[info['who']] = str(e)
        return False
    return True


def tester_offering_complete(recorders, errors):
    """Whether every generator has reported offering its whole table.

    True or False, or None where there is no evidence to gate on: no tester in
    the run reports its offering, or a recorder that had not completed was
    retired over a fault in the measurement wiring. A retired recorder must
    not end or stall a run that is otherwise producing a result
    (`observe_tester_sample()`), so such a run is decided as runs were before
    the convergence gate read this.

    A generator whose polls merely fail to read is deliberately *not* None.
    Reads fail routinely while containers come up and succeed afterwards
    (`note_tester_read_failure()`), so withdrawing the evidence on any failure
    would switch the gate off for the run that needs it. One that never reads
    again cannot be shown to have offered its table, and on a target with no
    second witness that run ends at STUCK_S naming the generators rather than
    converging on one peer's table.
    """
    if not recorders:
        return None
    for name, recorder in recorders.items():
        if name in errors and not recorder.complete:
            return None
    return all(recorder.complete for recorder in recorders.values())


def note_tester_read_failure(info, failures):
    '''Count a poll that could not be read, keeping the first reason.

    Deliberately not the dict that retires a recorder: a read can fail once
    while the container is still coming up and succeed for the rest of the run,
    and retiring the generator's measurement over that would throw away the
    evidence the poll exists to collect.
    '''
    record = failures.setdefault(
        info['who'], {'polls': 0, 'first_reason': info['tester_offering_error']})
    record['polls'] += 1
    return record


def tester_lifecycle_summary(recorders, errors, read_failures=None):
    '''Merged generator events, and the evidence that is not an event.'''
    read_failures = read_failures or {}
    events = []
    evidence = {}
    for name, recorder in recorders.items():
        events.extend(recorder.events)
        detail = {'backpressure': recorder.backpressure}
        if name in errors:
            detail['observation_error'] = errors[name]
        if name in read_failures:
            detail['read_failures'] = read_failures[name]
        evidence[name] = detail
    return events, evidence


def controller_export_stats(receivers, recorder, state, read_failures, stop,
                            interval=RECEIVER_POLL_INTERVAL_S,
                            delivery_stop=None):
    '''Poll what the target has exported to each receiver, into its recorder.

    Returns the poll thread, so the teardown can wait for a round still in
    flight.

    **This is the one sampler that does not go through the run's queue**, and
    the reason is that nothing would reliably take its messages out again.
    Everything else in that queue is consumed by `bench()`'s monitor loop,
    which stops the instant convergence is declared; after that the queue is
    read only by `run_churn_bursts()` and `run_policy_reload()`, which skip
    anything that is not a monitor sample. So a round completing anywhere near
    the end of the run -- and a round takes seconds at the fan-out sizes this
    exists to measure -- would be queued and never observed, publishing a
    receiver that had been served as one that never was, with the stale count
    from the previous round beside it. Writing to the recorder here removes the
    question of who consumes the message: this thread is its only writer, and
    `finish_bench()` reads it once this thread has stopped.

    `delivery_stop` closes the measurement window. What this measures is the
    *delivery* of the table -- the window `elapsed (s)`, `max cpu %` and
    `max mem (GB)` all describe -- so it ends where they end, at convergence,
    rather than running on into a churn burst or a policy reload and exec'ing
    into containers throughout the interval whose cost is being measured. It is
    per run and never cleared, unlike `controller_stop`, which is cleared at
    the top of every batch cell: a round still in flight when a cell ends would
    otherwise find that event clear again and poll on against containers that
    are gone.

    One loop for the whole fan-out rather than one per receiver, and the loop
    is rate-limited, because this instrument is inside the window it measures.
    Its execs run during the delivery that `elapsed (s)`, `max cpu %` and
    `min free mem (GB)` describe -- the very columns a `--receivers 0` against
    `--receivers N` comparison rests on -- and `max foreign cpu %` cannot
    report them: `gobgp` is in `contention.BGPERF_PROCESSES`, so the poll's own
    load is filtered out by name, exactly as `birdc` is for the generator poll.

    Two things bound it. Serialising is self-throttling: a thread per receiver
    would run N execs every `interval` however long each takes, while a round
    that takes `r` runs N execs every `r + wait`, which is fewer per second the
    slower the reads get. And **every** round waits at least its own duration
    afterwards (`EXPORT_POLL_MAX_DUTY` of 1 in 2), not only one that overran
    the cadence: four receivers at a 200ms read give a 0.8s round inside a 1s
    cadence, which is 80% of the window spent inside containers without ever
    tripping an overrun. `resolve_receivers()` imposes no upper bound on the
    receiver count, so `--receivers 50` must not become a benchmark of
    `docker exec`. What that costs is resolution -- the 6-receiver run measured
    3.8s rounds and now publishes a 7.1s gap -- and resolution is published
    with every interval it bounds.

    Every receiver in one round shares the round's own timestamp, and the cost
    of that is bounded rather than hidden. A round takes real time -- 2.8s for
    six receivers on a loaded box, measured -- so a receiver read late in a
    round is dated to the round's start and can appear to reach a state up to
    one round-gap before a receiver read early in it. That is exactly the gap
    published as the event's `poll_resolution_s`: a receiver whose read shows
    the state one round later carries that round's gap as its resolution, and
    `export_spread_s` is compared against the wider of the two. So a fan-out
    served simultaneously can be off by at most one gap and can never be
    published as a *resolved* spread -- verified on a 6-receiver 1M-prefix run,
    which reported a 3.849s spread against a 3.849s resolution and said so.

    That paragraph describes a GoBGP fan-out. A sink receiver's events are
    dated by its own log lines instead (measurement plan 7b): the round only
    decides *that* an event happened, `read_export()` reads each log as of the
    round's stamp, and the event carries its line's date and bound. The
    round's timestamp and gap then bound only an event whose line could not
    be used, which says so in `sink_dates_refused`.
    '''
    def ended():
        return stop.is_set() or (delivery_stop is not None
                                 and delivery_stop.is_set())

    def round_of_reads():
        '''Read every receiver once and record it. Returns the round's counts.'''
        # Stamped before the round, not after, for the reason both other poll
        # loops give: the round is a `docker exec` per receiver, and dating it
        # to when the reads finished would push every export event later by a
        # whole round while the monitor's stays early -- biasing
        # `monitor_delta_s`, whose sign is the finding.
        sampled_at = time.monotonic()
        accepted = {}
        dates = {}
        errors = {}
        for receiver in receivers:
            try:
                # A sink receiver answers with its log's `sink` section too,
                # read as of this round's stamp; a GoBGP one with None (7b).
                accepted[receiver.name], section = receiver.read_export(
                    sampled_at)
            except Exception as e:                      # noqa: BLE001
                # A read that could not be made is missing evidence, not a
                # receiver holding nothing, and not a reason to end a run that
                # is otherwise producing a result. Recorded as None and
                # counted, so a null export interval can be told apart from one
                # the instrument simply never resolved.
                accepted[receiver.name] = None
                errors[receiver.name] = repr(e)
                continue
            if section is None:
                continue
            try:
                dates[receiver.name] = sink_event_dates(
                    section, SINK_CLOCK_OFFSET_LIMIT_NS)
            except Exception as e:                      # noqa: BLE001
                # Guarded apart from the read: a count that was read stands
                # whatever happens to its dating, which falls back to the
                # round's -- losing the finer date must never cost the
                # observation.
                dates[receiver.name] = SinkDates(
                    refused='the sink section could not be read: {0!r}'.format(
                        e))
        note_export_read_failures(errors, read_failures)
        observe_export_sample(sampled_at, accepted, recorder, state,
                              sink=dates or None)
        return sampled_at, accepted

    def poll():
        try:
            poll_rounds()
        except Exception as e:                          # noqa: BLE001
            # The narrow catch in `observe_export_sample()` mirrors the
            # generator poll's, but that one runs in `bench()`'s main loop
            # where an unexpected exception is loud. This runs on a daemon
            # thread: anything escaping would end the poll silently, leave
            # `is_alive()` false so no `poll_incomplete` is written, and
            # publish the receivers that were never reached as a finding about
            # the target rather than about a dead instrument.
            state.setdefault(
                'observation_error',
                'the receiver poll raised and stopped: {0!r}'.format(e))

    def poll_rounds():
        polled = False
        while not ended():
            polled = True
            sampled_at, _ = round_of_reads()
            # A retired recorder can record nothing more, so polling on is the
            # instrument charging the run for its own overhead and no longer
            # collecting anything.
            if 'observation_error' in state:
                return
            # Judged on the recorder's retained view rather than on this
            # round's dict. `ExportEventRecorder.accepted` keeps what each
            # receiver was last *seen* holding, which is the whole reason a
            # failed read is not a receiver holding nothing -- and a transient
            # exec failure on the round that completes the fan-out would
            # otherwise keep the loop running for the rest of the delivery
            # window, at half duty, inside the window whose `max cpu %` and
            # `min free mem (GB)` the run publishes. The events for that round
            # have already been recorded from the same reads.
            if export_poll_can_stop(recorder.accepted,
                                    recorder.required_prefixes):
                return
            # Wait to a deadline measured from the sample rather than piling a
            # fixed interval on top of the round -- the generator loop's rule,
            # since a fixed sleep after the read makes the real cadence
            # `read + interval` while every event claims the nominal one.
            #
            # Floored at the round's own duration, on every round rather than
            # only on one that overran: at four receivers and a 200ms read the
            # round is 0.8s inside a 1s cadence, which is 80% of the window
            # spent inside containers without ever tripping an overrun. The
            # round grows with the receiver count and nothing bounds that
            # count, so the instrument's share of the window it measures is
            # capped here instead -- in a load `max foreign cpu %` cannot see.
            round_s = time.monotonic() - sampled_at
            remaining = sampled_at + interval - time.monotonic()
            remaining = max(remaining, round_s * (EXPORT_POLL_MAX_DUTY - 1))
            waited = delivery_stop if delivery_stop is not None else stop
            waited.wait(remaining)
        # One closing round, on whichever event ended the window -- the wait
        # returning, or `ended()` finding either event set at the top. The gap
        # between rounds is wider than the window that follows the monitor's
        # check-point: at six receivers a round plus its floor, against the
        # five monitor polls between the check-point and convergence. Ending
        # without a last look would publish a fan-out served in that gap as one
        # that was never served at all -- the same false conclusion an earlier
        # round of review found for the churn case, reached from the other
        # side. The read is stamped when it is taken, after the window closed,
        # and carries the gap since the previous round as its resolution, which
        # is the honest statement of when it could have happened.
        # `finish_bench()` waits for it, after `total time` has been stopped.
        if polled:
            round_of_reads()

    t = Thread(target=poll)
    t.daemon = True
    t.start()
    return t


def export_poll_teardown_wait_s(receivers):
    '''How long the teardown waits for the receiver poll, for this fan-out.'''
    return (EXPORT_POLL_TEARDOWN_WAIT_S
            + EXPORT_POLL_TEARDOWN_PER_RECEIVER_S * max(0, receivers))


def drain_stale_samples(q):
    '''Discard whatever queued up while nothing was consuming the queue.

    Returns how many messages were dropped.

    The post-convergence workloads date their own start from the monitor sample
    they are holding when they issue the command -- `ChurnEventRecorder` stamps
    `churn_burst_started` from the last sample it observed, and the reload does
    the same -- so a backlog makes the first burst look as though it began
    seconds before the `birdc` that carried it. `withdraw_s` is published
    against a 1.0s resolution, so a few seconds of backlog is not a rounding
    error, it is the whole measurement.

`bench()`'s monitor loop keeps this queue nearly empty, so the backlog is a
    message or two rather than seconds' worth -- and that is still up to a
    whole poll of mis-dating on the one measurement whose resolution is a
    single poll. It is not about the export poll: that is never running when
    this is called, since a run driving a post-convergence workload does not
    take the export measurement at all. It was found while removing a wait that
    *did* make the backlog seconds long, and it outlived that wait because the
    smaller hazard is real on its own and predates both.

    Everything discarded here is stale by construction: it accumulated after
    convergence, when the delivery had been measured and no workload had
    started. The churn baseline is the converged count, which is passed
    separately, and `run_policy_reload()` already refuses target CPU samples
    from before its command was issued for the same reason.
    '''
    dropped = 0
    while True:
        try:
            q.get_nowait()
        except QueueEmpty:
            return dropped
        dropped += 1


def observe_export_sample(monotonic_s, accepted, recorder, state, sink=None):
    '''Record one polled round of receiver counts.

    A recorder that rejects a round -- one that went backwards, or one whose
    receiver set changed -- is retired here with the reason kept for the
    artifact, exactly as a generator's is: the events it already holds stay
    usable, and a fault in the measurement wiring never ends a run that is
    otherwise producing a result.
    '''
    if recorder is None or 'observation_error' in state:
        return False
    try:
        # Passed only when there is one, so a GoBGP fan-out's call is the one
        # it always was.
        if sink is None:
            recorder.observe(monotonic_s, accepted)
        else:
            recorder.observe(monotonic_s, accepted, sink=sink)
    except (ValueError, TypeError) as e:
        state['observation_error'] = str(e)
        return False
    return True


def note_export_read_failures(errors, failures):
    '''Count the receivers one round could not read, keeping the first reason.

    Deliberately not the state that retires the recorder, on the rule
    `note_tester_read_failure()` states: a read can fail once while a container
    is busy and succeed for the rest of the run, and retiring the whole
    fan-out's measurement over that would throw away the evidence the poll
    exists to collect.
    '''
    for name, reason in (errors or {}).items():
        record = failures.setdefault(name, {'polls': 0, 'first_reason': reason})
        record['polls'] += 1
    return failures


def export_lifecycle_summary(recorder, state, read_failures,
                             required_prefixes, receiver_names=(),
                             unmeasured_reason=None):
    '''Merged receiver events, and the export evidence that is not an event.

    Returns `((), None)` where the run had no fan-out, so a document produced
    by every command line that predates `--receivers` is unchanged.

    A run that *had* a fan-out and could not measure it says so instead. An
    absent section on a run whose `run.receivers` is 3 is exactly what an older
    build wrote, so silence there would be indistinguishable from a build that
    never took the measurement -- and `unmeasured_reason` is deliberately not
    `observation_error`, which means a poll that was rejected mid-run. A
    measurement never started and one abandoned partway are different findings.
    '''
    if recorder is None:
        if not receiver_names:
            return (), None
        return (), {
            'required_prefixes': required_prefixes,
            'unmeasured_reason': unmeasured_reason or 'no reason recorded',
            'sessions': {name: {'accepted_prefixes': None}
                         for name in receiver_names},
        }
    accepted = recorder.accepted
    sessions = {}
    for name in sorted(recorder.receivers, key=natural_key):
        # The last count read from each receiver, which is the only thing that
        # says how far a receiver that never finished actually got -- the event
        # stream carries counts only for the two events that fired.
        detail = {'accepted_prefixes': accepted.get(name)}
        if name in read_failures:
            # Copied, not referenced. Where the teardown wait expired the poll
            # thread is still writing these, and a record handed on by
            # reference can change size between here and `json.dump()`.
            detail['read_failures'] = dict(read_failures[name])
        sessions[name] = detail
    evidence = {'required_prefixes': required_prefixes, 'sessions': sessions}
    for key in ('observation_error', 'poll_incomplete'):
        if key in state:
            evidence[key] = state[key]
    return tuple(recorder.events), evidence


def target_holds_suffix(witness):
    '''The target-side half of the progress line, or empty.

    Every sum is tested against None rather than truthiness: a target with
    every session up and no routes yet has legitimately measured 0, and
    collapsing that into the withheld case hides the one the guard is for.
    '''
    parts = []
    for key, label in (('best_paths', '{0} prefixes'),
                       ('imported_paths', '{0} paths'),
                       ('exported_to_monitor', '{0} exported to the monitor')):
        value = (witness or {}).get(key)
        if value is not None:
            parts.append(label.format(value))
    return ', target holds: ' + ' / '.join(parts) if parts else ''


def scenario_mrt_tester_class(tester):
    '''The class that plays back a scenario's `type: mrt` tester.

    There is no default injector. It used to be gobgp, which was removed as a
    generator on 2026-09-29 -- it was slow enough to become the bottleneck
    itself -- and silently substituting another would run a different workload
    than the scenario was written for.
    '''
    injector = tester.get('mrt_injector')
    if injector == 'exabgp':
        return ExaBGPMrtTester
    if injector == 'bgpdump2':
        return Bgpdump2Tester
    if injector == 'gobgp':
        raise ValueError('mrt_injector gobgp was removed: GoBGP is only the '
                         'monitor now. Use mrt_injector: bgpdump2')
    if injector is None:
        raise ValueError('a type: mrt tester needs an mrt_injector (bgpdump2 '
                         'or exabgp); the old default, gobgp, was removed')
    raise ValueError('invalid mrt_injector: {0!r}'.format(injector))


def bench(args):
    """Compatibility entry point for the extracted run lifecycle."""
    if getattr(args, 'exploratory', False) and not getattr(args, 'mrt_spec', None):
        raise ValueError('Exploratory mode requires native MRT')
    if getattr(args, 'mrt_spec', None):
        import native_mrt
        return native_mrt.bench(sys.modules[__name__], args)
    if getattr(args,'control_dir',None):
        import native_mrt
        return native_mrt.bench(sys.modules[__name__],args)
    if any(getattr(args, key, None) for key in ('mrt_spec_sha256','generator_image','observer_image')):
        raise ValueError('Native MRT image/hash/control options require --mrt-spec')
    return run_lifecycle.bench(
        sys.modules[__name__], args)


def collect_provenance(args, target, monitor, testers):
    '''Version and image of every daemon that took part in the run.

    The target alone does not describe a result: the testers generate the load
    and the monitor is the instrument every timing is read from, so all three
    have to be recorded for anyone else to reproduce the numbers. Reading them
    is only possible while the containers are still up.
    '''
    def describe(daemon, container):
        return {'daemon': daemon,
                'image': normalize_image_name(container.image),
                'version': container.version_string()}

    provenance = {
        'target': describe(args.target, target),
        'monitor': describe(run_monitor(args), monitor),
        'testers': [],
    }
    # A run can be a hundred tester containers off one image. Ask one per
    # distinct image and record how many ran, rather than exec'ing into each.
    by_image = {}
    for t in testers:
        key = normalize_image_name(t.image)
        if key not in by_image:
            by_image[key] = describe(getattr(args, 'tester_type', None) or 'tester', t)
            by_image[key]['count'] = 0
        by_image[key]['count'] += 1
    provenance['testers'] = list(by_image.values())
    return provenance


# Resolved once, at startup, and reused.  The revision that matters is the code
# that is *running*, and a lazy read taken at the first artifact write is not
# that: the first write is at the end of cell 1, potentially an hour into a
# batch, so an operator editing the tree while it ran -- or the unattended
# driver committing to its own branch -- would stamp every cell, the finished
# one included, with a HEAD that never ran. `capture_tool_revision()` is called
# before the first container; the lazy path remains for callers that never go
# through `main()`, which is the tests.
_TOOL_REVISION = None


def tool_revision(run=None):
    """The checked-out revision, or a string saying why it is not known.

    Never a guess -- the contract `Container.version_string()` already applies
    to daemons, applied to bgperf2 itself. A tree with uncommitted changes is
    reported as `<sha>-dirty` rather than as the commit it is nearest: a
    campaign row traced to a commit that does not contain the code that
    produced it is worse than one that says it cannot be traced, because only
    the second is visible to whoever is reading it.

    `run` is injectable so this can be tested without depending on the tree the
    tests happen to run in -- which is the same reason it exists at all.
    """
    def git(*argv):
        return subprocess.run(('git', '-C', str(REPO_ROOT)) + argv,
                              capture_output=True, text=True, timeout=10)

    runner = run or git
    try:
        head = runner('rev-parse', 'HEAD')
        if head.returncode != 0:
            return 'UNKNOWN: git rev-parse failed: {0}'.format(
                head.stderr.strip() or head.returncode)
        revision = head.stdout.strip()
        if not revision:
            return 'UNKNOWN: git rev-parse returned nothing'
    except Exception as e:
        return 'UNKNOWN: {0}: {1}'.format(type(e).__name__, e)

    # Its own try, because the revision is already known by this point and a
    # `git status` that raises -- a 10s timeout on a cold index or a loaded
    # host, most concretely -- must not throw it away and report the run as
    # having no traceable build at all. A batch that hit that at startup would
    # stamp every cell of the matrix with `UNKNOWN`.
    #
    # `--untracked-files=no` because `-dirty` is a claim about the *code*, and
    # an untracked file is usually not that: `bd` rewrites `.beads/issues.jsonl`
    # on any issue activity and that path is neither tracked nor ignored here,
    # so counting it would mark nearly every run dirty and empty the flag of
    # the meaning it exists for. The gap this leaves is stated in the
    # measurement dictionary rather than hidden: a *new* module that has never
    # been added is code that ran and is not counted.
    try:
        state = runner('status', '--porcelain', '--untracked-files=no')
        if state.returncode != 0:
            # The commit is known and its cleanliness is not.  Publishing the
            # bare sha here would assert a clean tree on the strength of a
            # check that failed.
            return '{0} (worktree state unknown: {1})'.format(
                revision, state.stderr.strip() or state.returncode)
        return revision + ('-dirty' if state.stdout.strip() else '')
    except Exception as e:
        return '{0} (worktree state unknown: {1}: {2})'.format(
            revision, type(e).__name__, e)


def capture_tool_revision():
    '''Resolve the revision now, before anything runs, and cache it.'''
    global _TOOL_REVISION
    if _TOOL_REVISION is None:
        _TOOL_REVISION = tool_revision()
    return _TOOL_REVISION


def tool_provenance():
    """Which bgperf2 measured the run, beside which daemons it measured.

    The daemon versions say what was benchmarked and nothing about the code
    that timed it -- and over this plan's phases the timing code is exactly
    what changed under those daemons. `POLICY_VERSION` exists so two runs'
    verdicts can be told apart; without the revision beside it, two runs of one
    policy version cannot be.

    The campaign plans require a manifest to carry both. Recorded in the events
    artifact as well as the version manifest, on the rule both `run` blocks
    already follow: the events artifact is what `findings.py` reads and what a
    summary groups by, and a reader who has only that document must still be
    able to say which build wrote it.
    """
    return {
        'revision': capture_tool_revision(),
        'event_schema': EVENT_ARTIFACT_SCHEMA,
        'findings_schema': FINDINGS_SCHEMA,
        'findings_policy': POLICY_VERSION,
    }


def write_provenance(args, provenance, prefix):
    '''Write the full build manifest beside the run's other output.

    The CSV carries the headline versions so runs can be compared at a glance;
    this carries the whole set, including the image each container ran from.
    '''
    doc = dict(provenance)
    doc['bgperf2'] = tool_provenance()
    doc['run'] = {
        'name': run_name(args),
        'date': datetime.date.today().strftime('%Y-%m-%d'),
        'peers': args.neighbor_num,
        'prefixes_per_peer': args.prefix_num,
        'tester_type': getattr(args, 'tester_type', None),
        # How many peers announced each prefix block, and only where bgperf2
        # is what decided that: under `-f` the scenario file states each
        # neighbour's paths, so a 1 here would be an assertion about a
        # workload bgperf2 did not build. Provenance never guesses.
        'path_diversity': (None if getattr(args, 'file', None) else
                           getattr(args, 'path_diversity', None)
                           or DEFAULT_PATH_DIVERSITY),
        'receivers': (None if getattr(args, 'file', None) else
                      getattr(args, 'receivers', None) or DEFAULT_RECEIVERS),
        # The length of every synthetic prefix, and only where bgperf2 built
        # the table: a scenario file states its own prefixes. Both blocks,
        # for the reason `path_diversity` is in both.
        'prefix_length': recorded_prefix_length(args),
        # Whether the generator carried per-block policy attributes. `None`
        # under `-f`, where the scenario file states what is announced.
        'tester_attributes': recorded_tester_attributes(args),
        # The generated import policy and the count it was checked against,
        # or `None` for a run with none.
        'import_policy': recorded_import_policy(args),
        # The cores each role was confined to, or None for every core. Known
        # under `-f` too, unlike the workload keys around it: bgperf2 starts
        # the containers whatever wrote the scenario.
        'pin': pin_cpusets(getattr(args, 'pin', None)) or None,
        # The instrument every timing in this run was read from. Known under
        # `-f` too: bgperf2 starts the monitor whatever wrote the scenario.
        'monitor': run_monitor(args),
        # What the run withdrew and put back after it converged, and how many
        # times. `None` under `-f` for the reason the two above are: the
        # scenario file states what each peer announces, and churn is refused
        # there, so a 0 would be an assertion about a workload bgperf2 did not
        # build.
        'churn_prefixes': (None if getattr(args, 'file', None) else
                           getattr(args, 'churn_prefixes', None)
                           or DEFAULT_CHURN_PREFIXES),
        'churn_bursts': (None if getattr(args, 'file', None) else
                         getattr(args, 'churn_bursts', None)
                         or DEFAULT_CHURN_BURSTS),
        # And the reload, on the same rule and for the same reason: it changes
        # what the target held at the end of the run, and the only other
        # carrier is the `pr2` in the filename. `None` under `-f` because the
        # scenario file states the peers a policy would reject and a reload is
        # refused there -- so a 0 would be an assertion about a workload
        # bgperf2 did not build.
        'policy_reload_blocks': (None if getattr(args, 'file', None) else
                                 getattr(args, 'policy_reload_blocks', None)
                                 or DEFAULT_POLICY_RELOAD_BLOCKS),
        # Which pass over the matrix this row came from, or None for a batch
        # that made one pass. The name carries it too, but a summary over
        # repetitions should not have to parse a label to group them.
        'repetition': getattr(args, 'repetition', None),
        'filter_test': getattr(args, 'filter_test', None),
    }
    if getattr(args,'defer_graphs',False):doc['run']['defer_graphs']=True
    path = results_path(args.results_dir, prefix + '.versions.json')

    # Through `atomic_write()`, not a plain `open(path, 'w')`. A kill landing
    # inside `json.dump` leaves a *truncated* manifest rather than the
    # old-or-new an atomic writer guarantees -- and provenance is the one
    # record this repository says must never guess: a half-written
    # `versions.json` beside a completed cell is a row whose target version
    # cannot be established, which `--resume` will then skip because its
    # cell result is already recorded. See
    # docs/invariants/provenance-and-verify.md.
    def write(f):
        json.dump(doc, f, indent=2, sort_keys=True)
        f.write('\n')

    atomic_write(path, write)
    return path


def note_foreign_cpu_sample(output_stats, info):
    """Keep the largest foreign-CPU sample, and the names that produced it.

    The number and the names move together and only together: a peak taken
    from one sample beside names taken from another is two moments in the run
    reported as one, and the whole point of the names is that they describe
    the sample the published maximum came from.

    A sample that carries no names still sets the maximum. Losing a peak
    because the competitors could not be listed would understate the very
    column that decides whether the row is comparable.

    It is a function rather than four lines inside bench()'s monitor loop
    because no Docker-free test can drive that loop, and a rule that cannot be
    tested is one review has already deleted here twice.
    """
    foreign = info['foreign_cpu']
    if foreign > output_stats['max_foreign_cpu']:
        output_stats['max_foreign_cpu'] = foreign
        output_stats['max_foreign_cpu_processes'] = info.get(
            'foreign_cpu_processes')


def host_evidence(output_stats):
    '''The run-level evidence that is not an event, for the findings policy.

    These come from the controller's own sampler threads rather than from any
    container, so they never enter the lifecycle stream -- but a busy or
    nearly-full machine is exactly the case where the intervals in that stream
    must not be attributed to a daemon.

    The two minima start at sentinels so the first sample can only lower them,
    which means an untouched sentinel is "never sampled" and not "the machine
    was idle". Free memory says so; `min_idle` at 100 is left as it is, since
    an idle host and an unsampled one lead to the same finding: none.
    '''
    free = output_stats.get('min_free')
    return {
        'min_idle_percent': output_stats.get('min_idle'),
        'max_foreign_cpu_percent': output_stats.get('max_foreign_cpu'),
        # Who that CPU was, from the sample that set the maximum. None means
        # no sample ever set one, which is not the same as a machine whose
        # competitors could not be named -- absent is also what an older build
        # wrote, so an empty list would read as "nobody" on both.
        'max_foreign_cpu_processes':
            output_stats.get('max_foreign_cpu_processes'),
        'min_free_bytes': None if free == UNSAMPLED_MIN_FREE else free,
        'total_memory_bytes': output_stats.get('memory'),
    }


def target_table_unmeasured(target, samples):
    '''Why a target that could have been asked produced no witness, or None.

    A daemon with no gauge gets no section at all and no reason, which is the
    document every run without a witness has always written. Two daemons
    answer, with different halves -- BIRD all three sums, FRR everything but
    `best_paths` -- so "non-BIRD" is no longer the same set. A target that *can* answer
    and did not -- its poll thread died on the first read, or the run converged
    before the first target poll landed -- says so by name, on the rule the
    export section already follows: absent is what an older build wrote, so
    silence could not otherwise be told from a build that never took the
    measurement.
    '''
    if samples or not getattr(target, 'REPORTS_TABLE_WITNESS', False):
        return None
    return ('the target reports a table gauge but no sample reached the '
            'monitor loop')


def sampler_read_failures(target, monitor):
    """What the run's own instruments failed to read, or None if nothing did.

    Both samplers read `gobgp neighbor -j`, which answers with its errors
    JSON-encoded; before they were guarded, one such payload ended the reading
    thread for the rest of the run. They survive it now, and this is the run
    saying it happened -- without it, surviving quietly replaces a loud failure
    with a silent gap in exactly the evidence the verdict rests on.

    Absent when both read cleanly, so an ordinary run keeps the document it has
    always written -- except under `--monitor sink`, where the sink's own log
    is read once more at the end (`SinkMonitor.log_evidence()`) and published
    as `sink_log`. A GoBGP run has no such log and its document is unchanged.
    """
    section = {}
    target_failures = getattr(target, 'neighbor_sample_failures', 0) or 0
    if target_failures:
        section['target_neighbor_sampler'] = {
            'failed_reads': target_failures,
            'last_error': getattr(target, 'neighbor_sample_last_error', None)}
    monitor_failures = getattr(monitor, 'monitor_sample_failures', 0) or 0
    if monitor_failures:
        section['monitor'] = {
            'failed_reads': monitor_failures,
            'last_error': getattr(monitor, 'monitor_sample_last_error', None)}
    log_evidence = getattr(monitor, 'log_evidence', None)
    if log_evidence is not None:
        section['sink_log'] = log_evidence()
    return section or None


def write_event_artifact(args, events, prefix, status, testers=None,
                         host=None, churn=None, policy_reload=None,
                         export=None, target_table=None,
                         target_table_unmeasured_reason=None,
                         target_table_witness_rule=None,
                         convergence_rule=None, instrument=None,
                         role_cpu=None, timing_withheld_reason=None):
    '''Atomically preserve lifecycle evidence before post-run collection.

    Returns the document it wrote, so the caller can print the findings it
    derived rather than deriving them a second time from the same events.
    '''
    # A run that asked for churn and ran none still says so. The fallback is
    # taken only where the caller supplied nothing, so a sequence that was
    # driven -- complete or not -- always wins.
    doc = event_artifact(
        events, status, testers=testers,
        churn=churn or unrun_churn_evidence(args, status),
        # A run that asked for a reload and issued none says so, on the rule
        # above it: the fallback is taken only where the caller supplied
        # nothing, so a reload that was driven -- complete or not -- wins.
        policy_reload=(policy_reload
                       or unrun_policy_reload_evidence(args, status)),
        # The caller's evidence, or nothing: a run with no receivers gets no
        # section, because one synthesised there would claim an export
        # measurement that was never taken. A run that *had* receivers and
        # could not measure them supplies its own `unmeasured_reason` --
        # `export_lifecycle_summary()` builds that, so the fallback lives with
        # the summary rather than here.
        export=export,
        # No fallback: a target with no gauge to read has nothing to say here,
        # and a synthesised empty section would claim it was asked. A target
        # that *can* answer and produced nothing is the caller's reason, below.
        target_table=target_table,
        target_table_unmeasured_reason=target_table_unmeasured_reason,
        # What the convergence rule did with that witness, from the tracker
        # that did it. No fallback: a run whose verdict the witness never
        # touched says nothing here rather than publishing a rule that did not
        # fire, which is how it stays legible that the rule is not a filter
        # every run passes through.
        target_table_witness_rule=target_table_witness_rule,
        convergence_rule=convergence_rule,
        instrument=instrument,
        # No fallback: a run built before this sampler, or one that never
        # reached the clock, has no section rather than an empty one.
        role_cpu=role_cpu,
        timing_withheld_reason=timing_withheld_reason)
    # Derived from the finished document rather than from the events, so the
    # policy can only ever reason about intervals this artifact published.
    #
    # Caught, because this function's job is to preserve the evidence and the
    # findings are an opinion about it: by the time it runs, this document is
    # the only record that a converged run happened at all, and losing it to a
    # verdict that could not be formed would be the wrong half to drop.
    try:
        doc['findings'] = derive_findings(doc, host=host)
    except Exception as e:
        doc['findings'] = policy_failure(e)
    doc['bgperf2'] = tool_provenance()
    doc['run'] = {
        'name': run_name(args),
        'peers': args.neighbor_num,
        'prefixes_per_peer': args.prefix_num,
        'tester_type': getattr(args, 'tester_type', None),
        # Without this the document says `peers: 10, prefixes_per_peer: 1000`
        # for a run whose target held 2,000 distinct prefixes and whose monitor
        # required 1,980, and nothing in it can correct the reader: the only
        # other carrier is the `pd5` in the filename. Same rule as
        # `repetition` -- an artifact carries the dimension so a summary does
        # not have to parse a stem to recover it. `None` under `-f` for the
        # reason `write_provenance()` records `None` there.
        'path_diversity': (None if getattr(args, 'file', None) else
                           getattr(args, 'path_diversity', None)
                           or DEFAULT_PATH_DIVERSITY),
        'receivers': (None if getattr(args, 'file', None) else
                      getattr(args, 'receivers', None) or DEFAULT_RECEIVERS),
        # The length of every synthetic prefix, and only where bgperf2 built
        # the table: a scenario file states its own prefixes. Both blocks,
        # for the reason `path_diversity` is in both.
        'prefix_length': recorded_prefix_length(args),
        # Whether the generator carried per-block policy attributes. `None`
        # under `-f`, where the scenario file states what is announced.
        'tester_attributes': recorded_tester_attributes(args),
        # The generated import policy and the count it was checked against,
        # or `None` for a run with none.
        'import_policy': recorded_import_policy(args),
        # Both blocks, for the reason `receivers` is in both.
        'pin': pin_cpusets(getattr(args, 'pin', None)) or None,
        # Both blocks, for the same reason: `findings.py` and
        # `monitor_pair_review.py` read this document, and the stem is the
        # only other carrier.
        'monitor': run_monitor(args),
        # Both `run` blocks carry it, for the reason recorded for
        # `path_diversity` and `repetition`: this document is what
        # `findings.py` reads and what a summary groups by, and the only other
        # carrier is the `ch4x2` in the filename.
        'churn_prefixes': (None if getattr(args, 'file', None) else
                           getattr(args, 'churn_prefixes', None)
                           or DEFAULT_CHURN_PREFIXES),
        'churn_bursts': (None if getattr(args, 'file', None) else
                         getattr(args, 'churn_bursts', None)
                         or DEFAULT_CHURN_BURSTS),
        # And the reload, on the same rule and for the same reason: it changes
        # what the target held at the end of the run, and the only other
        # carrier is the `pr2` in the filename. `None` under `-f` because the
        # scenario file states the peers a policy would reject and a reload is
        # refused there -- so a 0 would be an assertion about a workload
        # bgperf2 did not build.
        'policy_reload_blocks': (None if getattr(args, 'file', None) else
                                 getattr(args, 'policy_reload_blocks', None)
                                 or DEFAULT_POLICY_RELOAD_BLOCKS),
        'repetition': getattr(args, 'repetition', None),
        'filter_test': getattr(args, 'filter_test', None),
    }
    path = results_path(args.results_dir, prefix + '.events.json')

    def write(f):
        json.dump(doc, f, indent=2, sort_keys=True)
        f.write('\n')

    atomic_write(path, write)
    return doc


def write_tester_health_artifact(args, prefix, errors, error_samples,
                                 timeouts, timeout_samples):
    """Preserve the lines behind a nonzero tester error/timeout count.

    `check_timing_evidence.py` rejects a row on any nonzero count, and until
    this existed the count was the whole of what survived: `bench()` rmtree's
    the work directory at the start of the next cell, so by the time anyone
    read the CSV the logs the count was derived from were gone. Block 4 of the
    64 GB timing campaign lost two rows that way -- both converged on the full
    5,000,000 -- and no one could say what the one and two matched lines were,
    or re-measure toward an answer, because a re-run wipes them identically.

    It is a file of its own rather than a section of `<prefix>.events.json`,
    and that is forced: the events artifact is written *before* the log scan on
    purpose (a finding is worth less than the atomic write of the evidence it
    would be derived from), so by here it is already on disk. Appending to it
    would mean either rewriting a document that is deliberately written once,
    or moving the scan above the write and putting a walk of every tester log
    between a converged run and its only durable record.

    Written only when a count is nonzero -- a run with nothing to explain has
    nothing to write.

    **A run that scanned and found nothing removes the file rather than simply
    not writing it.** Every other per-run artifact (`.events.json`,
    `.versions.json`) is rewritten unconditionally, so this is the only one
    that can be left behind by a previous run of the same name: re-running a
    configuration into the same `--results-dir` is the ordinary way to
    re-measure, and returning early would leave a `tester errors: 0` row
    sitting beside error evidence attributed to it. That is worse than no file
    at all, because the stale document names the run.

    **A run that did not scan supersedes nothing, and the caller enforces
    that** -- see the call site, which is deliberately inside the
    `tester_class is not None` branch. A `-r/--repeat` run reports zeros it
    never measured, over reused containers still appending to logs the
    previous capture may well describe.

    It never raises. This runs after the run has converged and after its
    evidence is safe, and the same rule findings follow applies with more
    force: losing a run to the writer for the file that explains a rejection
    would be the failure it was written to fix.
    """
    # `results_path()` is inside the try as well, not above it: it does a
    # `mkdir(parents=True)`, which raises on a read-only or full filesystem,
    # and "it never raises" has to hold for the whole function or it is not a
    # promise. Losing a converged run here -- after `bench_stop` and before
    # `collect_provenance()` -- to the writer of a file that only ever explains
    # a rejection is the failure this was written to fix.
    try:
        path = results_path(args.results_dir, prefix + '.tester-health.json')
        # Removed before anything is written, and on every path that gets this
        # far. `atomic_write()` writes a temp file and renames over the target,
        # so a write that fails would otherwise leave the *previous* run's
        # document at this name -- and a run that then published nonzero counts
        # would have `describe_tester_health()` quote another run's lines as
        # "first of N captured" for a rejection they did not cause. A capture
        # that could not be written must be indistinguishable from one that was
        # never taken, which is the "no captured lines available" path.
        try:
            os.unlink(path)
        except OSError:
            pass
        if not errors and not timeouts:
            return None

        doc = {
            # This is the one artifact a previous run can deliberately
            # leave behind -- a `-r/--repeat` run scans nothing and so
            # supersedes nothing -- and it was the only one with nothing
            # inside it saying whose it is.
            #
            # `run` is the stem, so it identifies the file if it is copied out
            # of its directory; it does **not** separate a preserved capture
            # from the run sitting beside it, because `-r` reuses the same
            # configuration and therefore the same stem. `date` is what does,
            # and only by its time of day -- the CSV's own `date` column is
            # date-only, so two runs of one configuration on one day are
            # otherwise indistinguishable in the published record. That is a
            # thin thread, and it is the honest extent of it; the underlying
            # gap is bgperf2-v6x.
            'run': prefix,
            'date': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'tester_errors': errors,
            'tester_timeouts': timeouts,
            # `sampled` against the count is how a reader tells a complete
            # capture from a truncated one; the limits are published so that
            # judgement does not need this module. Both of them: a capture that
            # stopped at six lines under a limit of twenty stopped because two
            # sessions each hit the per-log cap, and without that second number
            # the fleet-coverage property it exists to give is invisible.
            #
            # `sample_limit` bounds each list, not the pair: errors and
            # timeouts are separate walks with separate lists, so a run with
            # both holds up to twice this many lines.
            'sample_limit_per_list': ERROR_SAMPLE_LIMIT,
            'sample_limit_per_log': ERROR_SAMPLE_PER_LOG,
            'error_samples': error_samples,
            'timeout_samples': timeout_samples,
            'sampled_errors': len(error_samples),
            'sampled_timeouts': len(timeout_samples),
        }

        def write(f):
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write('\n')

        atomic_write(path, write)
    except Exception as e:
        print('could not write tester health evidence: {0}: {1}'.format(
            type(e).__name__, e))
        return None
    print('tester health evidence: {0} ({1} errors, {2} timeouts; '
          '{3} of {1} and {4} of {2} lines captured)'.format(
              path, errors, timeouts,
              len(error_samples), len(timeout_samples)))
    return path


def abandon_run(reason, target, m, testers=()):
    """Compatibility entry point for the extracted run lifecycle."""
    return run_lifecycle.abandon_run(
        sys.modules[__name__], reason, target, m, testers)


def finish_bench(args, output_stats, bench_stats, bench_start, target, m, testers=(), fail=False,
                 lifecycle_events=(), tester_lifecycles=None,
                 tester_observation_errors=None, tester_read_failures=None,
                 export_lifecycle=None, export_state=None,
                 export_read_failures=None, export_required=None,
                 export_receiver_names=(), export_unmeasured_reason=None,
                 export_thread=None, role_cpu=None,
                 churn_evidence=None, policy_reload_evidence=None,
                 target_table=None, target_table_unmeasured_reason=None,
                 target_table_witness_rule=None,
                 convergence_rule=None):

    """Compatibility entry point for the extracted run lifecycle."""
    return run_lifecycle.finish_bench(
        sys.modules[__name__], args, output_stats, bench_stats, bench_start,
        target, m, testers, fail, lifecycle_events, tester_lifecycles,
        tester_observation_errors, tester_read_failures, export_lifecycle,
        export_state, export_read_failures, export_required,
        export_receiver_names, export_unmeasured_reason, export_thread,
        role_cpu, churn_evidence, policy_reload_evidence, target_table,
        target_table_unmeasured_reason, target_table_witness_rule,
        convergence_rule)


# How many problem sessions a churn failure message names before it stops.
# The message reaches the CSV's MSG column, which is one unquoted field in a
# `','.join()`ed row, and a 50-peer fleet that all failed the same way would
# otherwise put fifty replies in it. The count is always stated, so the
# truncation cannot make a wide failure look narrow.
CHURN_FAILURES_NAMED = 3


def issue_churn_command(generators, action):
    """Tell every generator to switch its churn block, and report who did not.

    Returns None when every session carried the command out, and a message
    naming the ones that did not otherwise. A burst nobody performed has no
    symptom at all except the monitor's count not moving, which arrives
    `CHURN_STALL_SAMPLES` later as a stall and reads as a stuck target -- so
    the reply is checked rather than assumed, and checked at the moment the
    command was issued.
    """
    problems = []
    for generator in generators:
        try:
            failures = generator.churn(action)
        except Exception as e:
            # The exec itself failed. Not raised: the run has already converged
            # and its measurement is on disk-bound evidence that a lost churn
            # sequence should not take with it.
            problems.append('{0}: {1!r}'.format(generator.name, e))
            continue
        for session in sorted(failures):
            problems.append('{0} {1}: {2}'.format(
                generator.name, session, ' '.join(failures[session].split())))
    if not problems:
        return None
    named = problems[:CHURN_FAILURES_NAMED]
    if len(problems) > len(named):
        named.append('and {0} more'.format(len(problems) - len(named)))
    return 'churn {0} was not carried out by {1} session(s): {2}'.format(
        action, len(problems), '; '.join(named))


def run_churn_bursts(q, monitor_name, recorder, tracker, generators):
    """Drive the burst sequence off the monitor's own samples.

    This runs *after* convergence has been confirmed and deliberately updates
    none of `output_stats`. The published row describes the initial delivery of
    the table -- `elapsed (s)`, `max cpu %`, `max mem (GB)`, `min free mem
    (GB)` -- and folding a churn burst's peak into those columns would make a
    churn run's row mean something different from every other row in the same
    CSV while looking identical. What the bursts cost is in the artifact, per
    burst.

    Returns `(events, evidence)`. The evidence is what the controller knows and
    the event stream cannot show: whether the sequence ran to the end, and why
    not.
    """
    reason = None
    while True:
        info = q.get()
        # Every other producer is still filling this queue -- the target's
        # stats, the host samplers, any generator poll that has not stopped --
        # and they are drained and dropped rather than accumulated: see above
        # for why none of them may move the row.
        if info.get('who') != monitor_name:
            continue
        sample_monotonic_s = monitor_sample_monotonic_s(info)
        state = info['afi_safis'][0]['state']
        accepted = int(state['accepted'] if 'accepted' in state else 0)
        recorder.observe(sample_monotonic_s, accepted)
        step = tracker.update(accepted)

        # What this sample closed is recorded before what it opens, so the
        # events sort the way the sequence ran even when both land on one
        # timestamp.
        if step.completed == ChurnBurstTracker.WITHDRAW_PHASE:
            recorder.note_withdraw_complete(step.burst)
        elif step.completed == ChurnBurstTracker.REANNOUNCE_PHASE:
            recorder.note_burst_complete(step.burst)
            print('churn burst {0}/{1}: table restored at {2} prefixes'.format(
                step.burst, tracker.bursts, accepted))

        if step.action == ChurnBurstTracker.WITHDRAW:
            recorder.note_burst_started(step.burst)
            print('churn burst {0}/{1}: withdrawing {2} distinct prefix(es) '
                  'from {3}'.format(step.burst, tracker.bursts,
                                    tracker.distinct_withdrawals, accepted))
            reason = issue_churn_command(generators, 'disable')
        elif step.action == ChurnBurstTracker.REANNOUNCE:
            print('churn burst {0}/{1}: withdrawal observed at {2} prefixes, '
                  're-announcing'.format(step.burst, tracker.bursts, accepted))
            reason = issue_churn_command(generators, 'enable')
        elif step.action == ChurnBurstTracker.FAILED:
            reason = step.reason
        if reason or step.action in (ChurnBurstTracker.DONE,
                                     ChurnBurstTracker.FAILED):
            break

    complete = reason is None and tracker.completed_bursts == tracker.bursts
    return recorder.events, {
        'sequence_complete': complete,
        'incomplete_reason': reason,
    }


def churn_phase(args, q, monitor, testers, since_s, converged_count,
                churn_prefixes, churn_bursts, groups):
    """Set up and run the burst sequence, or say why it could not run.

    Returns `((), None)` for a run that asked for no churn, so a document
    produced by every command line that predates this flag is unchanged.

    A sequence that cannot be *driven* -- no generator that can be asked, a
    block the monitor could never see go away -- is reported in the same shape
    as one that stalled rather than raised. By the time this runs the target
    has already converged and that measurement is the thing being preserved;
    losing it to a churn workload that could not start would be the wrong half
    to drop.
    """
    if not churn_prefixes:
        return (), None
    counts = churn_operation_counts(args.neighbor_num, churn_prefixes, groups)
    recorder = ChurnEventRecorder(
        since_s, producer=monitor.name,
        sample_interval_s=MONITOR_POLL_INTERVAL_S,
        requested_bursts=churn_bursts,
        offered_withdrawals=counts['offered_withdrawals'],
        distinct_withdrawals=counts['distinct_withdrawals'])
    generators = [t for t in testers if getattr(t, 'SUPPORTS_CHURN', False)]
    if not generators:
        # Refused at all four entry points for every generator that cannot
        # churn, so this is unreachable from a checked path -- and it is here
        # because the alternative is a sequence that issues nothing, waits
        # CHURN_STALL_SAMPLES, and reports a stuck target.
        return (), {'sequence_complete': False,
                    'incomplete_reason': 'no generator in this run can churn'}
    try:
        tracker = ChurnBurstTracker(churn_bursts, converged_count,
                                    counts['distinct_withdrawals'])
    except ChurnConfigurationError as e:
        # The only rule that cannot be checked before the run: the converged
        # count is not known until the table has been delivered, so a run that
        # accepted fewer prefixes than it offered can reach a block the flag
        # guards passed.
        return (), {'sequence_complete': False, 'incomplete_reason': str(e)}
    return run_churn_bursts(q, monitor.name, recorder, tracker, generators)


def run_policy_reload(q, monitor_name, target, recorder, tracker,
                      reject_asns):
    """Issue the policy change and measure the table settling under it.

    Runs *after* convergence has been confirmed and, like the churn sequence,
    updates none of `output_stats`: the published row describes the initial
    delivery of the table, and folding a reload's peak into `max cpu %` would
    make a reload run's row mean something different from every other row in
    the same CSV while looking identical.

    What it does read from the other producers is the target's own CPU. That
    is the one thing this workload needs that churn does not: the cost of
    re-evaluating a table is mostly CPU, and a reload that finished inside one
    monitor poll would otherwise have no measurement at all beyond "it
    happened". The samples are taken from the target's existing stats thread
    and kept here rather than in the row, so they describe the interval and
    nothing else.

    Returns `(events, evidence)`; the evidence is what the controller knows and
    the event stream cannot show.
    """
    reason = None
    issued = False
    cpu_samples = []
    while True:
        info = q.get()
        # The target's own CPU, and only from inside the measured interval.
        # Everything else -- host samplers, generator polls that have not
        # stopped -- is drained and dropped, for the reason
        # `run_churn_bursts()` drops all of it.
        #
        # Gated on the reload having been issued because this loop is entered
        # one monitor sample before that: a target stats message already
        # sitting in the queue describes the converged table doing nothing, and
        # counting it would pull the reported peak and mean towards a workload
        # that had not started.
        if info.get('who') == target.name and 'cpu' in info:
            if issued:
                cpu_samples.append(float(info['cpu']))
            continue
        if info.get('who') != monitor_name:
            continue
        sample_monotonic_s = monitor_sample_monotonic_s(info)
        state = info['afi_safis'][0]['state']
        accepted = int(state['accepted'] if 'accepted' in state else 0)
        recorder.observe(sample_monotonic_s, accepted)
        step = tracker.update(accepted)

        if step.completed == PolicyReloadTracker.RELOAD_PHASE:
            recorder.note_reload_complete()
            print('policy reload: applied, {0} accepted prefix(es) '
                  'remain'.format(accepted))

        if step.action == PolicyReloadTracker.RELOAD:
            print('policy reload: rejecting {0} peer AS(es) from {1} accepted '
                  'prefix(es), expecting {2}'.format(
                      len(reject_asns), accepted, tracker.expected_accepted))
            # Timed around the exec alone. The daemon's reply is not the daemon
            # having finished -- on BIRD it comes back in milliseconds and the
            # table drains afterwards -- so this is published beside the
            # interval, never as it.
            issued_s = time.monotonic()
            try:
                reason = target.policy_reload(reject_asns)
            except Exception as e:                  # noqa: BLE001
                # A failed exec is a reload nobody performed, and its only
                # other symptom is the count not moving -- which arrives
                # `POLICY_RELOAD_STALL_SAMPLES` later and reads as a stuck
                # target. Named here instead.
                reason = 'the policy reload command failed: {0}'.format(e)
            command_s = time.monotonic() - issued_s
            # The event is dated to the sample above, not to this moment; see
            # `note_reload_started()`.
            recorder.note_reload_started(command_s=command_s)
            issued = True
        elif step.action == PolicyReloadTracker.FAILED:
            reason = step.reason
        if reason or step.action in (PolicyReloadTracker.DONE,
                                     PolicyReloadTracker.FAILED):
            break

    evidence = {
        # Named apart from the derived `complete` that `policy_reload_metrics()`
        # reads off the event stream: one is what the controller drove and the
        # other is what the events show, and `_policy_reload_section()` refuses
        # a caller that lands on a derived name for exactly that reason.
        'reload_complete': reason is None and tracker.complete,
        'incomplete_reason': reason,
        # An interval nobody sampled is not a CPU of zero: the target's stats
        # thread produces one message per Docker stats frame, and a reload that
        # completed inside a single poll can close before any of them arrive.
        # `null` says the interval was too short to sample, which 0.0 would
        # publish as a daemon that did no work.
        'target_cpu_samples': len(cpu_samples),
        'target_cpu_percent_max': max(cpu_samples) if cpu_samples else None,
        'target_cpu_percent_mean': (sum(cpu_samples) / len(cpu_samples)
                                    if cpu_samples else None),
    }
    return recorder.events, evidence


def policy_reload_phase(args, q, monitor, target, since_s, converged_count,
                        blocks, conf):
    """Set up and run the reload, or say why it could not run.

    Returns `((), None)` for a run that asked for none, so a document produced
    by every command line that predates this flag is unchanged.

    A reload that cannot be *driven* is reported in the same shape as one that
    stalled rather than raised, for the reason `churn_phase()` is: by the time
    this runs the target has converged, and that measurement is the thing being
    preserved.
    """
    if not blocks:
        return (), None
    neighbors = list(flatten(list(t.get('neighbors', {}).values())
                             for t in conf['testers']))
    diversity = getattr(args, 'path_diversity', None) or DEFAULT_PATH_DIVERSITY
    mechanism = {
        'mechanism': getattr(target, 'POLICY_RELOAD_MECHANISM', None),
        'session_preserving': getattr(
            target, 'POLICY_RELOAD_SESSION_PRESERVING', None),
    }
    if not getattr(target, 'SUPPORTS_POLICY_RELOAD', False):
        # Refused at every entry point, so unreachable from a checked path --
        # and here because the alternative is a sequence that changes nothing,
        # waits out the stall bound and reports a stuck target.
        return (), dict(mechanism, reload_complete=False,
                        incomplete_reason='this target cannot reload its policy')
    try:
        reject_asns = rejected_peer_asns(neighbors, diversity, blocks)
        counts = policy_reload_counts(converged_count, args.prefix_num, blocks)
        tracker = PolicyReloadTracker(converged_count,
                                      counts['expected_accepted'])
    except PolicyReloadConfigurationError as e:
        # The rules that cannot be checked before the run: the converged count
        # is not known until the table has been delivered, so a run that
        # accepted fewer prefixes than it offered can reach a policy the flag
        # guards passed.
        return (), dict(mechanism, reload_complete=False,
                        incomplete_reason=str(e))
    recorder = PolicyReloadEventRecorder(
        since_s, producer=monitor.name,
        sample_interval_s=MONITOR_POLL_INTERVAL_S,
        counters={'rejected_blocks': blocks,
                  'rejected_prefixes': counts['rejected_prefixes'],
                  'converged_prefixes': converged_count,
                  'expected_accepted': counts['expected_accepted']},
        rejected_peer_asns=reject_asns)
    events, evidence = run_policy_reload(
        q, monitor.name, target, recorder, tracker, reject_asns)
    evidence.update(mechanism)
    return events, evidence


def describe_policy_reload_metrics(reload_section):
    """Report what the reload cost, or why there is no interval to report."""
    if not reload_section:
        return []
    lines = []
    if reload_section.get('reload_complete'):
        lines.append(
            'policy reload: {0} accepted prefix(es) became {1} {2}; the '
            'command itself returned in {3:.3f}s'.format(
                reload_section.get('accepted_before'),
                reload_section.get('accepted_after'),
                churn_interval_phrase(reload_section.get('reload_s'),
                                      reload_section.get(
                                          'reload_resolution_s')),
                reload_section.get('command_s') or 0.0))
        cpu_max = reload_section.get('target_cpu_percent_max')
        if cpu_max is None:
            # Said out loud rather than left absent: an interval too short to
            # sample and an interval in which the target did nothing are
            # different findings, and only the second is about the daemon.
            lines.append(
                'policy reload: no target CPU sample fell inside the '
                'interval, so what re-evaluating the table cost is unmeasured '
                'at this resolution')
        else:
            lines.append(
                'policy reload: target CPU peaked at {0:.2f}% over {1} '
                'sample(s) inside the interval'.format(
                    cpu_max, reload_section.get('target_cpu_samples')))
    else:
        reason = reload_section.get('incomplete_reason') or 'no reason recorded'
        lines.append('policy reload: not completed; {0}'.format(reason))
    return lines


# How many stalled receivers a line names before it stops counting. The line is
# printed, not written into the CSV's MSG column, so this is a readability
# bound rather than the row-shape one `CHURN_FAILURE_NAMES` is.
EXPORT_INCOMPLETE_NAMES = 5


def describe_export_metrics(export, status='converged'):
    """Report what the target's other export sessions got, and when.

    Printed beside the row rather than folded into it, on the rule the churn
    and reload sections follow: `elapsed (s)` is the monitor's convergence and
    must keep meaning that in every row of a CSV, so what a fan-out cost is
    said here and published in the artifact.
    """
    if not export:
        return []
    unmeasured = export.get('unmeasured_reason')
    if unmeasured:
        # Said once here as well as at the moment it was decided: a run whose
        # containers scrolled past hours ago has only this block left.
        return ['export fan-out: {0} receiver(s), not measured -- {1}'.format(
            export.get('receivers'), unmeasured)]
    lines = []
    total = export.get('receivers')
    complete = export.get('receivers_complete')
    required = export.get('required_prefixes')
    incomplete = export.get('incomplete_receivers') or []
    reached = export.get('table_reached_s')
    sessions = export.get('sessions') or {}
    if incomplete:
        # Named individually with what each was last seen holding: a receiver
        # that stalled at 3 prefixes and one that stalled 12 short of the
        # check-point are different findings, and the intervals are all null
        # either way.
        held = []
        for name in incomplete[:EXPORT_INCOMPLETE_NAMES]:
            accepted = (sessions.get(name) or {}).get('accepted_prefixes')
            held.append('{0} (last seen holding {1})'.format(
                name, 'nothing readable' if accepted is None else accepted))
        if len(incomplete) > EXPORT_INCOMPLETE_NAMES:
            held.append('and {0} more'.format(
                len(incomplete) - EXPORT_INCOMPLETE_NAMES))
        # The window is named in the line, because "2 of 3" on its own reads
        # as a broken session and the commonest cause is neither: the run ends
        # at convergence, so a receiver still being served then is reported
        # here rather than waited for. The count each one last held is what
        # separates a session that just missed the window from one that
        # stalled.
        lines.append(
            'export fan-out: {0} of {1} receiver(s) had reached {2} prefix(es) '
            'when the delivery window closed; {3}'.format(
                complete, total, required, '; '.join(held)))
        if status != 'converged':
            # `monitor_reached_required` is false for *every* failed run -- a
            # stuck target, a lost session, a generator that never sent -- so
            # the policy explanation below would name a cause that was never
            # configured, beside a row already marked FAILED with its own
            # reason. The window closed because the run ended, and that is all
            # this can say.
            lines.append(
                'export fan-out: the run did not converge, so the delivery '
                'window closed on a table that was never fully delivered')
        elif export.get('monitor_reached_required') is False:
            # The check-point was out of reach for every session in the run,
            # so an incomplete fan-out is not a finding about the receivers.
            # The commonest cause is a `--filter_test` policy dropping enough
            # of the table that the target never re-advertises the count --
            # which depends on the policy and the workload, so it is read off
            # the monitor here rather than guessed from the flag before the
            # run.
            lines.append(
                'export fan-out: the monitor did not reach that count either, '
                'so the check-point was unreachable for every session in this '
                'run -- an import policy that drops part of the table does '
                'this, and it says nothing about the receivers')
    else:
        spread = export.get('export_spread_s')
        spread_resolution = export.get('export_spread_resolution_s')
        if spread is None:
            spread_text = ''
        elif spread_resolution is not None and spread <= spread_resolution:
            # Served inside one look of each other. That is what a target
            # exporting to them in parallel looks like at this cadence; it is
            # not evidence that it did.
            spread_text = ('; the sessions were served within the {0} '
                           'resolution of each other'.format(
                               duration_text(spread_resolution)))
        else:
            spread_text = ('; {0} between the first and last of '
                           'them'.format(duration_text(spread)))
        lines.append(
            'export fan-out: {0} of {1} receiver(s) reached {2} prefix(es), '
            'the last {3}{4}'.format(
                complete, total, required,
                export_interval_phrase(
                    reached, export.get('table_reached_resolution_s')),
                spread_text))

    delta = export.get('monitor_delta_s')
    resolution = export.get('monitor_delta_resolution_s')
    if delta is None:
        reason = 'a receiver never got the whole table' if incomplete \
            else 'the monitor never reached the required count'
        lines.append(
            'export fan-out: not comparable with the monitor ({0})'.format(
                reason))
    elif resolution is not None and abs(delta) <= resolution:
        # Signed, and read by magnitude: each end could have happened anywhere
        # inside its own look, so a delta this small is not a short lag, it is
        # one this cadence cannot resolve in either direction.
        lines.append(
            'export fan-out: the last receiver and the monitor reached the '
            'table within the {0} resolution of each other'.format(
                duration_text(resolution)))
    elif delta < 0:
        # Ordinary rather than a fault: the monitor is one export session among
        # several and nothing orders them.
        lines.append(
            'export fan-out: the last receiver had the table {0} before '
            'the monitor reached the required count'.format(
                duration_text(-delta)))
    else:
        lines.append(
            'export fan-out: the last receiver had the table {0} after '
            'the monitor reached the required count'.format(
                duration_text(delta)))

    error = export.get('observation_error')
    if error:
        lines.append(
            'export fan-out: the receiver poll was retired mid-run; '
            '{0}'.format(error))
    truncated = export.get('poll_incomplete')
    if truncated:
        # Said apart from the line above, because they are different findings:
        # a rejected round killed the measurement, one that did not come back
        # only truncates it.
        lines.append('export fan-out: {0}'.format(truncated))
    return lines


def duration_text(seconds):
    """A duration as a printed line carries it.

    Tenths of a second were enough while every export interval came from a
    1 s poll. A sink dates its own lines to the millisecond (measurement plan
    7b), and `0.0s` beside a 4 ms resolution reads as an instant; anything
    `.1f` would print as 0.0s is printed in milliseconds instead.
    """
    # Switched on what `.1f` would print, so a value just under the line
    # cannot print as `100.0ms` beside a `0.1s`.
    if abs(seconds) < 0.05:
        return '{0:.1f}ms'.format(seconds * 1000)
    return '{0:.1f}s'.format(seconds)


def export_interval_phrase(seconds, resolution):
    """`churn_interval_phrase()` for an export interval, which a sink can date.

    Churn is measured by the poll alone, so its phrase names a poll; an export
    interval under `--monitor sink` is bounded by a sink's log line, so this
    one names only a resolution, printed through `duration_text()`.
    """
    if seconds is None:
        return '(unmeasured)'
    if resolution is not None and seconds <= resolution:
        return 'within the {0} resolution'.format(duration_text(resolution))
    return 'in {0}'.format(duration_text(seconds))


def churn_interval_phrase(seconds, resolution):
    """One churn interval, or the poll resolution that could not resolve it.

    Both halves of a burst are bounded below by one poll *by construction*: the
    withdrawal is issued just after a sample and the soonest it can be seen is
    the next one. So an interval of exactly one poll is an upper bound and not
    a duration -- the block went away somewhere inside that look -- and
    printing it as `1.0s` would publish the monitor's cadence as the daemon's
    reaction time, on a run where a faster daemon would print the same number.
    That is the rule `print_tester_metrics()` applies to a sub-poll injection,
    reached from the other side.

    The phrase carries its own preposition, since the two readings do not take
    the same one.
    """
    if seconds is None:
        return '(unmeasured)'
    if resolution is not None and seconds <= resolution:
        return 'within the {0:.1f}s poll resolution'.format(resolution)
    return 'in {0:.1f}s'.format(seconds)


def describe_churn_metrics(churn):
    """Report each burst's two intervals, and any burst that did not finish."""
    if not churn:
        return []
    requested = churn.get('requested_bursts')
    lines = []
    for burst in churn.get('bursts') or []:
        position = '{0}'.format(burst['burst']) if requested is None \
            else '{0}/{1}'.format(burst['burst'], requested)
        if not burst['complete']:
            # The withdrawal may still have been measured -- a burst can stall
            # in its reannouncement -- so it is reported rather than dropped.
            lines.append(
                'churn burst {0}: withdrawal {1}, not completed'.format(
                    position,
                    churn_interval_phrase(burst['withdraw_s'],
                                          burst['withdraw_resolution_s'])))
            continue
        lines.append(
            'churn burst {0}: withdrew {1} distinct prefix(es) {2}, '
            're-announced {3}'.format(
                position, churn.get('distinct_withdrawals'),
                churn_interval_phrase(burst['withdraw_s'],
                                      burst['withdraw_resolution_s']),
                churn_interval_phrase(burst['reannounce_s'],
                                      burst['reannounce_resolution_s'])))
    if churn.get('sequence_complete') is False:
        # Said whether or not a burst line above already looks wrong: the run
        # is published as converged -- it did converge -- so this is the only
        # place the printed output says the second workload did not run.
        reason = churn.get('incomplete_reason') or 'no reason recorded'
        if requested is None:
            # No burst ever started, so the event stream carries no count and
            # this section is evidence alone. Reading the count anyway prints
            # `0 of None burst(s)`.
            lines.append('churn: no burst was issued; {0}'.format(reason))
        else:
            lines.append('churn: {0} of {1} burst(s) completed; {2}'.format(
                churn.get('completed_bursts'), requested, reason))
    return lines


def print_tester_metrics(events, producers):
    '''Report each generator's own injection interval, or why there is none.

    Deliberately printed beside the legacy `testers (s)` column rather than
    instead of it: that column is elapsed minus time-to-first-prefix, which is
    a property of the target and monitor, and the two must not be read as
    versions of the same measurement.
    '''
    for producer in sorted(producers):
        measured = tester_metrics(events, producer)
        offered = measured['offered_prefixes']
        startup = measured['tester_startup_s']
        startup_text = 'unmeasured' if startup is None else f"{startup:.1f}s"
        if measured['injection_s'] is None:
            print(f"{producer}: ready after {startup_text}, injection unmeasured "
                  f"(no observed completion for every session)")
            continue
        # The generator's own measurement of its send, where it makes one. It
        # is named beside every polled interval rather than folded into one,
        # because it is not the same measurement: a different clock, and the
        # generator's own definition of sending. On an MRT walk that finishes
        # in a millisecond it is the only number either side can offer.
        reported = measured['reported_injection_s']
        own = '' if reported is None \
            else f"; the generator measured its own send at {reported:.6f}s"
        covered = measured['offered_in_interval']
        if offered is None:
            # A generator that reported its own completion on a poll whose
            # counters were not legible. The interval is real; how much crossed
            # it is unknown, and it is unknown for a different reason than the
            # counter reset below.
            print(f"{producer}: ready after {startup_text}, completed in "
                  f"{measured['injection_s']:.1f}s, offered count unavailable "
                  f"(no readable count at completion){own}")
            continue
        if covered is None:
            # The counter went backwards: BIRD clears a protocol's route-change
            # stats when it restarts, so a session that flapped reports fewer
            # offered prefixes at completion than at the first update. The
            # interval is real but nothing can be said about what crossed it --
            # and calling that 'shorter than one poll' would describe a long
            # injection as an instant one.
            print(f"{producer}: ready after {startup_text}, offered {offered} "
                  f"prefixes over {measured['injection_s']:.1f}s, rate "
                  f"unavailable (the generator's counter was reset mid-run){own}")
            continue
        rate = measured['offered_rate_pps']
        if rate is None and not measured['injection_s']:
            # There was no interval to divide by: the whole table was already
            # offered when the instrument first looked, so first update and
            # completion landed on the same poll. That is not an instant
            # injection, it is one this poll cadence cannot resolve, and it
            # must not read as a duration. Name the resolution the loop
            # actually achieved rather than the cadence it was asked for --
            # the read costs time before the wait, so 'one poll' is wider than
            # the interval, and understating it overstates what is known.
            resolution = measured['injection_resolution_s']
            bound = 'one poll' if resolution is None \
                else f"the {resolution:.1f}s poll resolution"
            print(f"{producer}: ready after {startup_text}, offered {offered} "
                  f"prefixes, injection shorter than {bound}{own}")
            continue
        if rate is None:
            # There is an interval, and none of the table crossed it: the
            # count was already final at the first poll that could read it and
            # the generator said it was done at a later one. A generator that
            # delivered everything must not be published at 0 prefixes/s.
            print(f"{producer}: ready after {startup_text}, offered {offered} "
                  f"prefixes, none of them inside the measured "
                  f"{measured['injection_s']:.1f}s (the table was offered "
                  f"before the first poll){own}")
            continue
        # The rate covers only the part of the table that arrived inside the
        # measured interval; printing that share keeps a tail slope from being
        # read as the generator's send rate.
        print(f"{producer}: ready after {startup_text}, offered {offered} "
              f"prefixes, {covered} of them in the measured "
              f"{measured['injection_s']:.1f}s ({rate:.0f} prefixes/s){own}")
    if len(producers) > 1:
        print_tester_fleet_metrics(events, producers)
    if producers:
        print_post_injection_tail(events, producers)


def print_post_injection_tail(events, producers):
    '''Report what the run spent after the whole workload had been offered.

    Printed once for the run rather than once per generator, and taken from
    the fleet, because the tail only starts when the *last* generator has
    finished: a per-generator tail on a ten-injector run is nine numbers that
    include waiting for another injector.

    Said in words rather than published as a bare signed number, because the
    two ends of it come from two 1s poll loops. A tail no larger than that
    resolution is not a short tail -- each end could have happened anywhere
    inside its own look, so the interval is not distinguishable from zero --
    and a negative one is not a fault, it is the ordinary shape of a run whose
    check-point was reached while the generators were still finishing.
    '''
    fleet = tester_fleet_metrics(events, producers)
    tail = fleet['post_injection_tail_s']
    resolution = fleet['post_injection_tail_resolution_s']
    if tail is None:
        # Named for what `incomplete_testers` actually means -- a generator
        # with no *bounded, completed* injection, which is a missing first
        # update as well as a missing completion. Saying "no completion" for
        # a generator that reported one and was never seen to offer anything
        # would name the wrong end.
        reason = 'a generator has no completed injection' \
            if fleet['incomplete_testers'] \
            else 'the monitor never reached the required count'
        print(f"post-injection tail unmeasured ({reason})")
    elif resolution is not None and abs(tail) <= resolution:
        print(f"post-injection tail not resolved at the {resolution:.1f}s poll "
              f"resolution (the last generator finished and the monitor "
              f"reached the required count within one look of each other)")
    elif tail < 0:
        print(f"post-injection tail: none, the monitor reached the required "
              f"count {-tail:.1f}s before the last generator finished "
              f"(injection and convergence overlapped)")
    else:
        print(f"post-injection tail: {tail:.1f}s from the last generator "
              f"finishing to the required count")


def print_tester_fleet_metrics(events, producers):
    '''Report whether the whole generator fleet offered the workload.

    A ten-injector MRT run prints ten lines above this one, and the fact that
    matters for the run is whether *every* one of them finished. Reading that
    off ten lines means noticing the single one that says `injection
    unmeasured`, which is the line a reader skims. This says it once, and names
    the generators that did not finish rather than reporting a fleet interval
    the ones that did could supply.
    '''
    fleet = tester_fleet_metrics(events, producers)
    count = fleet['testers']
    startup = fleet['tester_startup_s']
    startup_text = 'unmeasured' if startup is None else f"{startup:.1f}s"
    missing = fleet['incomplete_testers']
    if missing:
        named = ', '.join(missing[:4])
        if len(missing) > 4:
            named += f", and {len(missing) - 4} more"
        print(f"all {count} generators: {fleet['testers_complete']} reported "
              f"completion, last ready after {startup_text}, fleet injection "
              f"unmeasured (no completion from {named})")
        return
    # The longest of the generators' own measurements, not their sum: they send
    # at the same time, so adding them totals intervals that overlapped.
    reported = fleet['reported_injection_s']
    own = '' if reported is None \
        else (f"; the slowest generator measured its own send at "
              f"{reported:.6f}s")
    offered = fleet['offered_prefixes']
    covered = fleet['offered_in_interval']
    rate = fleet['offered_rate_pps']
    # One span from the earliest first update to the slowest completion, for
    # the same reason -- not a sum of the generators' intervals.
    injection = fleet['injection_s']
    if offered is None:
        print(f"all {count} generators: last ready after {startup_text}, all "
              f"complete over {injection:.1f}s, offered count unavailable (a "
              f"generator had no readable count at completion){own}")
        return
    if covered is None:
        print(f"all {count} generators: last ready after {startup_text}, "
              f"offered {offered} prefixes over {injection:.1f}s, rate "
              f"unavailable (a generator's counter was reset mid-run){own}")
        return
    if rate is None and not injection:
        resolution = fleet['injection_resolution_s']
        bound = 'one poll' if resolution is None \
            else f"the {resolution:.1f}s poll resolution"
        print(f"all {count} generators: last ready after {startup_text}, "
              f"offered {offered} prefixes, fleet injection shorter than "
              f"{bound}{own}")
        return
    if rate is None:
        # The MRT shape: every injector's walk finished before its own first
        # poll, and the span only records that they completed at different
        # polls. It is an interval nothing was measured crossing, which is not
        # the same as a slow fleet -- and 0 prefixes/s would say it was one.
        print(f"all {count} generators: last ready after {startup_text}, "
              f"offered {offered} prefixes, none of them inside the "
              f"{injection:.1f}s between the first and last completion (each "
              f"generator finished before it was first looked at){own}")
        return
    print(f"all {count} generators: last ready after {startup_text}, offered "
          f"{offered} prefixes, {covered} of them in the measured "
          f"{injection:.1f}s ({rate:.0f} prefixes/s){own}")


def print_final_stats(args, target_version, stats):
    
    print(f"{args.target}: {target_version}")
    print(f"Max cpu: {stats['max_cpu']:4.2f}, max mem: {mem_human(stats['max_mem'])}")
    print(f"Min %idle {stats['min_idle']}, Min mem free {mem_human(stats['min_free'])}")
    print(f"Time since first received prefix: {stats['elapsed'].seconds - stats['first_received_time'].seconds}")

    print(f"total time: {stats['total_time']:.2f}s")
    print(f"elasped time: {stats['elapsed'].seconds}s")
    print(f"tester errors: {stats['tester_errors']}")
    print(f"tester timeouts: {stats['tester_timeouts']}")
    print()

def row_failed(row):
    """Whether a stats row is marked failed, read by the header's column name."""
    index = [f.strip() for f in stats_header().split(',')].index('failed')
    return bool(row) and len(row) > index and row[index] == 'FAILED'

def bench_command(args):
    # `bench` from the command line. A run the engine marks FAILED returned
    # normally, so the process exited 0 and no script could stop on it: the
    # 2026-10 validation's A/B loops ran on past two failed runs. Exit 1
    # instead, apart from 143 (a requested stop). `batch` calls bench() itself
    # and records a failed cell as a result, so it is unaffected.
    if row_failed(bench(args)):
        sys.exit(1)

def stats_header():
    # NOTE: must stay in sync with the row built by create_output_stats();
    # tests/test_stats_contract.py enforces that they are the same length.
    #
    # The provenance columns are appended at the END on purpose:
    # create_batch_graphs() indexes this row positionally, so inserting a column
    # anywhere earlier silently shifts every graph and every existing CSV.
    return("name, target, version, peers, prefixes per peer, required, received, monitor (s), elapsed (s), prefix received (s), testers (s), total time, max cpu %, max mem (GB), min idle%, min free mem (GB), flags, date, cores, Mem (GB), tester errors, tester timeouts, failed, MSG, filters, max foreign cpu %, policy rules, policy match, policy hit, policy bytes, target image, tester version, monitor version")


def row_message(value):
    '''A free-text cell the CSV can carry, or an empty one.

    Rows are `','.join()`ed with no quoting, so a comma in a message is extra
    fields: every column after `MSG` -- `filters`, `max foreign cpu %` and all
    three provenance columns -- shifts for every reader of that row, and
    `summary.py` scores it `unreadable`. `Container.version_string()` already
    rewrites commas for exactly this reason and this is the same rule; it
    matters here because a churn failure quotes birdc's own reply, and the two
    replies a run can produce -- `syntax error, unexpected CF_SYM_UNDEFINED,
    expecting CF_SYM_KNOWN` and the repr of an exec exception -- both contain
    commas. Newlines are folded for the same reason.
    '''
    if not value:
        return ''
    return ' '.join(str(value).replace(',', ';').split())


def row_gb(value):
    '''Bytes as the CSV's GB column carries them.

    One function because `unsampled_row_values()` has to produce exactly what
    an unsampled `min_free` looks like in the row, and a second copy of the
    formatting would drift from this one without anything failing.
    '''
    return float(format(value / 1024 / 1024 / 1024, ".3f"))


def unsampled_row_values():
    '''Row values that mean "never sampled" rather than a measurement.

    `min_free` starts above every real value so the first sample can only
    lower it, so an untouched sentinel reaches the row as a machine with
    ~931,322 GB free. `host_evidence()` maps it back to None for the findings
    for this reason, and a summary needs the same: a cell where one pass of
    three lost its memory sampler -- `free` raising kills that thread while the
    run goes on -- would otherwise publish a mean of ~310,474 GB and a
    coefficient of variation of 173% on a 64 GB box, which reads as a finding
    about the daemon.

    `max_mem` is the same shape of sentinel reached the other way round: it
    starts at 0 so the first sample can only raise it, and the target's
    sampler is as easy to lose -- `Container.stats()` has no `try` around its
    `dckr.stats` walk, and its `mem` comes from a `.get('usage', 0)` that can
    return 0 with the thread still alive. A 3-pass cell reading 1.0, 0.0, 1.0
    publishes a coefficient of variation of 87% invented by a dead sampler,
    right beside the `min free mem (GB)` this function was added for -- so the
    document would report the memory numbers disagreeing wildly while
    declining to publish the other memory number. A peak under 0.5 MB is not
    something a daemon holding a BGP table can produce, so 0.0 is
    distinguishable here.

    `min_idle` and `max_cpu` are deliberately not here: `min_idle`'s sentinel
    is 100 and `max_cpu`'s rounds to 0 from any peak under 0.5%, both of which
    are values a real run can report, and for `min_idle` an idle host and an
    unsampled one are the same finding anyway.
    '''
    return {'min free mem (GB)': row_gb(UNSAMPLED_MIN_FREE),
            'max mem (GB)': row_gb(0)}


def create_output_stats(args, target_version, stats, fail=False, provenance=None):
    e = stats['elapsed'].seconds
    f = stats['first_received_time'].seconds
    d = datetime.date.today().strftime("%Y-%m-%d")
    out = [run_name(args), args.target, target_version, str(args.neighbor_num), str(args.prefix_num)]
    out.extend([stats['required'], stats['recved']])
    # Compatibility only: this is the interval after the first monitor-visible
    # prefix, not tester runtime or tester completion. Keep the historical
    # formula until a separately named lifecycle metric is appended.
    legacy_post_first_prefix = e - f
    out.extend([stats['monitor_wait_time'], e, f, legacy_post_first_prefix,
                float(format(stats['total_time'], ".2f"))])
    out.extend([round(stats['max_cpu']), row_gb(stats['max_mem'])])
    out.extend ([round(stats['min_idle']), row_gb(stats['min_free'])])
    # `flags` stays for the stats contract; it held `-s`, which is now refused.
    out.extend(['', d, str(stats['cores']), mem_human(stats['memory'])])
    out.extend([stats['tester_errors'],stats['tester_timeouts']])
    out.extend(['FAILED']) if fail else out.extend([''])
    out.extend([row_message(stats.get('fail_msg'))])
    out.extend([args.filter_test]) if 'filter_test' in args  and args.filter_test else out.extend([''])
    # Worst competition seen from outside the benchmark, as a percentage of one
    # core. Anything much above 0 means this row's timings cannot be compared
    # with rows measured on an idle machine -- min_idle alone cannot say that,
    # because bgperf's own load moves it too. Placed before the provenance
    # columns so those stay last, which test_provenance.py requires.
    out.extend([round(stats.get('max_foreign_cpu', 0))])
    # The generated import policy (policy phase 1): its three dimensions, so a
    # policy row and its attributes-only baseline are told apart in the CSV,
    # and the bytes of the daemon's own rendering, which differ between daemons
    # for one policy -- what each had to parse, not how much evaluating it
    # costs. A run with no policy reads 0 and blanks. Before the provenance
    # columns, which stay last.
    out.extend(policy_row_values(args, stats.get('policy_size')))
    # Which builds produced this row. The target's own version already sits in
    # the 'version' column; these say which image it came from and which builds
    # generated and measured the load.
    p = provenance or {}
    testers = p.get('testers') or []
    out.extend([(p.get('target') or {}).get('image', ''),
                '; '.join(sorted({t.get('version', '') for t in testers})),
                (p.get('monitor') or {}).get('version', '')])
    return out


DEFAULT_RESULTS_DIR = 'results'


def results_path(results_dir, filename):
    '''Resolve an output filename into results_dir, creating the directory if needed.

    Graphs and CSVs used to be written to the working directory, which meant they
    piled up in the repo root. Everything generated now goes under results_dir.
    '''
    directory = Path(results_dir or DEFAULT_RESULTS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / filename)


def create_ts_graph(bench_stats, stat_index=1, filename='ts.png', ylabel='%cpu', diviser=1,
                    results_dir=DEFAULT_RESULTS_DIR):
    plt.figure()
    #bench_stats.pop(0)
    data = np.array(bench_stats)
    plt.plot(data[:,0], data[:,stat_index]/diviser)
    
    #don't want to see 0 element of data, not an accurate measure of what's happening
    #plt.xlim([1, len(data)])
    plt.ylabel(ylabel)
    plt.xlabel('elapsed seconds')
    plt.show()
    plt.savefig(results_path(results_dir, filename))
    # Close and nothing after it: a plt.cla()/plt.clf() here used to open a
    # fresh, empty figure for each graph, which nothing ever closed.
    plt.close()


def create_bench_graphs(bench_stats, prefix='ts_data', results_dir=DEFAULT_RESULTS_DIR):
    for stat_index, suffix, ylabel, diviser in [
        (1, 'cpu', '%cpu', 1),
        (2, 'mem_used', 'GB', 1024*1024*1024),
        (3, 'mon_received', 'prefixes', 1),
        (4, 'neighbors', 'neighbors', 1),
        (5, 'machine_idle', '%', 1),
        (6, 'free_mem', 'GB', 1024*1024*1024),
    ]:
        create_ts_graph(bench_stats, stat_index=stat_index, filename=f"{prefix}_{suffix}.png",
                        ylabel=ylabel, diviser=diviser, results_dir=results_dir)

def create_graph(stats, test_name='total time', stat_index=8, test_file='total_time.png', ylabel='seconds',
                 results_dir=DEFAULT_RESULTS_DIR):
    labels = {}
    data = defaultdict(list)

    try:
        for stat in stats:
            labels[stat[0]] = True
            key = f"{stat[3]}n_{stat[4]}p"

            if stat[24]:
                 key =f"{key}_{stat[24]}"
            # The import policy's point, its own group: a batch iterates it
            # beside one target, so without it a test's policy cells share a
            # name and a group, and the bars outnumber the ticks.
            # `policy rules`, `policy match` and `policy hit`.
            if len(stat) > 28 and str(stat[26]) not in ('', '0'):
                key = f"{key}_po{stat[26]}_{stat[27]}_{stat[28]}"

            if len(stat) > 23 and stat[22] == 'FAILED':# this means that it failed for some reason
                data[key].append(0)
            else:
                data[key].append(float(stat[stat_index]))
    except IndexError as e:
        print(e)
        print(f"stat line failed: {stat}")
        print(f"stat_index {stat_index}")
        exit(-1)

    x = np.arange(len(labels))
  
    bars = len(data)
    width = 0.7 / bars
    plt.figure()
    for i, d in enumerate(data):
        plt.bar(x -0.2+i*width, data[d], width=width, label=d)

    plt.ylabel(ylabel)
    #plt.xlabel('neighbors_prefixes')
    plt.title(test_name)
    plt.xticks(x,labels.keys())
    plt.legend()

    plt.show()
    plt.savefig(results_path(results_dir, test_file))
    # Every batch draws one of these per graph per test; left open, pyplot
    # kept them all and warned past twenty.
    plt.close()

def batch_repetitions(test):
    '''How many times a test asks for its whole matrix to be run.

    Checked here rather than where it is used, because `batch()` validates the
    whole config before starting the first container: a `repetitions: 0` typo
    that ran nothing, or a `repetitions: "3"` that ran once, would otherwise be
    discovered hours in or not at all.
    '''
    value = test.get('repetitions', 1)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        sys.exit("test '{0}': repetitions must be a positive integer, got {1!r}".format(
            test.get('name'), value))
    return value


# Everything `batch()` needs from a test before it can expand or run it.
BATCH_TEST_KEYS = ('name', 'neighbors', 'prefixes', 'filter_test', 'targets')

# ... and everything else it will read. A key outside both is a typo, and the
# ones that matter here fail silently: `seeds: 7` under `order: shuffle` draws
# a fresh permutation on every invocation while looking pinned, and
# `repetitions` misspelt runs one pass of a matrix someone asked three of.
BATCH_TEST_OPTIONAL_KEYS = ('repetitions', 'order', 'seed', 'prefix_scope',
                            'path_diversity', 'receivers', 'churn_prefixes',
                            'churn_bursts', 'policy_reload_blocks', 'pin',
                            'monitor', 'prefix_length', 'tester_attributes',
                            'policy_rules', 'policy_match', 'policy_hit')


# Keys that mean something on a *test* and nothing on a target. There is no
# allowlist of target keys -- `batch()` reads a fixed field list and ignores
# the rest, and enumerating every valid one here would reject configs this
# change has no business rejecting -- but the reverse check is cheap and
# catches the mistake that actually happens. Every other knob an operator sets
# is a target key (`threads`, `tester_type`, `mrt_file`, `image`, `version`),
# so a test key written one level too deep is the natural slip, and each of
# these fails silently and expensively: `prefix_scope: total` under a target is
# ignored, and that target runs `neighbors x prefixes` routes -- 5,000,000
# instead of 100,000 at 50 peers -- converges, and writes rows and bars that
# read as a peer sweep.
BATCH_TEST_ONLY_KEYS = ('prefix_scope', 'repetitions', 'order', 'seed',
                        'neighbors', 'prefixes', 'filter_test',
                        'path_diversity', 'receivers', 'churn_prefixes',
                        'churn_bursts', 'policy_reload_blocks', 'pin',
                        'monitor', 'prefix_length', 'tester_attributes',
                        'policy_rules', 'policy_match', 'policy_hit')

# Target keys whose absence means something other than `None`. `batch()`
# otherwise gives every unset field `None`, and `gen_conf()` routes anything
# that is not `exa` or `bird` down the MRT branch, where a missing `mrt_file`
# is a bare `exit(1)` -- so a target that simply omitted `tester_type` passed
# every up-front check and then killed the whole batch part way through, which
# is the multi-hour failure those checks exist to prevent. The value is the
# CLI's own default for `-g`, so the two paths agree about what an unstated
# generator is.
#
# `filter_type` is here for the same reason and was found missing one round
# later: `batch()` handed `bench()` `None`, `gen_conf()` writes
# `'filter': {args.filter_type: assignment}`, and every target's config writer
# looks for the literal key `'in'` -- so a batch target with policy counts and
# no `filter_type` produced `filter: {null: [p2]}`, ran unfiltered, and
# reported as a filtered run.
BATCH_FIELD_DEFAULTS = {'tester_type': 'bird', 'filter_type': 'in'}


def mrt_keys_without_an_mrt_generator(tester_type, mrt_file=None,
                                      mrt_injector=None):
    """MRT intent stated on a run whose generator synthesises prefixes.

    One function because all four entry points have to refuse the same thing
    and the failure is silent on every one of them: `gen_conf()` takes the
    synthetic branch, never opens the file, and sets the monitor check-point to
    `n * p` rather than `p`, so the run converges and writes a row and
    artifacts with nothing recording that the table was never played back.
    """
    if tester_type not in SYNTHETIC_TESTER_TYPES:
        return []
    return [name for name, value in (('mrt_injector', mrt_injector),
                                     ('mrt_file', mrt_file)) if value]


def batch_target_defaults(target):
    """The defaults that apply to this target -- none, for a scenario target.

    `bench -f` reads the workload from the file, so a default here is not a
    fallback but an assertion about a run bgperf2 did not configure. And
    `tester_type` is not inert on that path even though the generator is:
    `write_provenance()` records it as `run.tester_type`, `collect_provenance()`
    labels the tester role with it, and `bench_output_prefix()` puts it in the
    stem. Defaulting it wrote `"tester_type": "bird"` into the versions
    manifest of a run that played back an MRT file, and named its artifacts
    `bird_bird_...`. Provenance never guesses; absent is the honest value.
    """
    return {} if target.get('file') else BATCH_FIELD_DEFAULTS


def batch_target_field(target, field):
    """What `batch()` will put on the synthesized args for this field.

    Read rather than written into the target: the target dict *is* part of the
    cell identity (`expand_batch_cells()` stores it, and the cell id is what
    `--resume` matches on), so filling a default into it renames every
    completed cell of every in-flight batch. An explicitly empty value has to
    read as absent here all the same, or this scan sees `None` where `batch()`
    will see the default and the two disagree about what generator a run uses.
    """
    value = target.get(field)
    return batch_target_defaults(target).get(field) if value is None else value


def batch_local_address_prefix(target):
    '''The peering subnet a batch target's cells run on.

    One reading for `batch_cell_args()` and the capacity check before it, so
    the subnet the walk was checked against is the one the run excludes.
    '''
    return (target['local_address_prefix'] if 'local_address_prefix' in target
            else '10.10.0.0/16')


def check_batch_prefix_length(test, scenarios, scope, diversity):
    '''`bench()`'s prefix-length refusals, reached before the first cell.

    `batch()` synthesizes the args, so a refusal left to `bench()` would end
    the matrix at whichever cell first reached it. Every target's generator
    and peering subnet and every (peers, prefixes) combination on the axes is
    checked, for the reason the scope is: a capacity that holds for the first
    entry and not the last is hours lost.
    '''
    # As `bench()`: a scenario file lays out its own addresses.
    for t in test['targets']:
        if t.get('file'):
            continue
        # A key written with no value is refused, not read as the default:
        # `batch_cell_args()` would pass the None on and `gen_conf()` would
        # fail at this target's first cell, after earlier cells had run.
        if 'local_address_prefix' in t and t['local_address_prefix'] is None:
            sys.exit("test '{0}': local_address_prefix is set with no value; "
                     'give a prefix such as 10.10.0.0/16, or remove the key '
                     'for that default'.format(test['name']))
        try:
            check_local_address_prefix(
                batch_local_address_prefix(t),
                (batch_target_field(t, 'target_local_address'),
                 batch_target_field(t, 'monitor_local_address')),
                LOCAL_ADDRESS_KEYS)
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))
    length = test.get('prefix_length')
    if length in (None, DEFAULT_PREFIX_LENGTH):
        try:
            resolve_prefix_length(length)
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))
        return
    if scenarios:
        sys.exit(
            "test '{0}': prefix_length has nothing to shorten for {1}, which "
            "name a scenario file: the file states each neighbour's prefixes "
            'itself'.format(test['name'], ', '.join(scenarios)))
    repeats = [t.get('label') or t['name'] for t in test['targets']
               if t.get('repeat')]
    if repeats:
        sys.exit(
            "test '{0}': prefix_length cannot be used with repeat on {1}: "
            'repeat reuses the generator containers as they are, so they keep '
            'announcing the prefixes they were started with'.format(
                test['name'], ', '.join(repeats)))
    # `'None'` is how a filter axis spells no filter.
    filters = sorted({None if f in (None, 'None') else f
                      for f in test['filter_test']}, key=str)
    for t, filter_test in product(test['targets'], filters):
        for neighbors in test['neighbors']:
            for prefixes in test['prefixes']:
                try:
                    per_peer = resolve_prefix_scope(
                        scope, neighbors, prefixes,
                        batch_target_field(t, 'tester_type'))
                    resolve_prefix_length(
                        length, batch_target_field(t, 'tester_type'),
                        path_diversity_groups(
                            neighbors, diversity or DEFAULT_PATH_DIVERSITY)
                        * per_peer,
                        batch_local_address_prefix(t),
                        t.get('prefix_list_num', 0), filter_test,
                        (batch_target_field(t, 'target_local_address'),
                         batch_target_field(t, 'monitor_local_address')))
                except ValueError as e:
                    sys.exit("test '{0}': {1}".format(test['name'], e))


# The import policy's matrix keys (policy phase 1). Each is a list, an
# axis like `neighbors`, and `policy_rules: 0` is the in-matrix baseline.
BATCH_POLICY_KEYS = ('policy_rules', 'policy_match', 'policy_hit')

# A test without a policy: one point, the cell every older batch has.
NO_POLICY_POINT = (DEFAULT_POLICY_RULES, None, None)


def batch_policy_points(test):
    '''The `(rules, match, hit)` points a test's cells run, in written order.

    `[NO_POLICY_POINT]` for a test naming none of the keys. Otherwise all three
    are required, as on the command line, where neither the match type nor
    the hit position has a default; `policy_rules` must hold a positive count,
    since a matrix of baselines measures no policy. A `0` is **one** point,
    not one per match type and hit position: the baseline has neither, and
    repeating it would be the same cell under several names.

    Shapes and repeats only; whether a point can run on a target is
    `check_batch_policy()`'s.
    '''
    named = [key for key in BATCH_POLICY_KEYS if key in test]
    if not named:
        return [NO_POLICY_POINT]
    name = test.get('name', '<unnamed>')
    missing = [key for key in BATCH_POLICY_KEYS if key not in test]
    if missing:
        sys.exit("test '{0}': {1} {2} without {3}: an import policy needs "
                 'all three, and neither the match type nor the hit position '
                 'has a default'.format(
                     name, ', '.join(named),
                     'is set' if len(named) == 1 else 'are set',
                     ', '.join(missing)))
    for key in BATCH_POLICY_KEYS:
        values = test[key]
        if not isinstance(values, list) or not values:
            sys.exit("test '{0}': {1} must be a non-empty list, got "
                     '{2!r}'.format(name, key, values))
        repeated = sorted({repr(v) for v in values
                           if sum(1 for w in values if repr(w) == repr(v)) > 1})
        if repeated:
            sys.exit("test '{0}': {1} repeats {2}; a matrix axis lists each "
                     'value once, and `repetitions:` is what measures a cell '
                     'more than once'.format(name, key, ', '.join(repeated)))
    rules = test['policy_rules']
    bad = [v for v in rules if isinstance(v, bool) or not isinstance(v, int)
           or v < 0]
    if bad:
        sys.exit("test '{0}': policy_rules must be whole numbers, 0 for the "
                 'baseline, got {1}'.format(name,
                                            ', '.join(repr(v) for v in bad)))
    if not any(rules):
        sys.exit("test '{0}': policy_rules holds only the baseline 0, so no "
                 'cell would run a policy; leave the three policy keys out '
                 'for a test without one'.format(name))
    points = []
    for count in rules:
        if not count:
            points.append(NO_POLICY_POINT)
            continue
        for match in test['policy_match']:
            for hit in test['policy_hit']:
                points.append((count, match, hit))
    return points


def check_batch_policy(test, scenarios, repeated, filters, scope, diversity,
                       churn_prefixes, reload_blocks):
    '''`bench()`'s import-policy refusals, reached before the first cell.

    Every target, filter, fleet and policy point on the axes, for the reason
    the churn check covers the whole grid: a match type one target renders and
    the next does not is easy to write, and finding that out at cell three is
    hours lost. The `0` baseline is an attributes-only cell, so its refusals
    are the attributes' and are checked beside it.
    '''
    points = batch_policy_points(test)
    if points == [NO_POLICY_POINT]:
        return
    name = test['name']
    if test.get('tester_attributes') is False:
        sys.exit("test '{0}': tester_attributes is false, but a policy test "
                 'runs every cell with them: the policy matches their '
                 'attributes, and the 0 baseline is the attributes-only '
                 'run'.format(name))
    if scenarios:
        sys.exit("test '{0}': an import policy has nothing to apply to {1}, "
                 'which name a scenario file: its checkpoints and count guard '
                 'come from the matrix, and a file states its own'.format(
                     name, ', '.join(scenarios)))
    if repeated:
        sys.exit("test '{0}': an import policy cannot be used with repeat, "
                 'which {1} {2} set: repeat reuses the generator containers '
                 'as they are, so they keep the attributes they were started '
                 'with'.format(name, ', '.join(repeated),
                               'has' if len(repeated) == 1 else 'have'))
    receivers = test.get('receivers')
    for target, filter_test, neighbors, prefixes, (rules, match, hit) in product(
            test['targets'], filters, test['neighbors'], test['prefixes'],
            points):
        try:
            per_peer = resolve_prefix_scope(scope, neighbors, prefixes)
            if rules:
                _resolve_import_policy(
                    rules, match, hit, target['name'],
                    target_policy_matches(target['name']),
                    batch_target_field(target, 'tester_type'), diversity,
                    churn_prefixes, filter_test, reload_blocks, receivers,
                    scenario_filter_flags(target), neighbors, per_peer,
                    target.get('target_config_file'))
            else:
                try:
                    _resolve_tester_attributes(
                        True, batch_target_field(target, 'tester_type'),
                        diversity, churn_prefixes, filter_test, reload_blocks,
                        neighbors, per_peer, scenario_filter_flags(target))
                except ValueError as e:
                    # Named as the baseline: the config sets no
                    # `tester_attributes`, and the refusal names that flag.
                    raise ValueError('the policy_rules 0 baseline is an '
                                     'attributes-only cell, and {0}'.format(
                                         e)) from e
        except ValueError as e:
            sys.exit("test '{0}': target {1!r}: {2}".format(
                name, target.get('label') or target['name'], e))


def batch_test_runs_policy(test):
    '''Whether a (checked) test names the import policy's matrix keys.'''
    return any(key in test for key in BATCH_POLICY_KEYS)


def check_batch_tester_attributes(test, scenarios, repeated, filters, scope,
                                  diversity, churn_prefixes, reload_blocks):
    '''`bench()`'s `--tester-attributes` refusals, reached before the first cell.

    Every target, filter and fleet on the axes, for the reason the churn check
    covers the whole grid; `-f` and `repeat` are refused here rather than at
    the cell, where the refusal would come after a teardown.
    '''
    enabled = test.get('tester_attributes')
    # The value first, so a bad one is named as bad rather than as whichever
    # rule below it would trip.
    try:
        enabled = _resolve_tester_attributes(enabled)
    except ValueError as e:
        sys.exit("test '{0}': {1}".format(test['name'], e))
    if not enabled:
        return
    if scenarios:
        sys.exit("test '{0}': tester_attributes has nothing to attach for "
                 "{1}, which name a scenario file: the file states each "
                 "neighbour's routes itself".format(
                     test['name'], ', '.join(scenarios)))
    if repeated:
        sys.exit("test '{0}': tester_attributes cannot be used with repeat, "
                 'which {1} {2} set: repeat reuses the generator containers '
                 'as they are, so they keep the attributes they were started '
                 'with'.format(test['name'], ', '.join(repeated),
                               'has' if len(repeated) == 1 else 'have'))
    for target, filter_test, neighbors, prefixes in product(
            test['targets'], filters, test['neighbors'], test['prefixes']):
        try:
            _resolve_tester_attributes(
                enabled, batch_target_field(target, 'tester_type'),
                diversity, churn_prefixes, filter_test, reload_blocks,
                neighbors, resolve_prefix_scope(scope, neighbors, prefixes),
                scenario_filter_flags(target))
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))


def check_batch_test(test):
    '''Reject a test that cannot be expanded, before any container starts.

    Same reason as `batch_repetitions()`, and it was the gap next to it:
    expansion would otherwise die on a bare `KeyError: 'filter_test'` -- which
    is exactly what `benchmarks/big-tests.yaml` did -- so a mistyped or omitted
    axis took the whole batch down with a traceback naming neither the test nor
    the key. An axis is required rather than defaulted, because a typo that
    quietly ran the matrix unfiltered is the failure this is here to prevent.
    '''
    missing = [key for key in BATCH_TEST_KEYS if key not in test]
    if missing:
        sys.exit("test '{0}': missing required {1}: {2}".format(
            test.get('name', '<unnamed>'),
            'key' if len(missing) == 1 else 'keys', ', '.join(missing)))
    known = set(BATCH_TEST_KEYS) | set(BATCH_TEST_OPTIONAL_KEYS)
    unknown = sorted(key for key in test if key not in known)
    if unknown:
        sys.exit("test '{0}': unrecognised {1}: {2}. Known keys: {3}".format(
            test['name'], 'key' if len(unknown) == 1 else 'keys',
            ', '.join(map(str, unknown)), ', '.join(sorted(known))))
    for key in ('neighbors', 'prefixes', 'filter_test', 'targets'):
        if not isinstance(test[key], list) or not test[key]:
            sys.exit("test '{0}': {1} must be a non-empty list, got {2!r}".format(
                test['name'], key, test[key]))
    # Both numeric axes really are numbers. A quoted entry -- `prefixes:
    # ["100000"]` -- otherwise reaches the arithmetic below as a bare
    # `TypeError`, which is the traceback naming neither the test nor the key
    # that this function exists to eliminate.
    # Whole numbers, and at least one of each. Zero and negative pass a bare
    # type check and are caught by `resolve_prefix_scope()` only under
    # `total`; under the default scope nothing caught them, and `gen_conf()`
    # then built a scenario with no testers and a monitor check-point of
    # `int(0 * 0.99)` -- satisfied at zero routes, so the cell wrote a row
    # that reads as a converged run. That is precisely the typo this function
    # exists to name before the first container.
    # A repeated axis value is two cells of one matrix that are the same cell.
    # `repetitions:` is the mechanism for measuring a cell more than once, and
    # it names its passes; a duplicate here does not. It also collides: the
    # two cells get distinct ids but one cross-pass identity, so the review
    # keeps whichever it reads last and publishes `n` as though the other run
    # never happened. Refused rather than deduplicated, because which of the
    # two the operator meant is not this function's to guess.
    for key in ('neighbors', 'prefixes', 'filter_test'):
        seen, repeated = set(), []
        for value in test[key]:
            marker = repr(value)
            if marker in seen and marker not in repeated:
                repeated.append(marker)
            seen.add(marker)
        if repeated:
            sys.exit(
                "test '{0}': {1} repeats {2}; a matrix axis lists each value "
                "once, and `repetitions:` is what measures a cell more than "
                "once".format(test['name'], key, ', '.join(repeated)))
    for key in ('neighbors', 'prefixes'):
        bad = [v for v in test[key] if not _is_positive_count(v)]
        if bad:
            sys.exit(
                "test '{0}': {1} must be whole numbers of 1 or more, got "
                '{2}'.format(test['name'], key,
                             ', '.join(repr(v) for v in bad)))
    # Every combination of the two axes, before the first container. Under
    # `prefix_scope: total` the split has to be exact for each of them, and a
    # matrix is where an inexact one is easy to write: `neighbors: [10, 25,
    # 50]` against 1,050,000 divides three times and against 100,000 twice.
    # Finding that out at cell four is hours lost to arithmetic.
    #
    # The tester comes from the targets, and one MRT target poisons the whole
    # test rather than just its own cells: `prefixes` is a single axis shared
    # by every target, so a test mixing an MRT generator with a synthetic one
    # under `total` cannot be right for both. Without this the batch path
    # accepted exactly what the CLI refuses -- `expand_batch_cells()` would
    # divide a 1,050,000-prefix MRT table by its peer count, `gen_conf()` sets
    # the monitor check-point straight from `-p` for those generators, and the
    # run reports CONVERGED at a tenth of the table with nothing in the row or
    # the artifacts saying so.
    for target in test['targets']:
        if not isinstance(target, dict) or not target.get('name'):
            sys.exit("test '{0}': every target needs a `name`, got {1!r}".format(test['name'], target))
        if 'exploratory' in target and (type(target['exploratory']) is not bool or not target.get('mrt_spec')):
            sys.exit('exploratory requires a boolean on a native MRT target')
        if target.get('mrt_spec'):
            import native_mrt
            if (target.get('tester_type') != 'bgpdump2' or target.get('repeat') or target.get('file')
                    or any(not re.fullmatch(r'sha256:[0-9a-f]{64}', target.get(k) or '')
                           for k in ('image','generator_image','observer_image'))):
                sys.exit('Native MRT batch requires fresh bgpdump2 cells and three immutable images')
            for neighbors in test['neighbors']:
                for per_peer in test['prefixes']:
                    native_mrt.workload(target['mrt_spec'], target.get('mrt_spec_sha256'), neighbors, per_peer)
        # A name first: everything below reports against it, and
        # `', '.join()` on a target that has neither name nor label raised a
        # bare TypeError -- the traceback naming neither the test nor the key
        # that this function exists to eliminate, produced by the checks added
        # to eliminate it.
        for selected_filter in test['filter_test']:
            check_target_workload(argparse.Namespace(**dict(
                target, target=target['name'], filter_test=selected_filter)))
        # Every generator check below exempts a scenario target: it never
        # reaches `gen_conf()`, so its generator is inert and none of the
        # advice these print would change what runs.
        scenario = bool(target.get('file'))
        tester = batch_target_field(target, 'tester_type')
        if not scenario and tester not in TESTER_TYPES:
            sys.exit(
                "test '{0}': target {1!r} has tester_type {2!r}; expected one "
                'of {3}. A batch target bypasses argparse, and config '
                'generation treats anything it does not recognise as an MRT '
                'injector'.format(test['name'], target['name'], tester,
                                  ', '.join(TESTER_TYPES)))
        # A target that named an MRT file or injector and not a generator.
        # Before `tester_type` had a default this failed loudly -- `None` took
        # `gen_conf()`'s MRT branch and `bench()` stopped at `invalid
        # mrt_injector: None`. The default turned that into a *synthetic BIRD
        # run*: `mrt_file` never read, the monitor check-point `n * p` instead
        # of `p`, and a converged row and artifacts with nothing saying the
        # table was never played back. A default that makes a wrong workload
        # quiet is worse than the crash it replaced, so the intent stated by
        # these two keys is checked against the generator that will run.
        # `gen_conf()` derives the injector from `tester_type` and never reads
        # `mrt_injector`, so one that disagrees is not a second opinion -- it
        # is a line the run ignores: a row would read as one injector's run
        # when another played the table back.
        injector = target.get('mrt_injector')
        if not scenario and injector and injector != tester:
            sys.exit(
                "test '{0}': target {1!r} sets mrt_injector {2!r} and "
                'tester_type {3!r}. Config generation derives the injector '
                'from tester_type, so {2!r} would never run'.format(
                    test['name'], target['name'], injector, tester))
        # A `file:` target is exempt here for the same reason it is exempt
        # from the mrt_file check below: it never reaches `gen_conf()`, so its
        # generator is inert and the advice this prints -- set `tester_type` --
        # would not change what runs. Rejecting it fails a config that works.
        named_mrt = [] if scenario else mrt_keys_without_an_mrt_generator(
            tester, target.get('mrt_file'), target.get('mrt_injector'))
        if named_mrt:
            sys.exit(
                "test '{0}': target {1!r} carries {2} but runs the {3!r} "
                'generator, which synthesises prefixes and never reads them. '
                'Set tester_type to one of {4}'.format(
                    test['name'], target['name'], ' and '.join(named_mrt),
                    tester, ', '.join(MRT_TESTER_TYPES)))
        try:
            refuse_single_table(target.get('single_table'), "test '{0}': target "
                                '{1!r} carries single_table, which'.format(
                                    test['name'], target.get('label')
                                    or target.get('name')))
            # A `file:` target's scenario is read here as well, because
            # `bench()` would otherwise refuse it at that cell -- and a
            # `SystemExit` there leaves `batch()`, ending the matrix hours in.
            # A file that is not there is left to fail at its cell as it always
            # has: refusing that up front is a separate change from this one.
            if target.get('file') and os.path.isfile(target['file']):
                with open(target['file']) as f:
                    scenario = render_scenario(f.read())
                refuse_scenario_single_table(
                    scenario, "test '{0}': target {1!r}'s scenario file {2!r} "
                    'sets single-table, which'.format(
                        test['name'], target.get('label') or target.get('name'),
                        target['file']))
                # `bench -f`'s import-policy refusal, here for the same reason.
                try:
                    check_scenario_import_policy(scenario)
                except ValueError as e:
                    raise ValueError("test '{0}': target {1!r}'s scenario file "
                                     '{2!r}: {3}'.format(
                                         test['name'],
                                         target.get('label')
                                         or target.get('name'),
                                         target['file'], e)) from e
        except ValueError as e:
            sys.exit(str(e))
        # A policy key is among these: nothing reads a target's keys from a
        # fixed list but `batch()`, so one here would run the cell with no
        # policy under a config that names one.
        misplaced = sorted(k for k in target if k in BATCH_TEST_ONLY_KEYS)
        if misplaced:
            sys.exit(
                "test '{0}': target {1!r} carries {2} {3}, which {4} only "
                'meaningful on the test itself and {5} ignored here. Move '
                '{6} up one level.'.format(
                    test['name'], target.get('label') or target.get('name'),
                    'key' if len(misplaced) == 1 else 'keys',
                    ', '.join(misplaced),
                    'is' if len(misplaced) == 1 else 'are',
                    'is' if len(misplaced) == 1 else 'are',
                    'it' if len(misplaced) == 1 else 'them'))
    # Both workload knobs below are meaningless against a target that names a
    # scenario file, and for the same reason: the file states what each
    # neighbour offers, so neither would change what runs.
    scenarios = [t.get('label') or t['name'] for t in test['targets']
                 if t.get('file')]
    scope = test.get('prefix_scope')
    if scope not in (None, 'per-peer') and scenarios:
        # `bench()` refuses this, and its refusal is unreachable from here:
        # `batch()` pins `prefix_scope: per-peer` on the synthesized args
        # because the division has already happened. So a scenario target under
        # `total` would divide `prefixes`, record the divided count in the cell
        # id, the `prefixes per peer` column and every artifact name, and then
        # run whatever workload the file describes.
        sys.exit(
            "test '{0}': prefix_scope has nothing to divide for {1}, which "
            'name a scenario file: the file states each neighbour\'s '
            'prefixes itself'.format(test['name'], ', '.join(scenarios)))
    diversity = test.get('path_diversity')
    if diversity not in (None, DEFAULT_PATH_DIVERSITY) and scenarios:
        # And `bench()`'s own refusal is unreachable from here too, for a
        # different reason: `batch()` synthesizes the args itself, so a
        # scenario target reaches `bench()` with `-f` set and the value still
        # on it, and nothing between here and the run would say the grouping
        # was ignored.
        sys.exit(
            "test '{0}': path_diversity has nothing to group for {1}, which "
            'name a scenario file: the file states each neighbour\'s paths '
            'itself'.format(test['name'], ', '.join(scenarios)))
    mrt = sorted({batch_target_field(t, 'tester_type') for t in test['targets']
                  if batch_target_field(t, 'tester_type') in MRT_TESTER_TYPES})
    # The other half of the same guard. `gen_conf()` ends an MRT run with no
    # file at a bare `exit(1)`, and that `SystemExit` travels out of `bench()`
    # and out of `batch()`, killing the matrix at whichever cell reached it.
    # Defaulting an omitted `tester_type` closed one shape of that failure and
    # this is the other; both are known here, before the first container.
    # A `file:` target never reaches `gen_conf()` -- `bench()` loads the
    # scenario instead -- so its generator is inert and refusing it would
    # reject a config that would have run.
    fileless = [t.get('label') or t['name'] for t in test['targets']
                if batch_target_field(t, 'tester_type') in MRT_TESTER_TYPES
                and not t.get('file') and not t.get('mrt_file')]
    if fileless:
        sys.exit(
            "test '{0}': {1} {2} an MRT generator and no mrt_file. The run "
            'would end at `exit(1)` inside config generation, taking the rest '
            'of the batch with it'.format(
                test['name'], ', '.join(fileless),
                'names' if len(fileless) == 1 else 'name'))
    receivers = test.get('receivers')
    if receivers not in (None, DEFAULT_RECEIVERS) and scenarios:
        sys.exit(
            "test '{0}': receivers has nothing to add for {1}, which name a "
            'scenario file: the file states the sessions the target has '
            'itself'.format(test['name'], ', '.join(scenarios)))
    try:
        resolve_receivers(receivers)
    except ValueError as e:
        sys.exit("test '{0}': {1}".format(test['name'], e))
    # Every peer count on the axis, for the same reason the scope is checked
    # against every combination below: a matrix is where a division that works
    # for one entry and not the next is easy to write -- `neighbors: [10, 25,
    # 50]` divides by 5 three times and by 4 not at all -- and finding that out
    # at cell three is hours lost.
    for neighbors in test['neighbors']:
        try:
            resolve_path_diversity(diversity, neighbors,
                                   mrt[0] if mrt else None, scope)
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))
    for neighbors in test['neighbors']:
        for prefixes in test['prefixes']:
            try:
                resolve_prefix_scope(scope, neighbors, prefixes,
                                     mrt[0] if mrt else None)
            except ValueError as e:
                sys.exit("test '{0}': {1}".format(test['name'], e))
    check_batch_prefix_length(test, scenarios, scope, diversity)
    churn_prefixes = test.get('churn_prefixes')
    churn_bursts = test.get('churn_bursts')
    churn_flags = churn_flags_set(churn_prefixes, churn_bursts)
    # Scenario targets are excluded here, so a test whose targets all name a
    # file leaves this empty and the product below checks nothing -- which is
    # correct only because the refusal after it rejects either churn flag for
    # exactly that test.
    generators = sorted({batch_target_field(t, 'tester_type')
                         for t in test['targets'] if not t.get('file')})
    # `'None'` is how a filter axis spells no filter, which `batch()`
    # translates the same way.
    filters = sorted({None if f in (None, 'None') else f
                      for f in test['filter_test']}, key=str)
    # Every generator, filter and axis combination, for the reason the scope is
    # checked against the whole grid: a churn block that fits one `prefixes`
    # entry and not the next is easy to write, and finding that out at cell
    # three is hours lost.
    #
    # Above the two refusals below so that a refusal names the fault rather
    # than the nearest rule it trips -- the rule `resolve_path_diversity()`
    # already follows for a typo'd scope. `churn_bursts: 3` with no block
    # beside a `repeat` target is a burst count with nothing to churn, and
    # being told to remove the repeat sends the operator back to the same
    # fault.
    for generator, filter_test, neighbors, prefixes in product(
            generators, filters, test['neighbors'], test['prefixes']):
        try:
            resolve_churn(churn_prefixes, churn_bursts, neighbors,
                          resolve_prefix_scope(scope, neighbors, prefixes),
                          generator, filter_test)
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))
    if churn_flags and scenarios:
        # `bench()`'s own `-f` refusal is reachable from here -- `batch()`
        # passes the churn straight through to a scenario target -- but it
        # would fire mid-batch, after that cell had torn down the previous
        # one's containers. The rule is the same one: the file states what each
        # peer announces, so there is nothing here to cut a block out of.
        sys.exit(
            "test '{0}': {1} {2} nothing to withdraw for {3}, which name a "
            "scenario file: the file states each neighbour's prefixes "
            'itself'.format(
                test['name'],
                ' and '.join(f.lstrip('-').replace('-', '_')
                             for f in churn_flags),
                'have' if len(churn_flags) > 1 else 'has',
                ', '.join(scenarios)))
    reload_blocks = test.get('policy_reload_blocks')
    if reload_blocks not in (None, DEFAULT_POLICY_RELOAD_BLOCKS) and scenarios:
        # `bench()`'s own `-f` refusal is reachable from here -- `batch()`
        # passes the block count straight through to a scenario target -- but
        # it would fire mid-batch, after that cell had torn down the previous
        # one's containers. The rule is the same one: the file states the peers
        # and the blocks they announce, so there is nothing here to select.
        sys.exit(
            "test '{0}': policy_reload_blocks has nothing to reject for {1}, "
            "which name a scenario file: the file states each neighbour's "
            'prefixes itself'.format(test['name'], ', '.join(scenarios)))
    # Every target, generator, filter and peer count on the axes rather than
    # the first of each: a batch is where a reload that suits one target and
    # not the next is easy to write -- `frr_c` beside `bird` under one
    # `policy_reload_blocks` -- and a block count that divides one peer count
    # and not another is the same trap `--path-diversity` has. Finding either
    # out at cell three is hours lost.
    #
    # The target's *daemon* is what decides the mechanism, so it is read from
    # `name` rather than from the label: `expand_target_versions()` labels each
    # version, and a label is free text.
    for target, filter_test, neighbors in product(
            [t for t in test['targets'] if not t.get('file')],
            filters, test['neighbors']):
        try:
            resolve_policy_reload(
                reload_blocks, neighbors, diversity, target['name'],
                batch_target_field(target, 'tester_type'), filter_test,
                churn_prefixes, churn_bursts, bool(target.get('repeat')))
        except ValueError as e:
            sys.exit("test '{0}': {1}".format(test['name'], e))
    repeated = [t.get('label') or t['name'] for t in test['targets']
                if t.get('repeat')]
    if churn_flags and repeated:
        # `-r` builds no tester objects, so there is nothing to issue a burst
        # through and nothing rewrites the generator config the churn protocol
        # lives in. On the CLI that is one wrong run; here it is every cell of
        # a matrix naming a churn workload in its artifacts and withdrawing
        # nothing.
        sys.exit(
            "test '{0}': {1} cannot be used with repeat, which {2} {3} set: "
            'repeat reuses the generator containers as they are, so the churn '
            'block is neither written into their config nor reachable to '
            'withdraw'.format(
                test['name'],
                ' and '.join(f.lstrip('-').replace('-', '_')
                             for f in churn_flags),
                ', '.join(repeated),
                'has' if len(repeated) == 1 else 'have'))
    check_batch_tester_attributes(test, scenarios, repeated, filters, scope,
                                  diversity, churn_prefixes, reload_blocks)
    check_batch_policy(test, scenarios, repeated, filters, scope, diversity,
                       churn_prefixes, reload_blocks)
    check_batch_pin(test, repeated)
    monitor = test.get('monitor')
    if monitor is not None and monitor not in MONITOR_TYPES:
        # `batch()` bypasses argparse's `choices`, and `MONITOR_CLASSES[...]`
        # at the cell would end the matrix there with a bare KeyError.
        sys.exit("test '{0}': unknown monitor {1!r}; the monitors are {2}".format(
            test['name'], monitor, ', '.join(MONITOR_TYPES)))


def check_batch_pin(test, repeated):
    '''`--pin`'s guards for a batch test, against every target it names.

    Each target is checked rather than the first: whether `receivers` must be
    named depends on the target -- a `file:` target's scenario states its own
    -- and a remote scenario target has no container to pin. Refused at its
    cell instead, the `SystemExit` would end the matrix there.
    '''
    pin = test.get('pin')
    if pin in (None, ''):
        return
    if repeated:
        sys.exit("test '{0}': pin cannot be honoured with repeat, which {1} "
                 '{2} set: the reused tester containers keep the cores they '
                 'were created with'.format(
                     test['name'], ', '.join(repeated),
                     'has' if len(repeated) == 1 else 'have'))
    cpus = host_cpus()
    for target in test['targets']:
        receivers = test.get('receivers') or DEFAULT_RECEIVERS
        try:
            if target.get('file') and os.path.isfile(target['file']):
                with open(target['file']) as f:
                    scenario = render_scenario(f.read())
                if (scenario.get('target') or {}).get('remote'):
                    raise ValueError('--pin cannot be honoured for a remote '
                                     'target: bgperf2 does not start it')
                receivers = len(scenario.get('receivers') or [])
            resolve_pin(pin, receivers, cpus)
        except ValueError as e:
            sys.exit("test '{0}': target {1!r}: {2}".format(
                test['name'], target.get('label') or target['name'], e))


def check_batch_pin_and_repeat(tests):
    """`--pin` against `repeat` across a whole batch, before its first cell.

    `check_batch_pin()` sees one test at a time, so a pinned test followed by
    a test with a `repeat` target passed it -- and the second test's first
    cell then met `bench()`'s refusal to reuse pinned generators, ending the
    matrix partway through. Refused in either order: `order: shuffle` and
    `--resume` both decide what runs first. A batch with `repeat` targets and
    no pin is checked once against the host, for generators an earlier pinned
    run left behind; the same Docker call `bench()` makes, made early.
    """
    pinned = [t['name'] for t in tests if t.get('pin')]
    repeating = [t['name'] for t in tests
                 if any(target.get('repeat') for target in t['targets'])]
    if pinned and repeating:
        sys.exit('batch: {0} {1} pin and {2} {3} a repeat target. A repeat '
                 'reuses whatever tester containers the run before it left, '
                 'and a pinned test leaves pinned ones. Split them into '
                 'separate batches'.format(
                     ', '.join(pinned), 'sets' if len(pinned) == 1 else 'set',
                     ', '.join(repeating),
                     'has' if len(repeating) == 1 else 'have'))
    if repeating:
        left = pinned_tester_containers(
            get_ctn_names(),
            lambda name: dckr.inspect_container(name)['HostConfig'].get('CpusetCpus'))
        if left:
            sys.exit('batch: {0} would reuse tester containers a pinned run '
                     'created ({1}), and they keep its cores. Run one bench '
                     'without -r to rebuild them'.format(
                         ', '.join(repeating), ', '.join(left)))


def check_batch_prefix_length_and_repeat(tests):
    '''A shortened table against `repeat` across a whole batch.

    `check_batch_prefix_length()` sees one test at a time, so a `/24` test
    followed by a test with a `repeat` target passed it, and the second test
    then reused generators still announcing `/24`s while its stem and both
    manifests said `/32`. Refused in either order, as `--pin` is:
    `order: shuffle` and `--resume` both decide what runs first.
    '''
    shortened = [t['name'] for t in tests
                 if t.get('prefix_length') not in (None, DEFAULT_PREFIX_LENGTH)]
    repeating = [t['name'] for t in tests
                 if any(target.get('repeat') for target in t['targets'])]
    if shortened and repeating:
        sys.exit('batch: {0} {1} prefix_length and {2} {3} a repeat target. A '
                 'repeat reuses whatever tester containers the run before it '
                 'left, and they keep announcing the prefixes they were '
                 'started with. Split them into separate batches'.format(
                     ', '.join(shortened),
                     'sets' if len(shortened) == 1 else 'set',
                     ', '.join(repeating),
                     'has' if len(repeating) == 1 else 'have'))
    # The same trap with the generator's per-block attributes: a test without
    # them reusing generators a `tester_attributes` test started would send
    # the attributes under a stem and manifests that say it did not.
    # A policy test runs every cell with them, its baseline included.
    attributed = [t['name'] for t in tests if t.get('tester_attributes') is True
                  or batch_test_runs_policy(t)]
    if attributed and repeating:
        sys.exit('batch: {0} {1} tester_attributes and {2} {3} a repeat '
                 'target. A repeat reuses whatever tester containers the run '
                 'before it left, and they keep the attributes they were '
                 'started with. Split them into separate batches'.format(
                     ', '.join(attributed),
                     'sets' if len(attributed) == 1 else 'set',
                     ', '.join(repeating),
                     'has' if len(repeating) == 1 else 'have'))


def target_run_name(target):
    """What `run_name()` will call a run of this target entry.

    A batch target is not a bench Namespace, and the name has to be known
    before any run starts, so the same three fields are handed to the one
    function that decides it rather than to a second copy of its rules.
    """
    return run_name(argparse.Namespace(
        target=target['name'], label=target.get('label'),
        version=target.get('version')))


def check_batch_run_names(test, targets):
    """Reject two targets in one test that would run under the same name.

    A run name is only label, target and version, so two entries differing in
    anything else -- `threads: 1` against `threads: 4`, one MRT file against
    another, a stock image against a rebuilt one -- are one name. Everything
    downstream is keyed by it: `bench_output_prefix()` builds the stem for
    `<prefix>.events.json`, `<prefix>.versions.json` and the per-run PNGs, so
    the second cell replaces the first's evidence; the CSV grows rows nothing
    can tell apart; and `create_graph()` pairs one x tick with two bar heights
    and raises a shape mismatch at the end of a batch that has already run for
    hours. `expand_target_versions()` already guards the version axis this way,
    by labelling each version; this is the same failure reached along any other
    field, and the fix is the same one -- give one of them a `label`.
    """
    seen = {}
    for target in targets:
        name = target_run_name(target)
        if name in seen:
            sys.exit(
                "test '{0}': two targets would both run as '{1}': {2!r} and "
                '{3!r}. Give one of them a distinct `label`: a run name is what '
                'names its artifacts, its CSV row and its bar.'.format(
                    test.get('name'), name, seen[name], target))
        seen[name] = target


def expand_batch_cells(test, targets):
    '''Enumerate one test's matrix into the ordered list of runs it asks for.

    Repetitions repeat the whole matrix, not each cell: three back-to-back runs
    of one cell share a page cache, a thermal state and whatever else the
    machine happened to be doing for the last few minutes, so what they measure
    is partly that rather than the daemon. Running the matrix as a block also
    means an interrupted batch holds one observation of everything rather than
    every observation of the first few cells.

    The ordinal is a cell's position within one pass, so the same cell keeps
    the same ordinal in every repetition and `repetition` is the only thing
    that separates them. Neither is a position in the execution order, which is
    what lets that order be permuted later without moving any cell's identity.

    A single-pass test gets `repetition` None rather than 1, and that one value
    has to reach the cell id as well as the run name or the two disagree: a
    completed single-pass batch whose config then gained `repetitions: 3` would
    match its stored pass-1 ids, reuse those rows unchanged, and produce a CSV
    holding `bird` beside `bird #2` and `bird #3`. Adding repetitions changes
    what every row is, so it should cost a re-run rather than a mixed table.
    '''
    check_batch_test(test)
    repetitions = batch_repetitions(test)
    # Carried on the cell rather than read from the test at run time, because
    # the cell is what `--resume` matches on: a test whose `path_diversity` is
    # edited between runs describes a different workload, and a cell id that
    # did not say so would reuse rows measured against the old one.
    diversity = test.get('path_diversity') or DEFAULT_PATH_DIVERSITY
    # Carried on the cell for the same reason: it changes what the run does,
    # so it has to change what `--resume` thinks the cell is.
    receivers = test.get('receivers') or DEFAULT_RECEIVERS
    # And the churn workload, for the same reason: raising a test from one
    # burst to three, or widening the block, is a different run rather than
    # more of the same one.
    churn_prefixes = test.get('churn_prefixes') or DEFAULT_CHURN_PREFIXES
    churn_bursts = test.get('churn_bursts') or DEFAULT_CHURN_BURSTS
    # And the reload, for the same reason: widening the policy is a different
    # run rather than more of the same one, so `--resume` must not match a cell
    # measured against the old one.
    reload_blocks = (test.get('policy_reload_blocks')
                     or DEFAULT_POLICY_RELOAD_BLOCKS)
    # And the core layout, canonicalised so two spellings of one layout are
    # one cell: a pinned run and an unpinned run are different cells, and an
    # edited layout is a different run rather than more of the same one.
    pin = test.get('pin')
    pin = format_pin(parse_pin(pin)) if pin else None
    # And the instrument: a cell measured with the sink and the same cell
    # re-checked under GoBGP are different cells, and an edited monitor is a
    # different run.
    monitor = batch_test_monitor(test)
    # And the prefix length: a /24 table and a /32 table are different cells.
    prefix_length = test.get('prefix_length') or DEFAULT_PREFIX_LENGTH
    # And the import policy, the one axis here a test iterates rather than
    # holds: each point is a cell beside every other axis. A policy test runs
    # every cell with the generator's attributes, its `0` baseline included,
    # because that baseline is the attributes-only run.
    policy_points = batch_policy_points(test)
    return construct_batch_cells(
        test, targets, repetitions=repetitions,
        prefix_resolver=resolve_prefix_scope, path_diversity=diversity,
        receivers=receivers, churn_prefixes=churn_prefixes,
        churn_bursts=churn_bursts, policy_reload_blocks=reload_blocks,
        pin=pin, monitor=monitor, prefix_length=prefix_length,
        tester_attributes=(bool(test.get('tester_attributes'))
                           or policy_points != [NO_POLICY_POINT]),
        policy_points=policy_points)


# How a test may sequence its cells. `matrix` is the enumeration order
# `expand_batch_cells()` produces; `shuffle` permutes it from a recorded seed.
BATCH_ORDERS = ('matrix', 'shuffle')


def batch_order(test):
    """How a test wants its cells sequenced, and the seed that fixes it.

    Matrix order runs every cell of one target next to every other cell of that
    target, so anything that drifts over a batch -- an ambient thermal ramp, a
    page cache filling, a neighbour's job starting an hour in -- lands on the
    axes in a pattern rather than as noise, and comes back out as a difference
    between the daemons. Permuting the order does not remove that drift, it
    stops it lining up with any one axis.

    Validated here, with the rest of the config, because it decides the order of
    hours of work: an unrecognised `order` that quietly ran the matrix would
    make a batch that looks like it randomised and did not.

    A seed under `order: matrix` is rejected rather than ignored, since a config
    that names a seed is asking to be permuted. An omitted seed is generated,
    not fixed at a constant: a default seed shared by every batch is one
    permutation, and a permutation nobody chose is exactly the pattern this
    exists to break. It is recorded in every cell result, so the sequence stays
    reproducible after the fact. `--resume` requires a stated seed, since a
    drawn one would deal the remaining cells in a different order.
    """
    order = test.get('order', 'matrix')
    if order not in BATCH_ORDERS:
        sys.exit("test '{0}': order must be one of {1}, got {2!r}".format(
            test.get('name'), ', '.join(BATCH_ORDERS), order))
    seed = test.get('seed')
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        sys.exit("test '{0}': seed must be an integer, got {1!r}".format(
            test.get('name'), seed))
    if order == 'matrix':
        if seed is not None:
            sys.exit("test '{0}': seed applies to order: shuffle, and this test "
                     'runs in matrix order'.format(test.get('name')))
        return order, None
    if seed is None:
        seed = random.SystemRandom().getrandbits(32)
    return order, seed


def describe_batch_sequence(order, seed):
    """One phrase for a sequence, so every message names one the same way.
    Matrix order has no seed to name."""
    if order == 'matrix' or seed is None:
        return order
    return '{0} seed {1}'.format(order, seed)


def batch_shuffle_key(seed, test_name, cell):
    """Where one cell sorts under one seed.

    A digest of the seed and the cell's own identity, rather than
    `random.shuffle` on a seeded PRNG: the point of recording a seed is that
    the sequence can be reconstructed later, and a Mersenne Twister draw is a
    property of the interpreter that produced it as much as of the seed. A
    digest is fixed by the two strings alone.
    """
    material = '{0}:{1}'.format(seed, batch_cell_id(test_name, cell))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def order_batch_cells(test_name, cells, order, seed):
    """Sequence one test's cells for execution, without moving what any of them is.

    Permutation happens inside a repetition, never across one. A repetition is
    a block on purpose -- an interrupted batch then holds one observation of
    everything rather than every observation of the first few cells -- and
    dealing the passes together would take that back. Each pass draws its own
    permutation, because the digest is keyed by the cell id and that carries the
    repetition: one permutation reused for every pass would apply the same
    position bias three times and the repetitions could not average it out.

    Identity is untouched. `ordinal` stays a cell's place in the matrix and the
    cell id says nothing about when it ran, so a resumed batch matches its
    completed cells whatever order either pass ran in.
    """
    if order != 'shuffle':
        return list(cells)
    blocks = {}
    for cell in cells:
        blocks.setdefault(cell['repetition'], []).append(cell)
    sequenced = []
    for block in blocks.values():
        sequenced.extend(sorted(
            block, key=lambda cell: batch_shuffle_key(seed, test_name, cell)))
    return sequenced


def batch_report_rows(test_name, cells, completed):
    """The rows of a test, in matrix order, whatever order they ran in.

    Execution order is a property of the run; matrix order is what the CSV and
    the graphs are read in. `create_graph()` needs the second one: it keys the x
    axis off the row names it sees and appends one bar height per row, pairing
    the two positionally, which only holds while each (peers, prefixes, filter)
    group arrives with its targets in the same order. A shuffled batch that
    reported in execution order would hand it bars under the wrong labels, or a
    length mismatch, at the end of a batch that has already run for hours.
    """
    rows = []
    for cell in cells:
        cell_id = batch_cell_id(test_name, cell)
        if cell_id in completed:
            rows.append(completed[cell_id])
    return rows


def batch_summary_groups(test_name, cells, completed):
    """Every pass of one matrix cell, gathered under that cell's identity.

    Grouped by `ordinal`, which is a cell's place in the matrix and the one
    field a repetition does not change, so the passes of one cell come
    together whatever order they ran in.

    Both levels are then sorted rather than left in the order they arrived --
    by ordinal, and by repetition inside a cell -- so this returns matrix order
    even when handed a sequenced list, and a metric's `values` read pass 1
    first. Same reason `batch_report_rows()` reports in matrix order:
    execution order is a property of the run, not of the report, and a summary
    whose cells were dealt in shuffle order would sit under a CSV and a set of
    bars that were not.

    The identity comes from the cell rather than from the rows, because it is
    known whether or not any pass produced one: a cell whose every pass failed
    still has to say which cell it was. The whole target entry is carried, not
    just the run name, since `threads`, `mrt_file` and `image` are what a run
    was asked for and none of them reach the name.
    """
    groups = {}
    for cell in cells:
        ordinal = cell['ordinal']
        if ordinal not in groups:
            groups[ordinal] = {
                'ordinal': ordinal,
                'name': target_run_name(cell['target']),
                # How a cell is named in a printed line, from the one function
                # that already decides it: `name` alone is the target, and two
                # cells of one target differ only in their axes.
                'description': batch_cell_description(cell),
                'identity': {'peers': cell['neighbors'],
                             'prefixes': cell['prefixes'],
                             'filter': cell['filter'],
                             'target': cell['target']},
                'passes': [],
            }
            # The one axis a test iterates beside those three, so it is in
            # the identity the variance rule groups rivals by: two policies
            # on one target are two workloads, not two rivals. Only for a
            # policy cell, so every other summary is unchanged.
            if cell.get('policy_rules'):
                groups[ordinal]['identity']['policy'] = {
                    'rules': cell['policy_rules'],
                    'match': cell['policy_match'],
                    'hit': cell['policy_hit']}
        groups[ordinal]['passes'].append({
            'repetition': cell['repetition'],
            'row': completed.get(batch_cell_id(test_name, cell))})
    ordered = [groups[ordinal] for ordinal in sorted(groups)]
    for group in ordered:
        # A single-pass cell carries `repetition: None`, and it is the only
        # pass there is.
        group['passes'].sort(key=lambda p: p['repetition'] or 0)
    return ordered


def write_batch_summary(path, document):
    def write(f):
        # allow_nan=False: `json.dump` would otherwise write a NaN or an
        # Infinity as a bare word that jq and most non-Python parsers reject,
        # turning an unreadable document into a named failure instead.
        json.dump(document, f, indent=2, sort_keys=True, default=str, allow_nan=False)
        f.write('\n')
    atomic_write(path, write)


def publish_batch_summary(path, test_name, cells, completed, repetitions,
                          describe=True):
    """Write the per-cell summary beside the CSV, and return its printed lines.

    Wrapped, for the reason `write_event_artifact()` catches its own findings:
    the summary is derived from rows that are already on disk, so a
    summariser that raises must cost the summary and not the evidence -- at
    the end of a batch that has already run for hours.

    A failure always returns a line, whether or not the caller asked for the
    description: this is the only report that the document beside the CSV is
    not the one describing it.
    """
    try:
        document = summarize_batch(test_name, [f.strip() for f in stats_header().split(',')],
                                   batch_summary_groups(test_name, cells, completed),
                                   repetitions=repetitions,
                                   unavailable=unsampled_row_values())
        write_batch_summary(path, document)
    except Exception as e:
        return ['summary unavailable: {0}: {1}'.format(type(e).__name__, e)]
    if not describe:
        return []
    try:
        return describe_batch_summary(document, path=path)
    except Exception as e:
        # Describing the document is the other half of the same rule, and it
        # was outside the guard: a raise here aborts batch() after the CSV is
        # written but before create_batch_graphs() and before every remaining
        # test in the yaml -- costing the rows this wrapper exists to protect,
        # and more of them than the summariser ever could.
        #
        # Its own line rather than `summary unavailable`, which would be false:
        # the document is on disk, and only the description of it failed.
        return ['summary written to {0}, but describing it raised {1}: {2}'.format(
            path, type(e).__name__, e)]


def check_batch_images(targets):
    '''Fail before the first run if any image in the batch is missing.

    A batch is hours of work; finding out at target number six that its image
    was never built means throwing away everything after it.
    '''
    missing = []
    for t in targets:
        if t.get('file'):
            # A hand-written scenario can declare the target remote, in which
            # case there is no local image to check. bench() sorts it out once
            # the scenario is parsed.
            continue
        if t['name'] not in TARGET_CLASSES:
            missing.append("unknown target '{0}'".format(t['name']))
            continue
        if t.get('image'):
            if not img_exists(t['image']):
                missing.append("{0}: image '{1}' does not exist".format(t['name'], t['image']))
            continue
        try:
            TARGET_CLASSES[t['name']].require_image(t.get('version'))
        except (ImageNotBuilt, VersionNotSupported) as e:
            missing.append(str(e))
    if missing:
        sys.exit('\n'.join(['this batch cannot run:'] + ['  ' + m for m in missing]))


def check_batch_monitor_images(tests):
    '''Fail before the first run if any test's monitor image is missing.

    The batch counterpart of the check in `bench()`, for the reason
    `check_batch_images()` exists: a missing image at the cell is the matrix
    ending there.
    '''
    wanted = set()
    for test in tests:
        monitor = batch_test_monitor(test)
        native = [t for t in test['targets'] if t.get('mrt_spec') or (t.get('generator_image') and t.get('observer_image'))]
        for target in native:
            for field in ('generator_image','observer_image'):
                if not img_exists(target.get(field) or ''):
                    sys.exit('Native MRT image unavailable: '+str(target.get(field)))
        if len(native) != len(test['targets']):
            wanted.add(MONITOR_CLASSES[monitor])
        # A `file:` target's scenario may state receivers of its own, so any
        # such target counts as having them; asking for an image a run turns
        # out not to need costs a build, not a matrix.
        if (test.get('receivers') or DEFAULT_RECEIVERS) != DEFAULT_RECEIVERS \
                or any(t.get('file') for t in test['targets']):
            wanted.add(RECEIVER_CLASSES[monitor])
    missing = []
    for cls in sorted(wanted, key=lambda c: c.__name__):
        try:
            cls.require_image()
        except ImageNotBuilt as e:
            if str(e) not in missing:
                missing.append(str(e))
    if missing:
        sys.exit('\n'.join(['this batch cannot run:'] + ['  ' + m for m in missing]))


def expand_batch_config(path, defer_graphs=False):
    """Read a batch config and expand and check every test in it.

    Every test is checked before any of them runs. Checking each test as it
    came up still let a missing axis in test 3 surface only after tests 1 and 2
    had run, which is the multi-hour wait this is meant to prevent. Docker-free,
    so `--list-cells` and `--report` can use it on any machine.
    """
    with open(path, 'r') as f:
        batch_config = yaml.load(f, Loader=BatchLoader)
    expanded = []
    for test in batch_config['tests']:
        # Before anything reads the test, including `test['targets']` itself:
        # `check_batch_test()` exists so a missing or mistyped axis is named
        # rather than arriving as a bare KeyError, and every read that comes
        # first is a way to get that KeyError anyway.
        check_batch_test(test)
        targets = expand_target_versions(test['targets'])
        check_batch_run_names(test, targets)
        order, seed = batch_order(test)
        expanded.append((test, targets, expand_batch_cells(test, targets), order, seed))
    # A test's name is the stem of its CSV, summary and cell
    # results, and part of every cell id, so two tests sharing one would write
    # over each other's evidence and give their cells the same keys.
    names = [test['name'] for test, _t, _c, _o, _s in expanded]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        sys.exit('{0}: test name(s) used more than once: {1}'.format(
            path, ', '.join(map(str, repeated))))
    if defer_graphs:
        for _test,_targets,cells,_order,_seed in expanded:
            for cell in cells:cell['defer_graphs']=True
    return expanded


def native_preflight(args):
    """Check all controlled native prerequisites, without creating a worker."""
    expanded=expand_batch_config(args.batch_config,getattr(args,'defer_graphs',False))
    import native_mrt
    inputs={};images=set();count=0
    for _test,_targets,cells,_order,_seed in expanded:
        for cell in cells:
            selected=batch_cell_args(args,cell);count+=1
            if getattr(selected,'mrt_spec',None):
                spec=native_mrt.validate(selected)
                key=json.dumps(spec['input'],sort_keys=True)
                if key not in inputs:inputs[key]=native_mrt.mrt.verify_input(dict(mrt=spec))
            else:native_mrt.synthetic_spec(selected)
            images.update((selected.image,selected.generator_image,selected.observer_image))
    for image in sorted(images):
        if not img_exists(image):raise ValueError('Native image unavailable: '+image)
    print(json.dumps(dict(schema='bgperf2/native-preflight/v1',status='verified',cells=count,
        images=sorted(images),inputs=list(inputs.values())),indent=2,sort_keys=True))


def batch(args):
    """ runs several tests together, produces all the stats together and creates graphs
    requires a yaml file to describe the batch of tests to run

    it iterates through a list of targets, number of neighbors and number of prefixes
    other variables can be set, but not iterated through

    `--resume` skips every cell that already has a result in --results-dir.
    The opt-in durable native mode also owns attempts, calibration dependencies
    and explicit interruption recovery. External supervisors retain their
    `--list-cells`, `--cells`, `--report` and cell-control interface. Cloud
    watching and host provisioning remain outside the engine.
    """
    if any(getattr(args, flag, None) is not None for flag in
           ('maximum_originals', 'timeout_seconds', 'operational_policy_sha256')):
        if not (getattr(args, 'durable', False) or getattr(args, 'calibrate', False)
                or getattr(args, 'recover', False)
                or os.path.isfile(os.path.join(args.results_dir, 'native-batch.json'))):
            raise ValueError('Durable invocation controls require --durable')
    if getattr(args, 'batch_status', False):
        if any(getattr(args, flag, False) for flag in ('list_cells', 'report', 'preflight')):
            raise ValueError('--status cannot run another batch operation')
        import native_batch
        if not args.batch_config:
            return native_batch.inspect_saved(args)
        return native_batch.run(sys.modules[__name__], args,
            expand_batch_config(args.batch_config, getattr(args, 'defer_graphs', False)))
    # Neither runs a cell, and both print documents a caller parses, so they
    # return before anything below can print anything of its own.
    if getattr(args, 'list_cells', False):
        if getattr(args, 'durable', False) or getattr(args, 'calibrate', False):
            import native_batch
            return native_batch.list_plan(sys.modules[__name__], args,
                expand_batch_config(args.batch_config, getattr(args, 'defer_graphs', False)))
        return list_batch_cells(expand_batch_config(args.batch_config, getattr(args,'defer_graphs',False)))
    if getattr(args, 'report', False):
        return report_batch_from_cell_results(
            expand_batch_config(args.batch_config, getattr(args,'defer_graphs',False)), args.results_dir, getattr(args,'defer_graphs',False))

    if getattr(args, 'no_report', False) and not getattr(args, 'cells', None):
        sys.exit('--no-report applies only to --cells')

    if getattr(args,'preflight',False):
        return native_preflight(args)

    if (getattr(args, 'durable', False) or getattr(args, 'calibrate', False) or getattr(args, 'recover', False)
            or os.path.isfile(os.path.join(args.results_dir, 'native-batch.json'))):
        import native_batch
        return native_batch.run(sys.modules[__name__], args,
            expand_batch_config(args.batch_config, getattr(args, 'defer_graphs', False)))

    # Before the first cell: a SIGTERM during cell 1 must already abandon it.
    install_stop_handlers()

    # A SIGKILL never reaches `atomic_write()`'s cleanup. Swept and *reported*,
    # because a resumed batch carrying one is the only visible trace that the
    # last attempt was killed rather than finished.
    swept = sweep_stale_temp_files(args.results_dir)
    if swept:
        print('found {0} unfinished write(s) from an interrupted run, removed: '
              '{1}'.format(len(swept), ', '.join(swept)))

    expanded = expand_batch_config(args.batch_config, getattr(args,'defer_graphs',False))
    if getattr(args,'control_dir',None):
        for _test,_targets,cells,_order,_seed in expanded:
            for cell in cells:
                if not cell['target'].get('mrt_spec'):
                    __import__('native_mrt').synthetic_spec(batch_cell_args(args,cell))
    if getattr(args, 'cells', None):
        return run_selected_batch_cells(args, expanded)
    resume = getattr(args, 'resume', False)
    recorded = {}
    if resume:
        # Reads only local files, so before anything that asks Docker: its
        # remedy can make an image check moot.
        expanded, recorded = check_resumable(expanded, args.results_dir)
    # One entry per target, not per cell: a repeated matrix asks about the same
    # images every pass, and reporting a missing image once per repetition
    # buries the list this exists to print.
    check_batch_images([t for _, targets, _, _, _ in expanded for t in targets])
    check_batch_monitor_images([test for test, _, _, _, _ in expanded])
    check_batch_pin_and_repeat([test for test, _, _, _, _ in expanded])
    check_batch_prefix_length_and_repeat([test for test, _, _, _, _ in expanded])

    # --skip-target-after-failure: a target that failed (or was cancelled) is
    # skipped for the rest of the batch, across tests; other targets continue.
    # Order the config from easy to hard (e.g. one test per peer count).
    failed_targets = set()
    for test, _targets, cells, order, seed in expanded:
        repetitions = batch_repetitions(test)
        summary_path = results_path(args.results_dir, f"{test['name']}.summary.json")
        if resume:
            completed = recorded[test['name']]
        else:
            completed = {}
            # A fresh batch is a new set of observations, so its predecessor's
            # cell results go: left behind, a later `--report` would mix two
            # runs' rows under one config.
            cleared = clear_batch_cell_results(args.results_dir, test['name'])
            if cleared:
                print("test '{0}': starting fresh, removed {1} recorded cell "
                      'result(s); use --resume or --report to keep them'.format(
                          test['name'], cleared))
        if not resume and os.path.exists(summary_path):
            # The rows of a discarded batch are replaced by its successor's
            # first cell, but a summary that then fails to write would leave
            # the previous run's document -- passes that no longer exist --
            # beside the rewritten CSV.
            os.unlink(summary_path)
        if order != 'matrix':
            # Also stored in every cell result, so a drawn seed survives a
            # batch that dies early and the sequence can be rebuilt.
            print('order: {0}'.format(describe_batch_sequence(order, seed)))
        # Written before the first cell too, so the file describes *this*
        # batch's cells from the outset rather than leaving a previous run's
        # summary in place -- a stale document claiming three passes that were
        # discarded is worse than no document. Nothing is printed yet.
        for line in publish_batch_summary(summary_path, test['name'], cells,
                                          completed, repetitions,
                                          describe=False):
            print(line)
        for cell in order_batch_cells(test['name'], cells, order, seed):
            cell_id = batch_cell_id(test['name'], cell)
            if cell_id in completed:
                print('resume: skipping recorded cell: {0}'.format(
                    batch_cell_description(cell, repetitions)))
                continue

            # **Raised, not `break`ed.** A `break` leaves only this cell loop:
            # `batch()` would finish this test normally, walk on to the next
            # test, and return -- so the process exits 0 over a truncated
            # matrix, and each remaining test's preamble would discard its
            # predecessor's results for tests that never ran. Every completed
            # cell is already on disk, so nothing is lost by unwinding.
            if stop_signal.is_set():
                print('\nstopping before {0}: {1}'.format(
                    batch_cell_description(cell, repetitions),
                    stop_signal.reason))
                raise StopRequested(stop_signal.reason)

            target_key = batch_target_key(cell)
            if target_key in failed_targets:
                print('skipping after an earlier failure of {0}: {1}'.format(
                    target_key, batch_cell_description(cell, repetitions)))
                continue
            selected_args=batch_cell_args(args,cell)
            selected_args.native_cell_id=cell_id
            try:
                completed[cell_id] = bench(selected_args)
            except CellCancelled as e:
                # Cleaned up and receipted as stopped; nothing recorded as done.
                print('cell cancelled, continuing: {0}: {1}'.format(
                    batch_cell_description(cell, repetitions), e.reason))
                if getattr(args, 'skip_target_after_failure', False):
                    failed_targets.add(target_key)
                continue
            if getattr(args, 'skip_target_after_failure', False) and row_failed(completed[cell_id]):
                failed_targets.add(target_key)
            write_batch_cell_result(args.results_dir, test['name'], cell_id,
                                    completed[cell_id], order=order, seed=seed)
            write_batch_csv(results_path(args.results_dir, f"{test['name']}.csv"),
                            batch_report_rows(test['name'], cells, completed))
            # Kept current cell by cell, like the CSV: a batch that dies in its
            # third pass should still say what its first two measured.
            for line in publish_batch_summary(summary_path, test['name'], cells,
                                              completed, repetitions,
                                              describe=False):
                print(line)

            if getattr(args, 'stop_on_failure', False) and row_failed(completed[cell_id]):
                raise StopRequested('Recorded failed batch cell; --stop-on-failure')

        results = batch_report_rows(test['name'], cells, completed)
        write_batch_csv(results_path(args.results_dir, f"{test['name']}.csv"), results)
        print_batch_report(test['name'], results, summary_path, cells, completed,
                           repetitions)
        # A test whose every cell was cancelled has no rows to draw.
        if results and not getattr(args,'defer_graphs',False):
            create_batch_graphs(results, test['name'], results_dir=args.results_dir)


def check_resumable(expanded, results_dir):
    """Refuse a `--resume` the recorded results cannot honestly continue.

    Returns the expanded tests, with a drawn shuffle seed replaced by the one
    the recorded cells ran under, and each test's recorded results.

    Every recorded result must be a cell this config lists: an edited axis,
    target, monitor or repetition count changes cell ids, and continuing would
    put rows measured under the old config beside rows measured under the new
    one. Every result must have run under the sequence this resume will
    continue: a stated seed or order edited since is refused, since the batch
    would have run two sequences with nothing naming the switch. A progress
    file from an older bgperf2 holds rows this version does not read, so it is
    refused rather than silently re-measured.
    """
    resumable = []
    recorded = {}
    for test, targets, cells, order, seed in expanded:
        name = test['name']
        legacy = results_path(results_dir, f"{name}.progress.json")
        if os.path.exists(legacy):
            sys.exit("test '{0}': {1} was written by an older bgperf2, whose rows this "
                     'version does not read. Resume it with that version, or measure '
                     'into a new --results-dir'.format(name, legacy))
        listed = {batch_cell_id(name, cell) for cell in cells}
        completed = load_batch_cell_results(results_dir, name)
        foreign = set(completed) - listed
        if foreign:
            sys.exit("test '{0}': {1} holds {2} result(s) for cells this config does "
                     'not list (an edited axis, target, monitor or repetition count '
                     'changes cell ids). Use a new --results-dir to measure the edited '
                     'config'.format(name, batch_cell_results_dir(results_dir, name),
                                     len(foreign)))
        stored = load_batch_cell_sequences(results_dir, name)
        # A result written before sequences were stored names none; it is
        # unknown, not evidence of matrix order.
        sequences = {(s.get('order'), s.get('seed')) for s in stored if s}
        unknown = len(stored) - sum(1 for s in stored if s)
        if completed and order == 'shuffle' and test.get('seed') is None:
            # A drawn seed: continue the one the recorded cells ran under.
            drawn = {s for o, s in sequences if o == 'shuffle'}
            if unknown or len(sequences) != 1 or len(drawn) != 1:
                sys.exit("test '{0}': its recorded cells do not name one shuffle "
                         'seed to continue; state `seed:` to choose the '
                         'sequence'.format(name))
            seed = drawn.pop()
            print("test '{0}': resuming shuffle seed {1}".format(name, seed))
        elif completed and sequences - {(order, seed)}:
            ran = ', '.join(sorted(describe_batch_sequence(o, s)
                                   for o, s in sequences - {(order, seed)}))
            sys.exit("test '{0}': recorded cells ran under {1}, and this config "
                     'runs {2}. Restore it, or measure into a new '
                     '--results-dir'.format(name, ran,
                                            describe_batch_sequence(order, seed)))
        resumable.append((test, targets, cells, order, seed))
        recorded[name] = completed
    return resumable, recorded


def batch_cell_args(args, cell):
    """The `bench` arguments for one batch cell, built from the cell alone."""
    t = cell['target']
    a = argparse.Namespace(**vars(args))
    a.func = bench
    if 'image' in t:
        a.image = t['image']
    else:
        a.image = None
    a.output = None
    a.target = t['name']
    a.prefix_num = cell['prefixes']
    a.neighbor_num = cell['neighbors']
    # Already per-peer: `expand_batch_cells()` applied the test's
    # `prefix_scope` when it built the cell, because the cell identity,
    # the CSV row and the artifact names all have to be the per-peer
    # count. Passing the scope through as well would divide twice.
    a.prefix_scope = 'per-peer'
    # From the cell, not from the test: the cell is what the id, the
    # row and the artifact names were built from, and reading the test
    # again here would let a config edited mid-batch run a cell under a
    # diversity its own id does not record.
    a.path_diversity = cell.get('path_diversity') or DEFAULT_PATH_DIVERSITY
    a.receivers = cell.get('receivers') or DEFAULT_RECEIVERS
    a.prefix_length = cell.get('prefix_length') or DEFAULT_PREFIX_LENGTH
    a.tester_attributes = bool(cell.get('tester_attributes'))
    # From the cell, which carries them only for a policy point; set either
    # way, so every `bench` argument exists on a cell's args. `bench()`
    # resolves them again through the same guards as the command line.
    a.policy_rules = cell.get('policy_rules') or DEFAULT_POLICY_RULES
    a.policy_match = cell.get('policy_match')
    a.policy_hit = cell.get('policy_hit')
    # From the cell for the same reason the two above are: the cell is
    # what the id, the row and the artifact names were built from.
    a.churn_prefixes = cell.get('churn_prefixes') or DEFAULT_CHURN_PREFIXES
    a.churn_bursts = cell.get('churn_bursts') or DEFAULT_CHURN_BURSTS
    a.policy_reload_blocks = (cell.get('policy_reload_blocks')
                              or DEFAULT_POLICY_RELOAD_BLOCKS)
    a.pin = cell.get('pin')
    # Read directly: `expand_batch_cells()` always sets it, from the
    # same reading of the test that `check_batch_monitor_images()`
    # checked the image for. A fallback here would be a second reading
    # of an absent key that could disagree with that check.
    a.monitor = cell['monitor']
    a.filter_test = cell['filter'] if cell['filter'] != 'None' else None
    # None for a single-pass test, so its rows, graphs and event
    # artifacts keep the names they have always had; set for every pass
    # of a repeated one, including the first, because a run named
    # `bird 2.19.2` sitting beside `bird 2.19.2 #2` reads as a
    # different thing rather than as the first of three.
    a.repetition = cell['repetition']
    a.defer_graphs = bool(cell.get('defer_graphs'))
    # read any config attribute that was specified in the yaml batch file
    a.local_address_prefix = batch_local_address_prefix(t)
    # Refused by `check_batch_test()` when true, so it is never copied.
    a.single_table = False
    for field in ['docker_network_name', 'repeat', 'file', 'target_local_address',
                    'label', 'target_local_address', 'monitor_local_address', 'target_router_id',
                    'monitor_router_id', 'target_config_file', 'filter_type','mrt_injector', 'mrt_file',
                    'tester_type', 'license_file', 'version', 'threads',
                    'tester_trace_io', 'mrt_spec', 'mrt_spec_sha256', 'generator_image', 'observer_image',
                    'mrt_skip_peers', 'exploratory']:
        # Keyed on the value, not on the key being present: a target
        # written `tester_type:` with nothing after it parses as None,
        # which is the very slip the default exists to catch, and a
        # presence test skips the default for exactly that case.
        value = t.get(field)
        setattr(a, field,
                batch_target_defaults(t).get(field) if value is None
                else value)

    for field in ['as_path_list_num', 'prefix_list_num', 'community_list_num', 'ext_community_list_num']:
        setattr(a, field, t[field]) if field in t else setattr(a, field, 0)
    return a


def print_batch_report(test_name, results, summary_path, cells, completed,
                       repetitions):
    print()
    print(stats_header())
    for stat in results:
        print(','.join(map(str, stat)))

    # Every pass's row is above; this says what they do and do not agree
    # about. The rows are never replaced by it -- a summary that hid the
    # observations behind it would be a number nobody could check. A
    # single-pass test with nothing to report prints nothing at all.
    summary_lines = publish_batch_summary(summary_path, test_name, cells,
                                          completed, repetitions)
    if summary_lines:
        print()
        for line in summary_lines:
            print(line)


def list_batch_cells(expanded):
    """Print every test's cells, in the order a batch would run them, as JSON.

    Each cell carries its `key`, the short name `--cells` accepts, beside its
    full id. A shuffled test must state `seed:`: a drawn one would list an
    order that neither a later listing nor `--resume` follows.
    """
    for test, _targets, _cells, order, _seed in expanded:
        if order == 'shuffle' and test.get('seed') is None:
            sys.exit("test '{0}': --list-cells needs `seed:` under order: shuffle; "
                     'a drawn seed would list an order no later invocation '
                     'reproduces'.format(test['name']))
    document = {'tests': []}
    for test, _targets, cells, order, seed in expanded:
        repetitions = batch_repetitions(test)
        listed = []
        for cell in order_batch_cells(test['name'], cells, order, seed):
            cell_id = batch_cell_id(test['name'], cell)
            listed.append({'key': batch_cell_key(cell_id),
                           'id': cell_id,
                           'description': batch_cell_description(cell, repetitions),
                           'ordinal': cell['ordinal'],
                           'repetition': cell['repetition']})
        document['tests'].append({'name': test['name'], 'order': order,
                                  'seed': seed, 'repetitions': repetitions,
                                  'cells': listed})
    print(json.dumps(document, indent=2, sort_keys=True))


def run_selected_batch_cells(args, expanded):
    """Run only the cells named by `--cells`, in the order they were named.

    Every key is resolved before any container starts, so a typo costs nothing.
    The caller chose which cells to run, so deciding what is left is the
    caller's. Each cell writes its result document, and every test touched is
    then reported from all the results its directory holds -- unless
    `--no-report` leaves that to a later `--report`.
    """
    index = {}
    sequences = {}
    for test, _targets, cells, order, seed in expanded:
        if order == 'shuffle' and test.get('seed') is None:
            sys.exit("test '{0}': --cells needs `seed:` under order: shuffle; a drawn "
                     'seed would be recorded for an order no invocation '
                     'follows'.format(test['name']))
        sequences[test['name']] = (order, seed)
        for cell in cells:
            index[batch_cell_key(batch_cell_id(test['name'], cell))] = (test, cell)
    unknown = [key for key in args.cells if key not in index]
    if unknown:
        sys.exit('--cells: no cell in {0} has key(s) {1}; `batch --list-cells` '
                 'prints them'.format(args.batch_config, ', '.join(unknown)))
    repeated = sorted({key for key in args.cells if args.cells.count(key) > 1})
    if repeated:
        sys.exit('--cells: key(s) named more than once: {0}'.format(', '.join(repeated)))
    selected = [index[key] for key in args.cells]
    # A recorded result is an observation, and running its cell again would
    # replace it without a trace. Re-measuring is a decision to say out loud:
    # remove the document first.
    recorded = [os.path.join(batch_cell_results_dir(args.results_dir, test['name']),
                             key + '.json')
                for key, (test, _cell) in zip(args.cells, selected)]
    recorded = [path for path in recorded if os.path.exists(path)]
    if recorded:
        sys.exit('--cells: already recorded, remove to measure again: {0}'.format(
            ', '.join(recorded)))
    tests = list({id(test): test for test, _cell in selected}.values())
    check_batch_images([cell['target'] for _test, cell in selected])
    check_batch_monitor_images(tests)
    check_batch_pin_and_repeat(tests)
    check_batch_prefix_length_and_repeat(tests)
    for test, cell in selected:
        repetitions = batch_repetitions(test)
        if stop_signal.is_set():
            print('\nstopping before {0}: {1}'.format(
                batch_cell_description(cell, repetitions), stop_signal.reason))
            raise StopRequested(stop_signal.reason)
        cell_id = batch_cell_id(test['name'], cell)
        order, seed = sequences[test['name']]
        selected_args=batch_cell_args(args,cell)
        selected_args.native_cell_id=cell_id
        try:
            row = bench(selected_args)
        except CellCancelled as e:
            print('cell cancelled, continuing: {0}: {1}'.format(
                batch_cell_description(cell, repetitions), e.reason))
            continue
        write_batch_cell_result(args.results_dir, test['name'], cell_id, row,
                                order=order, seed=seed)
        if getattr(args, 'stop_on_failure', False) and row_failed(row):
            raise StopRequested('Recorded failed batch cell; --stop-on-failure')
    if getattr(args, 'no_report', False):
        return
    touched = {test['name'] for test, _cell in selected}
    report_batch_from_cell_results(
        [entry for entry in expanded if entry[0]['name'] in touched],
        args.results_dir, getattr(args,'defer_graphs',False))


def report_batch_from_cell_results(expanded, results_dir, defer_graphs=False):
    """Rebuild each test's CSV, summary and graphs from its cell results.

    Missing cells are named, never filled. The summary already tells a pass
    that has not run from one that failed; the graphs are skipped while any
    cell is missing, since `create_graph()` pairs bar heights with labels by
    position within each group and a group short of a target would put bars
    under the wrong names.
    """
    for test, _targets, cells, _order, _seed in expanded:
        name = test['name']
        repetitions = batch_repetitions(test)
        completed = load_batch_cell_results(results_dir, name)
        missing = [cell for cell in cells
                   if batch_cell_id(name, cell) not in completed]
        if len(missing) == len(cells):
            print("test '{0}': no cell results in {1}; nothing reported".format(
                name, batch_cell_results_dir(results_dir, name)))
            continue
        results = batch_report_rows(name, cells, completed)
        write_batch_csv(results_path(results_dir, f"{name}.csv"), results)
        summary_path = results_path(results_dir, f"{name}.summary.json")
        print_batch_report(name, results, summary_path, cells, completed,
                           repetitions)
        if missing:
            print()
            print("test '{0}': {1} of {2} cell(s) have no result; graphs not "
                  'drawn:'.format(name, len(missing), len(cells)))
            for cell in missing:
                print('  missing: {0}'.format(
                    batch_cell_description(cell, repetitions)))
            stale = [path for path in batch_graph_paths(name, results_dir)
                     if os.path.exists(path)]
            if stale:
                print('  graphs already in {0} were drawn from other rows and '
                      'are not updated'.format(results_dir))
            continue
        if not defer_graphs:
            create_batch_graphs(results, name, results_dir=results_dir)


BATCH_CELL_RESULT_SCHEMA_VERSION = 1


def batch_cell_results_dir(results_dir, test_name):
    return results_path(results_dir, f"{test_name}.cells")


def write_batch_cell_result(results_dir, test_name, cell_id, row, order=None,
                            seed=None):
    """Record one cell's row in its own document, atomically.

    This is the durable record a report is built from, whichever invocation
    ran the cell. The full id is stored inside, so the file name is only an
    index and a renamed or misplaced file is caught on reading. The sequence
    the cell ran under is stored too, so a drawn seed is never lost.
    """
    directory = batch_cell_results_dir(results_dir, test_name)
    os.makedirs(directory, exist_ok=True)
    document = {'schema_version': BATCH_CELL_RESULT_SCHEMA_VERSION,
                'cell_id': cell_id, 'row': row}
    if order is not None:
        document['sequence'] = {'order': order, 'seed': seed}

    atomic_write_json(os.path.join(directory, batch_cell_key(cell_id) + '.json'),
                      document)


def load_batch_cell_results(results_dir, test_name):
    """Every recorded cell of one test, as {cell id: row}.

    A document whose schema, shape or name does not match is refused rather
    than skipped: a report quietly missing a row it was given reads as a cell
    that never ran.
    """
    directory = batch_cell_results_dir(results_dir, test_name)
    completed = {}
    for path in sorted(glob.glob(os.path.join(directory, '*.json'))):
        with open(path, 'r') as f:
            document = json.load(f)
        if not isinstance(document, dict):
            raise ValueError('unsupported or malformed batch cell result: {0}'.format(path))
        cell_id = document.get('cell_id')
        if (document.get('schema_version') != BATCH_CELL_RESULT_SCHEMA_VERSION
                or not isinstance(cell_id, str) or 'row' not in document
                or os.path.basename(path) != batch_cell_key(cell_id) + '.json'):
            raise ValueError('unsupported or malformed batch cell result: {0}'.format(path))
        completed[cell_id] = document['row']
    return completed


def load_batch_cell_sequences(results_dir, test_name):
    """The sequence each recorded cell ran under; `{}` for one that names none."""
    directory = batch_cell_results_dir(results_dir, test_name)
    sequences = []
    for path in sorted(glob.glob(os.path.join(directory, '*.json'))):
        with open(path, 'r') as f:
            document = json.load(f)
        sequences.append(document.get('sequence') or {})
    return sequences


def clear_batch_cell_results(results_dir, test_name):
    """Remove one test's recorded cell results; return how many there were."""
    directory = batch_cell_results_dir(results_dir, test_name)
    results = glob.glob(os.path.join(directory, '*.json'))
    for path in results + glob.glob(os.path.join(directory, '*.tmp')):
        os.unlink(path)
    return len(results)


def batch_target_key(cell):
    '''One configuration across a batch: its label, else name and version.'''
    target = cell['target']
    return target.get('label') or '{0} {1}'.format(target['name'], target.get('version') or '').strip()


def batch_cell_description(cell, repetitions=1):
    target = cell['target']
    version = target.get('version')
    target_name = target.get('label') or target['name']
    if version and version not in target_name:
        target_name = '{0} {1}'.format(target_name, version)
    described = '{0}, peers={1}, prefixes={2}, filter={3}'.format(
        target_name, cell['neighbors'], cell['prefixes'], cell['filter'])
    diversity = cell.get('path_diversity') or DEFAULT_PATH_DIVERSITY
    if diversity != DEFAULT_PATH_DIVERSITY:
        # Named only when it is not the disjoint workload, so every existing
        # printed line and every summary description is unchanged.
        described = '{0}, paths per prefix={1}'.format(described, diversity)
    receivers = cell.get('receivers') or DEFAULT_RECEIVERS
    if receivers != DEFAULT_RECEIVERS:
        described = '{0}, receivers={1}'.format(described, receivers)
    prefix_length = cell.get('prefix_length') or DEFAULT_PREFIX_LENGTH
    if prefix_length != DEFAULT_PREFIX_LENGTH:
        described = '{0}, prefix length=/{1}'.format(described, prefix_length)
    if cell.get('tester_attributes'):
        described = '{0}, tester attributes'.format(described)
    if cell.get('policy_rules'):
        described = '{0}, policy={1} {2} {3}'.format(
            described, cell['policy_rules'], cell['policy_match'],
            cell['policy_hit'])
    churn_prefixes = cell.get('churn_prefixes') or DEFAULT_CHURN_PREFIXES
    if churn_prefixes != DEFAULT_CHURN_PREFIXES:
        described = '{0}, churn={1}x{2}'.format(
            described, churn_prefixes,
            cell.get('churn_bursts') or DEFAULT_CHURN_BURSTS)
    reload_blocks = (cell.get('policy_reload_blocks')
                     or DEFAULT_POLICY_RELOAD_BLOCKS)
    if reload_blocks != DEFAULT_POLICY_RELOAD_BLOCKS:
        described = '{0}, policy reload={1} block(s)'.format(
            described, reload_blocks)
    if cell.get('pin'):
        described = '{0}, pin={1}'.format(described, cell['pin'])
    monitor = cell_monitor(cell)
    if monitor != UNMARKED_MONITOR:
        described = '{0}, monitor={1}'.format(described, monitor)
    if repetitions > 1:
        described = '{0}, repetition {1}/{2}'.format(
            described, cell['repetition'], repetitions)
    return described


def fsync_directory(path):
    """Make a rename in `path` durable, not merely ordered.

    `os.replace()` orders the rename against the data already fsynced into the
    temp file, so a reader never sees a half-written document. It does not make
    the *directory entry* durable: on a hard termination -- a host being shut
    down is one -- the entry can still point at the old
    file, or at neither. One `fsync` on the containing directory closes that,
    and it is the whole difference between a checkpoint and a document that
    was probably written.

    Best-effort by design. A directory fsync is not portable (it raises on
    Windows, and some filesystems refuse it), and a checkpoint that *raised*
    where it used to succeed would cost the very run it exists to protect.
    """
    try:
        fd = os.open(path or '.', os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path, write):
    temp_path = '{0}.tmp'.format(path)
    try:
        with open(temp_path, 'w') as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
        fsync_directory(os.path.dirname(os.path.abspath(path)))
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def sweep_stale_temp_files(directory):
    """Remove `*.tmp` left beside a durable document by an interrupted write.

    `atomic_write()` cleans its temp file in a `finally`, which a `SIGKILL`
    never reaches -- so a hard termination leaves one behind, and nothing
    removed it. Harmless in itself (nothing reads them, and the next write to
    the same document truncates), but it is the visible trace of an interrupted
    write, and a resumed batch that carries one looks exactly as clean as one
    that was never interrupted.

    Returns what it removed, so a resumed run can *say* it was interrupted
    rather than quietly tidying the evidence away. Best-effort: a file that
    vanishes underneath this, or a directory that cannot be listed, is not
    worth failing a run for.

    Only `<results>/*.tmp` and `<results>/<test>.cells/*.tmp` -- never a
    bench work directory, whose files belong to containers that may still be
    running.
    """
    swept = []
    try:
        names = sorted(glob.glob(os.path.join(directory, '*.tmp'))
                       + glob.glob(os.path.join(directory, '*.cells', '*.tmp')))
    except OSError:
        return swept
    for name in names:
        try:
            os.unlink(name)
        except OSError:
            continue
        swept.append(os.path.relpath(name, directory))
    return swept


def atomic_write_json(path, document):
    def write(f):
        json.dump(document, f, indent=2, sort_keys=True)
        f.write('\n')
    atomic_write(path, write)


def write_batch_csv(path, results):
    def write(f):
        f.write(stats_header() + '\n')
        for stat in results:
            f.write(','.join(map(str, stat)) + '\n')
    atomic_write(path, write)

# stat_index values are positions in the row built by create_output_stats();
# changing that row's layout silently mislabels every graph below.
BATCH_GRAPHS = [
        ('total time', 11, 'total_time', 'seconds'),
        ('elapsed', 8, 'elapsed', 'seconds'),
        # index 7 is monitor_wait_time -- the wait for the monitor's session to
        # the target to establish. This plotted index 9 (first-received time)
        # under the 'neighbor' label, which is a different measurement.
        ('neighbor', 7, 'neighbor', 'seconds'),
        ('route reception', 10, 'route_reception', 'seconds'),
        ('max cpu', 12, 'max_cpu', '%'),
        ('max mem', 13, 'max_mem', 'GB'),
        ('min idle', 14, 'min_idle', '%'),
        ('min free mem', 15, 'min_free', 'GB'),
        ('tester errors', 20, 'tester_error', 'errors'),
        ('prefixes at monitor', 6, 'monitor_prefixes', 'seconds'),
]


# Cost against rule count (policy phase 1), drawn only for a test with
# policy cells. Read by column name, not by position.
BATCH_POLICY_GRAPHS = [
        ('convergence against policy rules', 'elapsed (s)', 'policy_elapsed',
         'seconds'),
        ('max cpu against policy rules', 'max cpu %', 'policy_max_cpu', '%'),
        ('max mem against policy rules', 'max mem (GB)', 'policy_max_mem', 'GB'),
]


def batch_policy_graph_series(results, column):
    '''One line per target, workload, match type and hit position: `{label:
    [(rules, value), ...]}` sorted by rule count, `{}` without a policy row.

    A workload's `0` baseline is the first point of every line drawn for it,
    since it is the attributes-only run each of them is read against. The
    passes of a repeated test are one line, at the median of the passes each
    point has: `run_name()`'s ` #N` is what tells them apart, and is dropped.

    Nothing absent is drawn as a zero -- a gap says the point was not
    measured, which a zero would deny. So a failed row is left out, and so
    is a value `unsampled_row_values()` names as a dead sampler's sentinel,
    and a row not of the header's width, which this cannot read by name.
    '''
    header = [f.strip() for f in stats_header().split(',')]
    at = {key: header.index(key) for key in (
        'name', 'peers', 'prefixes per peer', 'filters', 'failed',
        'policy rules', 'policy match', 'policy hit', column)}
    unsampled = unsampled_row_values().get(column)
    baselines, lines = {}, {}
    for row in results:
        if len(row) != len(header) or row[at['failed']] == 'FAILED':
            continue
        value = float(row[at[column]])
        if unsampled is not None and value == float(unsampled):
            continue
        name = re.sub(r' #\d+$', '', str(row[at['name']]))
        workload = (name, str(row[at['peers']]),
                    str(row[at['prefixes per peer']]), row[at['filters']])
        rules = int(row[at['policy rules']] or 0)
        if not rules:
            baselines.setdefault(workload, []).append(value)
            continue
        line = lines.setdefault(
            workload + (row[at['policy match']], row[at['policy hit']]), {})
        line.setdefault(rules, []).append(value)
    series = {}
    for (name, peers, prefixes, filter_test, match, hit), points in lines.items():
        workload = (name, peers, prefixes, filter_test)
        if workload in baselines:
            points = {**points, 0: baselines[workload]}
        label = '{0} {1} {2}, {3}n_{4}p{5}'.format(
            name, match, hit, peers, prefixes,
            '_{0}'.format(filter_test) if filter_test else '')
        series[label] = sorted((rules, statistics.median(values))
                               for rules, values in points.items())
    return series


POLICY_LINE_STYLES = ('-', '--', ':', '-.')


def batch_policy_line_styles(count):
    '''`(colour, linestyle)` for each of `count` lines, every pair distinct up
    to 40 lines. Matplotlib's default cycle has ten colours, so an eleventh
    line reused the first one's colour and the legend could not tell them
    apart -- the 2026-11-27 qualification's `/24` matrix draws twelve. The line style changes each
    time the colours run out.'''
    return [('C{0}'.format(i % 10),
             POLICY_LINE_STYLES[(i // 10) % len(POLICY_LINE_STYLES)])
            for i in range(count)]


def create_batch_policy_graphs(results, name, results_dir=DEFAULT_RESULTS_DIR):
    for title, column, suffix, ylabel in BATCH_POLICY_GRAPHS:
        series = batch_policy_graph_series(results, column)
        if not series:
            return
        plt.figure()
        styles = batch_policy_line_styles(len(series))
        for (label, points), (colour, linestyle) in zip(series.items(), styles):
            plt.plot([x for x, _ in points], [y for _, y in points],
                     marker='o', color=colour, linestyle=linestyle, label=label)
        plt.xlabel('policy rules')
        plt.ylabel(ylabel)
        plt.title(title)
        plt.legend()
        plt.savefig(results_path(results_dir, f"bgperf_{name}_{suffix}.png"))
        plt.close()


def batch_graph_paths(name, results_dir=DEFAULT_RESULTS_DIR):
    suffixes = ([suffix for _test_name, _stat_index, suffix, _ylabel in BATCH_GRAPHS]
                + [suffix for _title, _column, suffix, _ylabel in BATCH_POLICY_GRAPHS])
    return [os.path.join(results_dir or DEFAULT_RESULTS_DIR, f"bgperf_{name}_{suffix}.png")
            for suffix in suffixes]


def create_batch_graphs(results, name, results_dir=DEFAULT_RESULTS_DIR):
    for test_name, stat_index, suffix, ylabel in BATCH_GRAPHS:
        create_graph(results, test_name=test_name, stat_index=stat_index,
                     test_file=f"bgperf_{name}_{suffix}.png", ylabel=ylabel,
                     results_dir=results_dir)
    create_batch_policy_graphs(results, name, results_dir=results_dir)

def mem_human(v):
    if v > 1024 * 1024 * 1024:
        return '{0:.2f}GB'.format(float(v) / (1024 * 1024 * 1024))
    elif v > 1024 * 1024:
        return '{0:.2f}MB'.format(float(v) / (1024 * 1024))
    elif v > 1024:
        return '{0:.2f}KB'.format(float(v) / 1024)
    else:
        return '{0:.2f}B'.format(float(v))

def get_hardware_info():
    cores = os.cpu_count()
    mem = virtual_memory().total
    return cores, mem

def gen_conf(args):
    ''' This creates the scenario.yml that other things need to read to produce device config
    '''
    neighbor_num = args.neighbor_num
    prefix = args.prefix_num
    as_path_list = args.as_path_list_num
    prefix_list = args.prefix_list_num
    community_list = args.community_list_num
    ext_community_list = args.ext_community_list_num
    tester_type = args.tester_type
    # Validated at every entry point rather than here, exactly as
    # `prefix_scope` is: this reads what was asked for and
    # `path_diversity_groups()` refuses to do the arithmetic if it is not a
    # number the fleet can be dealt into.
    diversity = getattr(args, 'path_diversity', None) or DEFAULT_PATH_DIVERSITY
    receivers = getattr(args, 'receivers', None) or DEFAULT_RECEIVERS
    # Validated at every entry point too, for the same reason: this reads what
    # was asked for, and `split_churn_paths()` refuses to cut a block it cannot
    # take out of a peer's list.
    churn_prefixes = (getattr(args, 'churn_prefixes', None)
                      or DEFAULT_CHURN_PREFIXES)


    local_address_prefix = netaddr.IPNetwork(args.local_address_prefix)

    if args.target_local_address:
        target_local_address = netaddr.IPAddress(args.target_local_address)
    else:
        target_local_address = local_address_prefix.broadcast - 1

    if args.monitor_local_address:
        monitor_local_address = netaddr.IPAddress(args.monitor_local_address)
    else:
        monitor_local_address = local_address_prefix.ip + 2

    if args.target_router_id:
        target_router_id = netaddr.IPAddress(args.target_router_id)
    else:
        target_router_id = target_local_address

    if args.monitor_router_id:
        monitor_router_id = netaddr.IPAddress(args.monitor_router_id)
    else:
        monitor_router_id = monitor_local_address

    filter_test = args.filter_test if 'filter_test' in args else None
    
    conf = {}
    conf['local_prefix'] = str(local_address_prefix)
    conf['target'] = {
        'as': 1000,
        'router-id': str(target_router_id),
        'local-address': str(target_local_address),
    }
    if getattr(args, 'threads', None):
        conf['target']['threads'] = args.threads

    if args.license_file:
        conf['target']['license_file'] = args.license_file

    if args.target_config_file:
        conf['target']['config_path'] = args.target_config_file
    
    if filter_test:
        conf['target']['filter_test'] = filter_test
        print(f"FILTERING: {filter_test}")

    conf['monitor'] = {
        'as': 1001,
        'router-id': str(monitor_router_id),
        'local-address': str(monitor_local_address),
        # What the target re-advertises, which is one best path per distinct
        # prefix -- `groups * p`, not the `n * p` paths the fleet offers. At
        # the default diversity there is one group per peer and this is the
        # `n * p` it has always been.
        'check-points': [prefix * path_diversity_groups(neighbor_num,
                                                        diversity)],
    }

    mrt_injector = tester_type if tester_type in MRT_TESTER_TYPES else None

    if mrt_injector:
        conf['monitor']['check-points'] = [prefix]

    # bird seems to reject several handfuls of routes
    conf['monitor']['check-points'][0] = int(conf['monitor']['check-points'][0] * 0.99)

    it = netaddr.iter_iprange('90.0.0.0', '100.0.0.0')

    conf['policy'] = {}

    assignment = []

    if prefix_list > 0:
        name = 'p1'
        conf['policy'][name] = {
            'match': [{
                'type': 'prefix',
                'value': list('{0}/32'.format(ip) for ip in islice(it, prefix_list)),
            }],
        }
        assignment.append(name)

    if as_path_list > 0:
        name = 'p2'
        conf['policy'][name] = {
            'match': [{
                'type': 'as-path',
                'value': list(range(10000, 10000 + as_path_list)),
            }],
        }
        assignment.append(name)

    if community_list > 0:
        name = 'p3'
        conf['policy'][name] = {
            'match': [{
                'type': 'community',
                'value': list('{0}:{1}'.format(int(i/(1<<16)), i%(1<<16)) for i in range(community_list)),
            }],
        }
        assignment.append(name)

    if ext_community_list > 0:
        name = 'p4'
        conf['policy'][name] = {
            'match': [{
                'type': 'ext-community',
                'value': list('rt:{0}:{1}'.format(int(i/(1<<16)), i%(1<<16)) for i in range(ext_community_list)),
            }],
        }
        assignment.append(name)

    neighbors = {}
    configured_neighbors_cnt = 0
    # Where the receiver addresses start. Tracked as the loop runs rather than
    # read off the leaked loop variable afterwards, and continued from rather
    # than allocated in a region of its own: continuing means a receiver cannot
    # collide with a peer whatever the peer count, and its AS number
    # (`1000 + i`) is distinct by the same construction. A separate region
    # would only be safe until somebody ran enough peers to reach it, which is
    # exactly the kind of collision that shows up as a daemon quietly refusing
    # one session.
    next_index = 3
    for i in range(3, neighbor_num+3+2):
        next_index = i + 1
        if configured_neighbors_cnt == neighbor_num:
            break
        curr_ip = local_address_prefix.ip + i
        if curr_ip in [target_local_address, monitor_local_address]:
            print(('skipping tester\'s neighbor with IP {} because it collides with target or monitor'.format(curr_ip)))
            continue
        router_id = str(local_address_prefix.ip + i)
        neighbors[router_id] = {
            'as': 1000 + i,
            'router-id': router_id,
            'local-address': router_id,
            # Keyed on the count of configured neighbours rather than on
            # `i`, which skips the target's and monitor's addresses: an
            # off-by-one there would put one group's peers either side of a
            # block boundary and quietly change how many competing paths each
            # prefix gets. The one-argument form at the default diversity
            # renders exactly the scenario body it always has.
            'paths': ('${{gen_paths({0})}}'.format(prefix)
                      if diversity == DEFAULT_PATH_DIVERSITY
                      else '${{gen_paths({0}, {1})}}'.format(
                          prefix, configured_neighbors_cnt // diversity)),
            'count': prefix,
            'check-points': prefix,
            'filter': {
                args.filter_type: assignment,
            },
        }
        # Written only when a burst was asked for, so a scenario generated
        # without churn is byte-identical to the one this has always produced.
        # It is per-neighbour rather than global because the split is made from
        # each peer's own path list: under `--path-diversity` a group shares
        # one list, so the same tail is churned by every peer in it and the
        # target loses the prefix rather than falling back to a surviving path.
        if churn_prefixes:
            neighbors[router_id]['churn-prefixes'] = churn_prefixes
        configured_neighbors_cnt += 1

    # Per-block attributes for policy phase 1, written only when asked for so
    # every other scenario stays byte-identical. Only a BIRD generator can
    # carry them, and only on disjoint slices with one static protocol per
    # block: shared groups would give one prefix two blocks' attributes, and a
    # churn block would cut across the policy's blocks.
    if getattr(args, 'tester_attributes', False):
        if tester_type != 'bird':
            raise ValueError('policy attributes need the BIRD generator, got '
                             '{0!r}'.format(tester_type))
        if diversity != DEFAULT_PATH_DIVERSITY or churn_prefixes:
            raise ValueError('policy attributes cannot be combined with '
                             '--path-diversity or churn')
        for router_id, blocks in scenario_policy_blocks(
                neighbors, prefix).items():
            neighbors[router_id]['policy-blocks'] = blocks

    # The generated import policy (policy phase 1). The scenario carries its
    # arguments, and the target rebuilds the rules from them. Every checkpoint
    # becomes the policy's expected accepted count (workload-controls invariants): the
    # configured counts would leave every policy run short of its checkpoint.
    # The monitor's is exact, without the 0.99 allowance above, because the
    # run's count guard compares the final count to it exactly. Each
    # neighbour keeps its offered count as `offered-check-point`, for the
    # pre-policy `received` counter, which a policy does not shorten.
    #
    # The walk's exclusions are computed here, once, and rendered below: a
    # prefix rule names the walk's own addresses, so the two must skip exactly
    # the same space. Only a shorter walk is told what to skip: the /32
    # preamble takes no exclusions, and parsing addresses for it would add a
    # failure every historical run never had. The peering subnet, and any
    # target or monitor address set explicitly outside it, are excluded so
    # that no route covers the next hop of a session the run depends on.
    prefix_length = (getattr(args, 'prefix_length', None)
                     or DEFAULT_PREFIX_LENGTH)
    exclude = (() if prefix_length == DEFAULT_PREFIX_LENGTH
               else walk_exclusions(local_address_prefix,
                                    run_peering_addresses(args)))
    policy_rules = getattr(args, 'policy_rules', None) or DEFAULT_POLICY_RULES
    if policy_rules:
        if not getattr(args, 'tester_attributes', False):
            raise ValueError('an import policy needs the generator attributes; '
                             'resolve it with resolve_import_policy_args()')
        conf['target'][IMPORT_POLICY_KEY] = scenario_import_policy(
            policy_rules, args.policy_match, args.policy_hit, neighbor_num,
            prefix, prefix_length, exclude)
        expected = policy_expected_counts(policy_rules, neighbor_num, prefix)
        for neighbor in neighbors.values():
            neighbor['offered-check-point'] = neighbor['check-points']
            neighbor['check-points'] = expected.accepted_per_peer[0]
        conf['monitor']['check-points'] = [expected.accepted]

    # Export fan-out: sessions the target advertises its table to and which
    # announce nothing back. They are a top-level key rather than entries in
    # `conf['testers']`, which is what keeps them from being route sources --
    # `get_test_counts()` reads the testers, so a receiver is never waited on
    # for a table it will never send -- and rather than extra monitors, since
    # the monitor is the single instrument every published timing is read from
    # and a second one would be a second, unlabelled `recved` series.
    #
    # The monitor's check-point is not touched here: it counts the distinct
    # prefixes the generators offer, and a receiver offers none.
    if receivers:
        conf['receivers'] = []
        for _ in range(receivers):
            while (local_address_prefix.ip + next_index) in [
                    target_local_address, monitor_local_address]:
                print(('skipping receiver with IP {} because it collides with '
                       'target or monitor'.format(
                           local_address_prefix.ip + next_index)))
                next_index += 1
            router_id = str(local_address_prefix.ip + next_index)
            conf['receivers'].append({
                'as': 1000 + next_index,
                'router-id': router_id,
                'local-address': router_id,
            })
            next_index += 1

    print(f"Tester Type: {tester_type}")
    if tester_type == 'exa' or tester_type == 'bird':
        conf['testers'] = [{
            'name': 'tester',
            'type': tester_type,
            'neighbors': neighbors,
        }]
    else:
        conf['testers'] = neighbor_num*[None]
        
        mrt_file = args.mrt_file 
        if not mrt_file:
            print("Need to provide an mrtfile to send")
            exit(1)
        for i in range(neighbor_num):
            router_id = str(local_address_prefix.ip + i+3)
            conf['testers'][i] = {
                'name': f'mrt-injector{i}',
                'type': 'mrt',
                'mrt_injector': mrt_injector,
                'mrt-index': i,
                'trace-io': bool(getattr(args, 'tester_trace_io', False)),
                'neighbors': {
                    router_id: {
                        'as': 1000+i+3,
                        'local-address': router_id,
                        'router-id': router_id,
                        'mrt-file': mrt_file,
                        'only-best': True,
                        'count': prefix,
                        'check-points': int(conf['monitor']['check-points'][0])

                    }
                }
            }

    yaml.Dumper.ignore_aliases = lambda *args : True
    # `prefix_length` and `exclude` were resolved above, beside the policy.
    # The length is validated at every entry point, as the diversity is; this
    # reads what was asked for.
    return (gen_mako_macro(prefix_length, exclude)
            + yaml.dump(conf, default_flow_style=False))


def check_generator_matches_workload(args):
    """Refuse a generator and a workload that do not go together, both ways.

    Each direction fails differently and neither was refused here. With
    `--mrt-file` and a synthetic generator the run is *quietly wrong*: `-t
    frr_c -n 10 -p 1050000 --mrt-file rib.mrt` with `-g bgpdump2` forgotten
    offers 10.5M synthetic routes against a check-point of `n * p * 0.99`,
    converges, and publishes a row that reads like the MRT run it is not.

    With an MRT generator and no file it is loud but *late*: `gen_conf()` ends
    at a bare `exit(1)`, and by then `bench()` has run
    `remove_target_containers()`, `remove_old_containers()` and `rmtree()` over
    the config directory -- the previous run's containers and logs, which this
    repository keeps deliberately so a failure can be investigated. That is
    what the guards above the teardown are for, and this belongs with them.
    """
    tester = getattr(args, 'tester_type', None)
    mrt_file = getattr(args, 'mrt_file', None)
    named = mrt_keys_without_an_mrt_generator(tester, mrt_file)
    if named:
        sys.exit(
            '--mrt-file is set and -g/--tester-type is {0!r}, which '
            'synthesises prefixes and never reads it. Use one of {1}'.format(
                tester, ', '.join(MRT_TESTER_TYPES)))
    if tester in MRT_TESTER_TYPES and not mrt_file:
        sys.exit(
            '-g/--tester-type is {0!r}, which plays back an MRT file, and no '
            '--mrt-file was given'.format(tester))


POLICY_LIST_FIELDS = ('as_path_list_num', 'prefix_list_num', 'community_list_num',
                      'ext_community_list_num')


def check_target_workload(args):
    """Reject unsupported adapter controls before config writes or teardown."""
    target = getattr(args, 'target', None)
    # openbgp's adapter has no policy generator (its filter functions are
    # stubs), so -a/-e/-c/-x crashed in write_config() with `write() argument
    # must be str, not None`, after the previous run's containers were
    # removed. Found by the type-baseline sample (static-checks S7).
    if target == 'openbgp' and any(
            getattr(args, field, 0) not in (None, 0) for field in POLICY_LIST_FIELDS):
        sys.exit('openbgp does not support policy lists '
                 '(-a/-e/-c/-x and their batch keys)')
    if target not in ('rustbgpd', 'holo', 'zebra-rs', 'bio-routing', 'maghemite'):
        return
    if (getattr(args, 'filter_test', None) not in (None, 'None')
            or getattr(args, 'threads', None) is not None
            or any(getattr(args, field, 0) not in (None, 0) for field in POLICY_LIST_FIELDS)
            or getattr(args, 'file', None)
            or getattr(args, 'target_config_file', None)):
        sys.exit(f'{target} supports permit-all IPv4 loading without filters, '
                 'thread overrides or custom configuration/scenario files')


def config(args):
    check_target_workload(args)
    try:
        refuse_single_table(getattr(args, 'single_table', False),
                            '-s/--single-table')
    except ValueError as e:
        sys.exit(str(e))
    # A policy is rendered per target and `config` names none; and the file it
    # writes is for `bench -f`, which refuses a scenario carrying a policy.
    # Refused rather than dropped, so the file never looks like a policy run's.
    refuse_import_policy_flags(args, 'config writes a scenario for bench -f, '
                                     'which cannot carry a policy in phase 1')
    # The same guard `bench()` applies, and this is the path that most needs
    # it: `bench -f` deliberately skips the check on the reasoning that a
    # scenario file states its own neighbours, so a scenario stating *none* --
    # `check-points: [0]` and no testers, satisfied at zero routes -- passes
    # straight through. The tool that would have produced that file is this
    # one.
    for flag, value in (('-n/--neighbor-num', args.neighbor_num),
                        ('-p/--prefix-num', args.prefix_num)):
        if not _is_positive_count(value):
            sys.exit('{0} must be a whole number of 1 or more, got {1!r}'.format(
                flag, value))
    check_generator_matches_workload(args)
    try:
        args.receivers = resolve_receivers(getattr(args, 'receivers', None))
    except ValueError as e:
        sys.exit(str(e))
    try:
        args.path_diversity = resolve_path_diversity(
            getattr(args, 'path_diversity', None), args.neighbor_num,
            getattr(args, 'tester_type', None),
            getattr(args, 'prefix_scope', None))
    except ValueError as e:
        sys.exit(str(e))
    try:
        args.prefix_num = resolve_prefix_scope(
            getattr(args, 'prefix_scope', None), args.neighbor_num,
            args.prefix_num, getattr(args, 'tester_type', None))
    except ValueError as e:
        sys.exit(str(e))
    try:
        check_local_address_prefix(getattr(args, 'local_address_prefix', None),
                                   run_peering_addresses(args))
    except ValueError as e:
        sys.exit(str(e))
    # After the scope and the diversity, as in `bench()`: the capacity it
    # checks is blocks times the resolved per-peer count.
    try:
        args.prefix_length = resolve_prefix_length(
            getattr(args, 'prefix_length', None),
            getattr(args, 'tester_type', None),
            path_diversity_groups(args.neighbor_num, args.path_diversity)
            * args.prefix_num,
            getattr(args, 'local_address_prefix', None),
            getattr(args, 'prefix_list_num', 0),
            getattr(args, 'filter_test', None),
            run_peering_addresses(args))
    except ValueError as e:
        sys.exit(str(e))
    # After the scope for the reason `bench()` puts it there: the block is
    # taken out of each peer's own list, and the scope decides how long that
    # list is.
    try:
        args.churn_prefixes, args.churn_bursts = resolve_churn(
            getattr(args, 'churn_prefixes', None),
            getattr(args, 'churn_bursts', None),
            args.neighbor_num, args.prefix_num,
            getattr(args, 'tester_type', None),
            getattr(args, 'filter_test', None))
    except ValueError as e:
        sys.exit(str(e))
    try:
        args.tester_attributes = resolve_tester_attributes_args(args)
    except ValueError as e:
        sys.exit(str(e))
    conf = gen_conf(args)

    with open(args.output, 'w') as f:
        f.write(conf)

def create_args_parser(main=True):
    parser = ArgumentParser(description='BGP performance measuring tool')
    parser.add_argument('-b', '--bench-name', default='bgperf2')
    parser.add_argument('-d', '--dir', default='/var/tmp')
    s = parser.add_subparsers()
    from native_diagnostics import add_parser as add_diagnostics_parser
    add_diagnostics_parser(s, sys.modules[__name__])
    parser_doctor = s.add_parser('doctor', help='check env')
    parser_doctor.set_defaults(func=doctor)

    parser_images = s.add_parser('images', help='list daemon versions and which are built')
    parser_images.set_defaults(func=images)

    parser_verify = s.add_parser(
        'verify', help='start each built image and check it reports its own version')
    parser_verify.add_argument('-t', '--target', action='append', choices=sorted(BUILDABLE_IMAGES),
                               help='check only this image; repeatable. default: all built images')
    parser_verify.add_argument('--versions', type=str,
                               help='comma-separated versions to check instead of every built one; '
                                    'requires -t')
    parser_verify.set_defaults(func=verify)

    parser_dockerfile = s.add_parser('dockerfile',
                                     help='print the Dockerfile a version would build')
    parser_dockerfile.add_argument('image', choices=sorted(BUILDABLE_IMAGES))
    parser_dockerfile.add_argument('--version', type=str,
                                   help='version to render; default: the unversioned build')
    parser_dockerfile.set_defaults(func=dockerfile)

    parser_prepare = s.add_parser('prepare', help='prepare env')
    parser_prepare.add_argument('-f', '--force', action='store_true', help='build even if the container already exists')
    parser_prepare.add_argument('-n', '--no-cache', action='store_true')
    parser_prepare.add_argument('-t', '--target', action='append', choices=sorted(BUILDABLE_IMAGES),
                                help='build only this image; repeatable. default: all of them')
    parser_prepare.add_argument('--versions', type=str,
                                help='comma-separated versions to build instead of the daemon\'s '
                                     'default list; requires -t')
    parser_prepare.set_defaults(func=prepare)

    parser_update = s.add_parser('update', help='rebuild bgp docker images')
    parser_update.add_argument('image', choices=sorted(BUILDABLE_IMAGES) + ['all'])
    parser_update.add_argument('--version', type=str,
                               help='daemon version to build, e.g. 10.1 for FRR or 2.19.2 for '
                                    'BIRD; tagged as <image>:<version> and selectable with '
                                    '`bench --version`')
    parser_update.add_argument('--versions', type=str,
                               help='comma-separated list of versions to build in one go')
    parser_update.add_argument('-c', '--checkout', default=None,
                               help='raw git ref to build into the default (unversioned) tag')
    parser_update.add_argument('-n', '--no-cache', action='store_true')
    parser_update.set_defaults(func=update)

    def add_gen_conf_args(parser):
        parser.add_argument('-n', '--neighbor-num', default=100, type=int)
        parser.add_argument('-p', '--prefix-num', default=100, type=int)
        parser.add_argument('-l', '--filter-type', choices=['in', 'out'], default='in')
        parser.add_argument('-a', '--as-path-list-num', default=0, type=int)
        parser.add_argument('-e', '--prefix-list-num', default=0, type=int)
        parser.add_argument('-c', '--community-list-num', default=0, type=int)
        parser.add_argument('-x', '--ext-community-list-num', default=0, type=int)
        # Kept only so a run asking for it is told why, rather than being
        # met by argparse's bare `unrecognized arguments`.
        parser.add_argument('-s', '--single-table', action='store_true',
                            help='refused: no target implements it (bgperf2-0ma)')
        parser.add_argument('--prefix-length', type=int,
                            default=DEFAULT_PREFIX_LENGTH,
                            help='length of every synthetic prefix. 32 (the '
                                 'default, and what bgperf has always '
                                 'generated) walks host routes up from '
                                 '100.0.0.0 exactly as before. 24 walks '
                                 'public unicast space from 1.0.0.0, skipping '
                                 'special-purpose ranges and the peering '
                                 'subnet. BIRD generator only')
        parser.add_argument('--tester-attributes', action='store_true',
                            help='have the BIRD generator send each quarter '
                                 'of every peer\'s prefixes with its own '
                                 'AS path and communities, the attributes '
                                 'the generated import policy matches on. '
                                 'No policy is put on the target, so this '
                                 'measures what carrying them costs. Refused '
                                 'with churn, --path-diversity, filter_test, '
                                 '--policy-reload-blocks, -a/-e/-c/-x, -f and -r')
        parser.add_argument('--policy-rules', type=int,
                            default=DEFAULT_POLICY_RULES,
                            help='put a generated import policy of this many '
                                 'rules on the target (0, the default, puts '
                                 'none). Turns on --tester-attributes, and '
                                 'needs --policy-match and --policy-hit. A '
                                 'quarter of every peer\'s prefixes is '
                                 'rejected, and the run is marked FAILED '
                                 'unless the monitor receives exactly the '
                                 'rest. BIRD and '
                                 'frr_c targets only; `bench` only')
        parser.add_argument('--policy-match', choices=POLICY_MATCHES,
                            help='what every policy rule matches on')
        parser.add_argument('--policy-hit', choices=POLICY_HITS,
                            help='which rule the accepted routes meet: first, '
                                 'last, or miss (no rule matches and the '
                                 'default action decides)')
        parser.add_argument('--prefix-scope', choices=PREFIX_SCOPES,
                            default='per-peer',
                            help='how to read --prefix-num. per-peer (the '
                                 'default, and what bgperf has always meant) '
                                 'gives every peer that many prefixes, so the '
                                 'table is peers x prefixes. total reads it as '
                                 'the whole table and splits it evenly across '
                                 'the peers, which is how to raise the session '
                                 'count without also raising the route count. '
                                 'Must divide exactly, and does not apply to '
                                 'the MRT testers, where -p is already the '
                                 'whole table')
        parser.add_argument('--receivers', type=int, default=DEFAULT_RECEIVERS,
                            help='extra receive-only sessions the target '
                                 'exports its table to, beside the monitor. '
                                 'They announce nothing, so the table and the '
                                 'ingress side of the run are unchanged by how '
                                 'many there are -- what grows is the export '
                                 'work: one more RIB-out to build and one more '
                                 'set of updates to encode and send. Default '
                                 '0, which is every run bgperf has made')
        parser.add_argument('--path-diversity', type=int,
                            default=DEFAULT_PATH_DIVERSITY,
                            help='how many peers announce each block of '
                                 'prefixes. 1 (the default, and what bgperf '
                                 'has always generated) gives every peer its '
                                 'own block, so the peers are disjoint and the '
                                 'target never selects between competing '
                                 'paths. Above 1 the peers are dealt into '
                                 'groups of that size and each group announces '
                                 'one shared block, so the fleet offers '
                                 'peers x prefixes paths for '
                                 '(peers / diversity) x prefixes distinct '
                                 'prefixes. Must divide the peer count '
                                 'exactly, and does not apply to the MRT '
                                 'testers or under --prefix-scope total')
        parser.add_argument('--churn-prefixes', type=int,
                            default=DEFAULT_CHURN_PREFIXES,
                            help='how many of each peer\'s prefixes to '
                                 'withdraw and re-announce once the table has '
                                 'converged. 0 (the default, and every run '
                                 'bgperf has made) means the run ends at '
                                 'convergence, so nothing here has ever '
                                 'measured a loaded table changing. The block '
                                 'is the tail of each peer\'s own prefixes, so '
                                 'peers sharing a block under --path-diversity '
                                 'withdraw the same prefixes and the target '
                                 'loses them rather than falling back. Only '
                                 'the bird generator can do this, and not '
                                 'under -r/--repeat or a policy filter')
        parser.add_argument('--churn-bursts', type=int,
                            default=DEFAULT_CHURN_BURSTS,
                            help='how many withdraw/re-announce cycles to run. '
                                 'Each is measured in two halves -- how long '
                                 'the block takes to go away and how long it '
                                 'takes to come back -- and needs '
                                 '--churn-prefixes to have anything to churn')
        parser.add_argument('--threads', type=int,
                            help='worker threads the target should use. BIRD 3 runs with one '
                                 'worker unless told otherwise, so a 2.x-vs-3.x comparison needs '
                                 'this to mean anything. Ignored by daemons with no such setting')

        parser.add_argument('--tester-trace-io', action='store_true',
                            help='ask the generators for blocked-write evidence. Only bgpdump2 '
                                 'has any, behind its IO log class, and that class also logs '
                                 'every BGP message the injector receives, which inflates both '
                                 'reported_injection_s (the echo lengthens the walk the generator '
                                 'is timing) and injection_s (the log outgrows what one poll '
                                 'reads). Use it to find out whether a generator was blocked, '
                                 'not to time one, and never compare timings across it')

        parser.add_argument('--mrt-skip-peers', type=str,
                            help='comma-separated MRT peer-table indexes bgpdump2 injectors must '
                                 'not use. For a source peer whose routes carry well-known '
                                 'export-scope communities (no-export): a target that honors '
                                 'them advertises fewer routes, so its timing is not comparable')

        parser.add_argument('--target-config-file', type=str,
                            help='target BGP daemon\'s configuration file')
        parser.add_argument('--local-address-prefix', type=str, default='10.10.0.0/16',
                            help='IPv4 prefix used for local addresses; default: 10.10.0.0/16')
        parser.add_argument('--target-local-address', type=str,
                            help='IPv4 address of the target; default: the last address of the '
                                 'local prefix given in --local-address-prefix')
        parser.add_argument('--target-router-id', type=str,
                            help='target\' router ID; default: same as --target-local-address')
        parser.add_argument('--monitor-local-address', type=str,
                            help='IPv4 address of the monitor; default: the second address of the '
                                 'local prefix given in --local-address-prefix')
        parser.add_argument('--monitor-router-id', type=str,
                            help='monitor\' router ID; default: same as --monitor-local-address')
        parser.add_argument('--filter_test', choices=['transit', 'ixp'], default=None)

    parser_bench = s.add_parser('bench', help='run benchmarks')
    parser_bench.add_argument('-t', '--target', choices=sorted(TARGET_CLASSES), default='bird')
    parser_bench.add_argument('-v', '--version', type=str,
                              help='version of the target daemon to bench, e.g. 10.1; uses the '
                                   'image built by `prepare`/`update`. default: the unversioned '
                                   'image, which tracks the daemon\'s default branch')
    parser_bench.add_argument('-i', '--image', help='specify custom docker image')
    parser_bench.add_argument('--mrt-file', type=str, 
                              help='mrt file, requires absolute path')
    parser_bench.add_argument('--license_file', type=str, help='filename of license necesary for EOS', default=None)
    parser_bench.add_argument('-g', '--tester-type', choices=sorted(TESTER_TYPES), default='bird')
    parser_bench.add_argument('--docker-network-name', help='Docker network name; this is the name given by \'docker network ls\'')
    parser_bench.add_argument('--bridge-name', help='Linux bridge name of the '
                              'interface corresponding to the Docker network; '
                              'use this argument only if bgperf can\'t '
                              'determine the Linux bridge name starting from '
                              'the Docker network name in case of tests of '
                              'remote targets.')
    parser_bench.add_argument('-r', '--repeat', action='store_true',
                              help='reuse the existing tester containers, '
                                   'which are the expensive ones to rebuild. '
                                   'The target, the monitor and any receivers '
                                   'are rebuilt and re-peered either way -- '
                                   'Container.run() removes and recreates '
                                   'anything it finds by name')
    # On `bench` and not in `add_gen_conf_args()`, deliberately: a policy
    # reload is a runtime action on the target after it has converged and
    # changes no part of the scenario, so `config` has nothing to emit for it
    # and offering it there would print a scenario that reads as though it
    # encoded a workload it does not.
    parser_bench.add_argument('--policy-reload-blocks', type=int,
                              default=DEFAULT_POLICY_RELOAD_BLOCKS,
                              help='how many of the fleet\'s prefix blocks an '
                                   'import policy should reject once the '
                                   'table has converged. 0 (the default, and '
                                   'every run bgperf has made) changes no '
                                   'policy, so nothing here has measured what '
                                   'a policy change costs on a loaded table. '
                                   'A block is what --path-diversity deals '
                                   'the peers into -- one peer per block at '
                                   'the default -- and the last blocks are '
                                   'the ones rejected. The sessions stay up. '
                                   'Only a target with a reload mechanism can '
                                   'do this, and not with an MRT generator, a '
                                   'policy filter or a churn workload')
    # On `bench` only, for the reason `--policy-reload-blocks` is: a cpuset is
    # a property of the containers, not of the scenario, so `config` would
    # print a file that reads as though it encoded the layout.
    parser_bench.add_argument('--pin', metavar='ROLE=CPUS[,ROLE=CPUS...]',
                              help='confine each role to its own cores, e.g. '
                                   'target=0-7,monitor=8-9,testers=10-15 '
                                   '(add receivers=... when --receivers is '
                                   'set). Every role the run has must be '
                                   'named and the sets must not overlap, or '
                                   'an unnamed role would run on the pinned '
                                   'cores. Default: unpinned, every role on '
                                   'every core. Not with -r/--repeat or a '
                                   'remote target')
    # On `bench` only, for the reason `--pin` is: the monitor is a container,
    # not part of the scenario, so `config` would print a file that reads as
    # though it encoded the instrument.
    parser_bench.add_argument('--monitor', choices=MONITOR_TYPES,
                              default=DEFAULT_MONITOR,
                              help='the instrument the run is measured with: '
                                   'gobgp, polled once a second, or sink, the '
                                   'purpose-built counter that writes its own '
                                   'timestamped count (measurement plan Phase '
                                   '7). Default: %(default)s')
    parser_bench.add_argument('-f', '--file', metavar='CONFIG_FILE')
    parser_bench.add_argument('-o', '--output', metavar='STAT_FILE')
    parser_bench.add_argument('--results-dir', default=DEFAULT_RESULTS_DIR,
                              help='directory for generated graphs and CSVs; '
                                   'default: {}'.format(DEFAULT_RESULTS_DIR))
    add_gen_conf_args(parser_bench)
    parser_bench.add_argument('--defer-graphs',action='store_true',help='Save bench graph inputs and defer rendering')
    parser_bench.add_argument('--exploratory',action='store_true',help='Native MRT: allow 600 seconds for initial delivery and retain failed observations')
    for name in ('mrt-spec', 'mrt-spec-sha256', 'generator-image', 'observer-image', 'control-dir'):
        parser_bench.add_argument('--'+name, help='Explicit native fixed-input MRT performance binding/control')
    parser_bench.set_defaults(func=bench_command)

    parser_config = s.add_parser('config', help='generate config')
    parser_config.add_argument('-o', '--output', default='bgperf.yml', type=str)
    # `gen_conf()` reads `tester_type` and `mrt_file`, and only `bench` declared
    # them, so `config` raised AttributeError on every invocation -- a
    # documented subcommand that could not be run at all. Same defaults as
    # `bench`, so the scenario it prints is the one a bench would have used.
    parser_config.add_argument('-g', '--tester-type',
                               choices=sorted(TESTER_TYPES),
                               default='bird')
    parser_config.add_argument('--mrt-file', type=str,
                               help='mrt file, requires absolute path')
    parser_config.add_argument('--license_file', type=str, default=None,
                               help='filename of license necesary for EOS')
    add_gen_conf_args(parser_config)
    parser_config.set_defaults(func=config)

    parser_batch = s.add_parser('batch', help='run batch benchmarks')
    parser_batch.add_argument('-c', '--batch_config', type=str, help='batch config file')
    parser_batch.add_argument('--results-dir', default=DEFAULT_RESULTS_DIR,
                              help='directory for generated graphs and CSVs; '
                                   'default: {}'.format(DEFAULT_RESULTS_DIR))
    batch_mode = parser_batch.add_mutually_exclusive_group()
    batch_mode.add_argument('--preflight',action='store_true',help='Verify all native role images, exact inputs and workload bindings without starting workers')
    batch_mode.add_argument('--resume', action='store_true',
                            help='skip every cell that already has a result in --results-dir; '
                                 'a shuffled test must state seed:')
    batch_mode.add_argument('--list-cells', action='store_true',
                            help='print every cell, in run order, with the key --cells accepts, '
                                 'as JSON; runs nothing and needs no Docker')
    batch_mode.add_argument('--cells', nargs='+', metavar='KEY',
                            help='run only these cells, in this order, then report from every '
                                 'cell result in --results-dir')
    parser_batch.add_argument('--no-report', action='store_true',
                              help='with --cells: record the cells only; build the report '
                                   'later with --report')
    batch_mode.add_argument('--report', action='store_true',
                            help='rebuild the CSV, summary and graphs from the cell results '
                                 'in --results-dir; runs nothing')
    parser_batch.add_argument('--defer-graphs', action='store_true', help='Save complete bench plot inputs; render graphs offline after measurement')
    parser_batch.add_argument('--control-dir', help='Existing absolute directory for external native-cell admission/replay control')
    parser_batch.add_argument('--stop-on-failure', action='store_true', help='Stop after a recorded failed cell; never retry')
    parser_batch.add_argument('--skip-target-after-failure', action='store_true',
                              help='After a target fails or is cancelled, skip its remaining cells; other targets continue')
    parser_batch.add_argument('--operational-policy-sha256', help='Bind managed durable attempts to the selected host policy')
    parser_batch.add_argument('--recover', action='store_true', help='Recover retained durable attempts without starting measurements')
    parser_batch.add_argument('--maximum-originals', type=int, help='Durable invocation fresh-original ceiling')
    parser_batch.add_argument('--timeout-seconds', type=int, help='Durable invocation time ceiling checked between originals')
    parser_batch.add_argument('--durable', action='store_true', help='Run one durable native batch with explicit interruption recovery')
    parser_batch.add_argument('--calibrate', action='store_true', help='Durable batch: separate calibration before each configuration/workload')
    parser_batch.add_argument('--status', dest='batch_status', action='store_true', help='Inspect saved durable batch state without running')
    parser_batch.set_defaults(func=batch)

    render_parser=s.add_parser('render-bench',help='Render saved bench graph data without Docker')
    render_parser.add_argument('--input',required=True)
    render_parser.add_argument('--results-dir',required=True)
    render_parser.set_defaults(func=lambda args: __import__('deferred_graphs').render(sys.modules[__name__],args))

    return parser

if __name__ == '__main__':
    
    parser = create_args_parser()

    args = parser.parse_args()

    try:
        func = args.func
    except AttributeError:
        parser.error("too few arguments")

    # Before anything runs, so every document a batch writes names the code
    # that was actually running when it started -- not whatever the tree became
    # by the time the first cell finished writing its artifacts.
    capture_tool_revision()

    try:
        args.func(args)
    except StopRequested as e:
        # An orderly stop, not a crash: a SIGTERM asked for it, and every cell
        # result already written is on disk. Exit 143 -- 128 + SIGTERM -- so a
        # caller can tell "stopped" from "failed", which a 0 would hide and a
        # 1 would misattribute to the benchmark.
        print('stopped: {0}'.format(e.reason))
        sys.exit(143)
    except (ImageNotBuilt, VersionNotSupported, ImageBuildFailed) as e:
        # A missing, unselectable or unbuildable image is a setup mistake, not a
        # crash -- the message already carries the command that fixes it.
        sys.exit(str(e))
