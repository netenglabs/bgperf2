'''openbgp refuses policy lists before teardown, instead of crashing in write_config().

Found by the type-baseline sample (static-checks S7): openbgp's filter
generators were stubs returning None, so `bench -t openbgp -x 1` (or -a, -c,
-e) raised `TypeError: write() argument must be str, not None` in
`write_config()`, after `bench()` had removed the previous run's containers.
'''
from argparse import Namespace

import pytest

import bgperf2
from openbgp import OpenBGPTarget

FIELDS = ('as_path_list_num', 'prefix_list_num', 'community_list_num',
          'ext_community_list_num')


@pytest.mark.parametrize('field', FIELDS)
def test_a_policy_list_is_refused_for_openbgp(field):
    with pytest.raises(SystemExit, match='openbgp does not support policy lists'):
        bgperf2.check_target_workload(Namespace(target='openbgp', **{field: 1}))


def test_openbgp_without_policy_lists_passes():
    bgperf2.check_target_workload(Namespace(target='openbgp', **dict.fromkeys(FIELDS, 0)))


def test_a_batch_openbgp_target_with_a_policy_list_is_refused():
    test = {'name': 'policy', 'neighbors': [1], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'openbgp', 'ext_community_list_num': 1}]}
    with pytest.raises(SystemExit, match='openbgp does not support policy lists'):
        bgperf2.check_batch_test(test)


def target(tmp_path, policy):
    t = OpenBGPTarget(str(tmp_path), {'as': 1000, 'router-id': '10.10.0.2',
                                      'local-address': '10.10.0.2'})
    t.scenario_global_conf = {
        'policy': policy, 'testers': [],
        'monitor': {'as': 1001, 'router-id': '10.10.0.3', 'local-address': '10.10.0.3'}}
    return t


def test_a_scenario_policy_is_refused_before_the_config_is_written(tmp_path):
    t = target(tmp_path, {'p4': {'match': [{'type': 'ext-community', 'value': ['rt:0:0']}]}})
    with pytest.raises(NotImplementedError, match='scenario policies'):
        t.write_config()
    assert not (tmp_path / OpenBGPTarget.CONFIG_FILE_NAME).exists()


def test_the_empty_policy_gen_conf_always_writes_still_configures(tmp_path):
    t = target(tmp_path, {})
    t.write_config()
    assert 'allow to any' in (tmp_path / OpenBGPTarget.CONFIG_FILE_NAME).read_text()


def test_bench_refuses_a_scenario_policy_before_the_teardown(tmp_path, monkeypatch):
    """`bench -t openbgp -f` with a `policy:` block reached write_config()
    only after the previous run's containers were removed."""
    scenario = tmp_path / 'scenario.yaml'
    scenario.write_text('target: {as: 1000}\n'
                        'policy: {p1: {match: [{type: community, value: [1:1]}]}}\n')
    torn_down = []
    monkeypatch.setattr(bgperf2, 'remove_target_containers', lambda: torn_down.append(True))
    monkeypatch.setattr(bgperf2, 'remove_old_containers', lambda: torn_down.append(True))
    args = Namespace(single_table=False, file=str(scenario), dir=str(tmp_path),
                     bench_name='x', docker_network_name=None, repeat=True,
                     target='openbgp')
    with pytest.raises(SystemExit, match='openbgp does not support scenario policies'):
        bgperf2.bench(args)
    assert not torn_down
