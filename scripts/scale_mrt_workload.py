#!/usr/bin/env python3
"""Repeat complete ordered MRT source-view cycles; offline, with no Docker or traffic."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from native_mrt import workload
from recipe_mrt import MAX_SESSIONS, SESSION_SPEC_SCHEMA, SPEC_SCHEMA, validate_spec
from scripts.prepare_mrt_profiles import write_json


def scale(spec, count):
    """Preserve the complete source mix and declared observer set at every point."""
    validate_spec(spec, dict(neighbors=len(spec['peers']),
                            prefixes_per_peer=max(p['prefixes'] for p in spec['peers'])))
    if spec['schema'] != SPEC_SCHEMA:
        raise ValueError('Scale an original unique-view workload, not an already repeated workload')
    size = len(spec['peers'])
    if type(count) is not int or not size <= count <= MAX_SESSIONS or count % size:
        raise ValueError(f'Peer count must be a complete source cycle: multiple of {size}, at most {MAX_SESSIONS}')
    value = copy.deepcopy(spec)
    value['schema'] = SESSION_SPEC_SCHEMA
    value['peers'] = [copy.deepcopy(spec['peers'][i % size]) for i in range(count)]
    value['expectation_description'] += (
        f' Repeated-view session study: {count} distinct input sessions cycle through '
        f'these {size} original source views in order. Source ASNs and attributes are '
        'unchanged; source copies do not represent additional independent Internet views. '
        'The complete cycle preserves the declared observer prefix union.')
    validate_spec(value, dict(neighbors=count,
                            prefixes_per_peer=max(p['prefixes'] for p in value['peers'])))
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workload', required=True, type=Path)
    parser.add_argument('--workload-sha256', required=True)
    parser.add_argument('--peers', required=True, type=int, nargs='+')
    parser.add_argument('--output-dir', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        # Read metadata only. Actual MRT identity is verified by the existing runner.
        raw = args.workload.read_bytes() if args.workload.stat().st_size <= 128*1024**2 else b''
        source = json.loads(raw)
        peers = source['peers']
        spec = workload(args.workload, args.workload_sha256, len(peers),
                        max(p['prefixes'] for p in peers))
        if args.peers != sorted(set(args.peers)):
            raise ValueError('Peer counts must be unique and increasing')
        # Validate every point before publishing any output.
        for count in args.peers:
            if type(count) is not int or count < len(peers) or count > MAX_SESSIONS or count % len(peers):
                raise ValueError('Every peer count must repeat complete source cycles and be at most 1024')
        output = args.output_dir
        if not output.is_absolute() or output.parent.resolve(strict=True) != output.parent:
            raise ValueError('Fresh absolute output under a canonical existing parent required')
        if spec['schema'] != SPEC_SCHEMA:
            raise ValueError('Scale an original unique-view workload')
        output.mkdir(mode=0o700)  # Exclusive: old selections and partial output stay intact.
        manifest = dict(schema='bgperf2/mrt-session-selection/v1alpha1',
            source=dict(path=str(args.workload), sha256=args.workload_sha256),
            implementation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            source_views=len(peers), expected_prefixes=len(spec['expected_prefixes']),
            scope='Distinct sessions repeating original views; no new independent path diversity; no execution.',
            workloads=[])
        for count in args.peers:
            value = scale(spec, count)
            artifact = write_json(output/f'peers-{count}.mrt.json', value)
            manifest['workloads'].append(dict(peers=count,
                offered_paths=sum(p['prefixes'] for p in value['peers']), artifact=artifact))
        write_json(output/'selection.json', manifest)
        print(json.dumps(dict(status='prepared', output=str(output/'selection.json'),
                              workloads=len(manifest['workloads']))))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print('REFUSED: '+str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
