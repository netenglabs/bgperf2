# Copyright (C) 2026 bgperf2 contributors. Apache-2.0.
"""Read native attempt evidence; Docker operations require explicit selection."""
from contextlib import ExitStack
import ipaddress
import json
import os
from pathlib import Path
import socket

import native_batch
import native_resources as resources


def add_parser(subcommands, engine):
    parser = subcommands.add_parser('diagnose', help='Explain native runs and inspect owned resources')
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--host', action='store_true', help='List running containers and conflicting benchmark bridges')
    selection.add_argument('--results-dir', type=Path, help='Directory containing native attempt receipts')
    parser.add_argument('--work-dir', type=Path, help='Parent of saved attempt work directories')
    parser.add_argument('--attempt', help='Select one full bgperf_bench_<uuid> identity')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--live', action='store_true', help='Inspect owned resources on the original host')
    action.add_argument('--cleanup-owned', action='store_true', help='Recover one inactive attempt and retain its logs')
    parser.add_argument('--snapshot-dir', type=Path, help='New destination for live inspect and Docker logs')
    parser.set_defaults(func=lambda args: run(engine, args))


def host_inventory(client):
    running = [dict(id=c['Id'], name=c['Names'][0].removeprefix('/'))
               for c in client.containers(all=False)]
    networks = []
    subnet = ipaddress.ip_network('10.10.0.0/16')
    for network in client.networks():
        if network['Driver'] != 'bridge':
            continue
        subnets = [entry['Subnet'] for entry in network['IPAM']['Config'] or [] if entry.get('Subnet')]
        ranges = [ipaddress.ip_network(s) for s in subnets]
        if any(net.version == 4 and subnet.overlaps(net) for net in ranges):
            networks.append(dict(id=network['Id'], name=network['Name'], subnets=subnets))
    return dict(busy=bool(running or networks), running_containers=running, benchmark_networks=networks)


def brief(detail):
    state = detail['State']
    return dict(id=detail['Id'], name=detail['Name'].removeprefix('/'), image=detail.get('Image'),
                status=state.get('Status'), running=state.get('Running'),
                oom_killed=state.get('OOMKilled'), exit_code=state.get('ExitCode'),
                error=state.get('Error'), finished_at=state.get('FinishedAt'))


def phases(artifacts, attempt):
    path = artifacts / 'phases.jsonl'
    if not path.exists():
        return []
    rows = []
    with native_batch.canonical(path).open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):  # journal appends one complete line per boundary
                break
            row = json.loads(line)
            if row.get('attempt_id') != attempt or row.get('sequence') != len(rows):
                raise ValueError('Native phase identity or order differs')
            rows.append(row)
    return rows


def summarize(engine, receipt, artifacts, work):
    attempt = receipt['attempt_id']
    row = receipt.get('row') or []
    # Native row fields through MSG are stable across older and current layouts.
    fields = dict(zip((name.strip() for name in engine.stats_header().split(',')), row))
    identity = receipt.get('identity') or {}
    exact = None
    if all(type(identity.get(k)) is int for k in ('observed_count', 'expected_count', 'missing_count', 'unexpected_count')):
        exact = (identity['expected_count'] == identity['observed_count']
                 and identity['missing_count'] == identity['unexpected_count'] == 0)
    delivery = dict(expected=receipt.get('expected_prefixes'), received=fields.get('received'),
                    exact=exact, identity=identity or None)
    errors, timeouts = fields.get('tester errors'), fields.get('tester timeouts')
    health_files = list(artifacts.glob('*.tester-health.json'))
    if len(health_files) > 1:
        raise ValueError('Ambiguous native tester health evidence')
    health = native_batch.read(health_files[0]) if health_files else {}
    messages = []
    if exact:
        messages.append(f"Observer recorded all {identity['expected_count']} expected prefixes exactly.")
    elif exact is False:
        messages.append(f"Observer recorded {identity['missing_count']} missing and {identity['unexpected_count']} unexpected prefixes.")
    if errors or timeouts:
        messages.append(f'Generator health recorded {errors} errors and {timeouts} timeouts.')
    samples = health.get('error_samples') or []
    for sample in samples:
        if 'Notification Error:' in sample.get('text', ''):
            notification = sample['text'].partition('Notification Error:')[2].strip()
            message = 'Sampled BGP notification: ' + notification
            if message not in messages:
                messages.append(message)
    if receipt['status'] == 'stopped':
        reason = receipt.get('cancel_reason') or receipt.get('error') or 'reason unavailable'
        messages.append('Run interrupted: ' + reason)
    elif receipt.get('error'):
        messages.append(receipt['error'])
    journal = phases(artifacts, attempt)
    saved = None
    role_logs = None
    if work is not None and work.is_dir():
        saved = []
        for path in sorted(work.glob('container-*.json')):
            detail = native_batch.read(path)
            cid = detail['Id']
            if not (path.stem == 'container-' + cid[:12] and resources.DOCKER_ID.fullmatch(cid)
                    and detail['Name'].removeprefix('/').startswith(attempt + '_')):
                raise ValueError('Saved container evidence identity differs')
            entry = brief(detail)
            log = path.with_suffix('.log')
            entry.update(inspect=str(path), log=str(log) if log.is_file() else None)
            saved.append(entry)
            if entry['oom_killed'] or entry['running'] is False:
                reason = 'OOM-killed' if entry['oom_killed'] else 'exited'
                messages.append(f"{entry['name']} {reason} (exit code {entry['exit_code']}).")
        role_logs = [str(p) for p in sorted(work.glob('*/*.log')) if p.is_file() and not p.is_symlink()]
    return dict(attempt_id=attempt, label=receipt.get('label'), status=receipt['status'],
                error=receipt.get('error'), cancel_reason=receipt.get('cancel_reason'),
                cleanup_error=receipt.get('cleanup_error'), warnings=receipt.get('warnings', []),
                message=fields.get('MSG'), explanation=messages, delivery=delivery,
                offering_witnesses=len(receipt['offering']) if 'offering' in receipt else None,
                generator=dict(errors=errors, timeouts=timeouts, health=health or None),
                last_phase=journal[-1] if journal else None, containers=saved, role_logs=role_logs)


