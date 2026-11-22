"""Repeated full-table sessions must not turn into disjoint or partial tables."""
import copy
import hashlib
import json

import pytest
import yaml

import native_mrt
import recipe_mrt as mrt
import recipes
from scripts.scale_mrt_workload import main, scale
from test_recipe_mrt import bound


def test_legacy_duplicates_stay_refused_and_repeated_counts_must_agree(tmp_path):
    spec = bound(tmp_path)['mrt']
    duplicate = copy.deepcopy(spec)
    duplicate['peers'] *= 2
    topology = dict(neighbors=2, prefixes_per_peer=3)
    with pytest.raises(recipes.ContractError, match='unique'):
        mrt.validate_spec(duplicate, topology)
    repeated = scale(spec, 2)
    assert mrt.validate_spec(repeated, topology) == repeated
    repeated['peers'][1]['prefixes'] = 4
    with pytest.raises(recipes.ContractError, match='identical'):
        mrt.validate_spec(repeated, topology)
    repeated = scale(spec, 2)
    repeated['peers'][1]['asn'] += 1
    with pytest.raises(recipes.ContractError, match='identical'):
        mrt.validate_spec(repeated, topology)


def test_limits_and_input_identity_remain_enforced(tmp_path):
    doc = bound(tmp_path)
    original = copy.deepcopy(doc['mrt'])
    for count in (128, 500, 1024):
        doc['mrt'] = scale(original, count)
        assert mrt.verify_input(doc)['status'] == 'verified'
    with pytest.raises(ValueError, match='1024'):
        scale(original, 1025)
    doc['mrt']['peers'][0]['asn'] += 1
    with pytest.raises(recipes.ContractError, match='peer index/ASN'):
        mrt.verify_input(doc)


def test_complete_cycles_preserve_source_mix_and_union(tmp_path):
    spec = bound(tmp_path)['mrt']
    # Pure metadata selection: a second view with a distinct offered count.
    spec['peers'].append(dict(index=1, asn=64521, prefixes=4))
    repeated = scale(spec, 100)
    assert repeated['peers'] == spec['peers'] * 50
    assert repeated['expected_prefixes'] == spec['expected_prefixes']
    assert repeated['input'] == spec['input']
    assert sum(p['prefixes'] for p in repeated['peers']) == 350
    assert len(spec['peers']) == 2
    for count in (1, 3, True):
        with pytest.raises(ValueError):
            scale(spec, count)


def test_500_replays_have_distinct_sessions_and_fixed_source_mapping(tmp_path):
    import bgperf2
    doc = bound(tmp_path)
    doc['mrt'] = scale(doc['mrt'], 500)
    args = bgperf2.create_args_parser().parse_args([
        'bench', '-t', 'bird', '-n', '500', '-p', '3', '-g', 'bgpdump2'])
    scenario = yaml.safe_load(mrt.generated_scenario(bgperf2, args, doc))
    addresses = []
    for ordinal, tester in enumerate(scenario['testers']):
        assert tester['mrt-index'] == ordinal
        assert tester['bgpdump-index'] == 0
        neighbor = next(iter(tester['neighbors'].values()))
        assert neighbor['count'] == neighbor['check-points'] == 3
        assert neighbor['as'] == 64520
        addresses.append(neighbor['local-address'])
    assert len(addresses) == len(set(addresses)) == 500
    assert scenario['monitor']['check-points'] == [2]  # observer union, not 1,500 paths


def test_each_copy_requires_its_own_complete_offering(tmp_path):
    spec = scale(bound(tmp_path)['mrt'], 2)
    def event(ordinal):
        return dict(event='tester_complete', producer=f'attempt_mrt-injector{ordinal}',
            counters=dict(configured_prefixes=3, expected_prefixes=3, offered_prefixes=3,
                          sessions=1, sessions_measured=1))
    events = [event(0), event(1)]
    assert len(native_mrt.offering(events, spec, 'attempt')) == 2
    with pytest.raises(ValueError, match='Missing or duplicate'):
        native_mrt.offering(events[:1], spec, 'attempt')
    with pytest.raises(ValueError, match='Missing or duplicate'):
        native_mrt.offering([events[0], events[0]], spec, 'attempt')
    events[1]['counters']['offered_prefixes'] = 2
    with pytest.raises(ValueError, match='Incomplete'):
        native_mrt.offering(events, spec, 'attempt')


def test_offline_cli_binds_source_and_preserves_old_output(tmp_path, capsys):
    spec = bound(tmp_path)['mrt']
    path = tmp_path/'source.json'
    path.write_text(json.dumps(spec))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    output = tmp_path/'scaled'
    args = ['--workload', str(path), '--workload-sha256', digest,
            '--peers', '1', '10', '500', '--output-dir', str(output)]
    assert main(args) == 0
    manifest = json.loads((output/'selection.json').read_text())
    assert manifest['source']['sha256'] == digest
    assert manifest['workloads'][-1]['offered_paths'] == 1500
    artifact = manifest['workloads'][-1]['artifact']
    assert hashlib.sha256((output/'peers-500.mrt.json').read_bytes()).hexdigest() == artifact['sha256']
    before = (output/'selection.json').read_bytes()
    assert main(args) == 2
    assert (output/'selection.json').read_bytes() == before
    bad = tmp_path/'bad'
    assert main(args[:-1] + [str(bad), '--workload-sha256', '0'*64]) == 2
    assert not bad.exists()
    assert main(args[:-1] + [str(bad), '--peers', '10', '1']) == 2
    assert not bad.exists()