def live_operation(engine, args, receipt, artifacts, work):
    attempt = receipt['attempt_id']
    if (native_batch.canonical(receipt['artifacts']) != artifacts
            or native_batch.canonical(receipt['work']) != work):
        raise ValueError('Live diagnostics require the original canonical result/work paths')
    destination = native_batch.canonical(args.snapshot_dir) if args.snapshot_dir else None
    require_label = 'controller_lease' in receipt
    if require_label and receipt['controller_lease'] != resources.LEASE:
        raise ValueError('Unknown native controller lease')
    if args.cleanup_owned:
        with ExitStack() as locks:
            lock = artifacts.parent / '.native-batch.lock'
            if lock.exists() or (artifacts.parent / 'native-batch.json').exists():
                locks.enter_context(resources.lease(lock))
            locks.enter_context(resources.lease(artifacts))
            if receipt.get('controller_lease') != resources.LEASE:
                # Legacy controllers wrote a local host/PID but held no attempt
                # lease. PID reuse retains the attempt rather than guessing.
                journal = phases(artifacts, attempt)
                first = journal[0] if journal else {}
                pid = first.get('pid')
                if (type(pid) is not int or pid <= 0 or first.get('phase') != 'created'
                        or first.get('host') != socket.gethostname()):
                    raise ValueError('Historical native controller identity unavailable on this host')
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    raise ValueError('Historical native controller PID is active; resources retained')
            resources.preserve(engine, attempt, work, destination, stop=True, require_label=require_label)
        return dict(snapshot_dir=str(destination), cleanup='completed')
    if destination:
        containers, networks = resources.preserve(engine, attempt, work, destination, stop=False, require_label=require_label)
    else:
        containers, networks = resources.inventory(engine.dckr, attempt, work, require_label=require_label)
    return dict(snapshot_dir=str(destination) if destination else None,
                containers=[brief(detail) for detail in containers.values()],
                networks=[dict(id=nid, name=n['Name']) for nid, n in networks.items()])


def diagnose(engine, args):
    live = args.live or args.cleanup_owned
    if args.host:
        if args.attempt or args.work_dir or live or args.snapshot_dir:
            raise ValueError('--host takes no attempt options')
        return host_inventory(engine.dckr)
    if live and not args.attempt:
        raise ValueError('Live operations require --attempt')
    if (args.cleanup_owned and not args.snapshot_dir) or (args.snapshot_dir and not live):
        raise ValueError('--cleanup-owned requires --snapshot-dir; snapshots require a live operation')
    if args.attempt and not resources.ATTEMPT.fullmatch(args.attempt):
        raise ValueError('Invalid native attempt ID')
    root = native_batch.canonical(args.results_dir)
    if not root.is_dir():
        raise ValueError('Native results directory unavailable')
    pattern = args.attempt or 'bgperf_bench_*'
    paths = sorted(p for ext in ('mrt', 'native') for p in root.glob(pattern + '.' + ext + '.json'))
    if args.attempt and not paths:
        raise ValueError('Native attempt receipt unavailable')
    summaries = []
    seen = set()
    for path in paths:
        receipt = native_batch.read(path)
        attempt, kind, _ = path.name.split('.')
        schema = 'bgperf2/native-mrt-result/v1' if kind == 'mrt' else 'bgperf2/native-result/v1'
        if (not resources.ATTEMPT.fullmatch(attempt) or receipt.get('attempt_id') != attempt
                or receipt.get('status') not in ('running', 'completed', 'failed', 'stopped')
                or receipt.get('schema') != schema or attempt in seen):
            raise ValueError('Native attempt receipt identity differs or is ambiguous')
        seen.add(attempt)
        artifacts = native_batch.canonical(root / attempt)
        work = native_batch.canonical(args.work_dir / attempt) if args.work_dir else None
        if live and work is None:
            work = native_batch.canonical(receipt['work'])
        summary = summarize(engine, receipt, artifacts, work)
        summaries.append(summary)
    if live:
        summaries[0]['live'] = live_operation(engine, args, receipt, artifacts, work)
    return dict(attempts=summaries)


def run(engine, args):
    from docker.errors import DockerException
    try:
        print(json.dumps(diagnose(engine, args), allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError, DockerException) as exc:
        raise SystemExit('Native diagnostics: ' + str(exc)) from None
