'''The peering subnet is refused when gen_conf() could not lay it out.

Found by the basedpyright triage (static-checks S3b): `gen_conf()` puts the
target, by default, at `local_address_prefix.broadcast - 1`. A /31, a /32 and
an IPv6 prefix have no broadcast address, so `--local-address-prefix
10.10.0.0/31` raised `TypeError: unsupported operand type(s) for -: 'NoneType'
and 'int'` inside `gen_conf()`, after `bench()` had already removed the
previous run's containers, or at whichever batch cell first reached it.
'''
from argparse import Namespace

import pytest
import yaml
from mako.template import Template

import bgperf2

TOO_SMALL = ['10.10.0.0/30', '10.10.0.0/31', '10.10.0.0/32', '10.10.0.1', 'fd00::/64']


def scenario_args(**overrides):
    args = Namespace(
        neighbor_num=1, prefix_num=3, filter_type='in',
        as_path_list_num=0, prefix_list_num=0, community_list_num=0,
        ext_community_list_num=0, single_table=False,
        target_config_file=None, local_address_prefix='10.10.0.0/16',
        target_local_address=None, target_router_id=None,
        monitor_local_address=None, monitor_router_id=None,
        filter_test=None, license_file=None, threads=None,
        tester_type='bird', mrt_file=None, prefix_scope='per-peer',
        path_diversity=1)
    for name, value in overrides.items():
        setattr(args, name, value)
    return args


@pytest.mark.parametrize('prefix', TOO_SMALL)
def test_a_subnet_without_a_broadcast_address_is_refused(prefix):
    with pytest.raises(ValueError, match='/29 or shorter'):
        bgperf2.check_local_address_prefix(prefix)


def test_an_unreadable_prefix_is_refused_by_name():
    with pytest.raises(ValueError, match="IPv4 prefix, got 'ten.ten'"):
        bgperf2.check_local_address_prefix('ten.ten')


@pytest.mark.parametrize('prefix', ['10.10.0.4/29', '10.10.0.250/24'])
def test_a_prefix_with_host_bits_set_is_refused(prefix):
    '''Addresses count from the address as written, so 10.10.0.4/29 would
    put the monitor at .6, the target's address.'''
    with pytest.raises(ValueError, match='host bits set'):
        bgperf2.check_local_address_prefix(prefix)


@pytest.mark.parametrize('prefix', ['10.10.0.0/16', '10.10.0.0/29', None])
def test_a_usable_subnet_passes(prefix):
    bgperf2.check_local_address_prefix(prefix)


def test_a_30_renders_with_the_target_on_the_monitor():
    '''Why the bound is /29 and not where gen_conf() stops raising.'''
    conf = yaml.safe_load(Template(bgperf2.gen_conf(
        scenario_args(local_address_prefix='10.10.0.0/30'))).render())
    assert conf['target']['local-address'] == conf['monitor']['local-address']


def test_the_shortest_accepted_subnet_separates_target_and_monitor():
    conf = yaml.safe_load(Template(bgperf2.gen_conf(
        scenario_args(local_address_prefix='10.10.0.0/29'))).render())
    assert conf['target']['local-address'] == '10.10.0.6'
    assert conf['monitor']['local-address'] == '10.10.0.2'


class Untouchable:
    '''Stands in for Docker: reaching it means the refusal came too late.'''

    def __getattr__(self, name):
        raise AssertionError('reached Docker ({0}) before the refusal'.format(name))

    def __call__(self, *args, **kwargs):
        raise AssertionError('reached container removal before the refusal')


def bench_args(**overrides):
    args = Namespace(dir='/tmp', bench_name='x', docker_network_name=None,
                     file=None, target='bird', version=None, image=None,
                     repeat=False, neighbor_num=10, prefix_num=100,
                     prefix_scope='per-peer', tester_type='bird',
                     mrt_file=None, mrt_injector=None, path_diversity=1,
                     local_address_prefix='10.10.0.0/31', prefix_length=None)
    for name, value in overrides.items():
        setattr(args, name, value)
    return args


def test_bench_refuses_it_before_touching_any_container(monkeypatch):
    monkeypatch.setattr(bgperf2, 'dckr', Untouchable())
    monkeypatch.setattr(bgperf2, 'remove_old_containers', Untouchable())
    with pytest.raises(SystemExit, match='/29 or shorter'):
        bgperf2.bench(bench_args())


def test_config_refuses_it():
    with pytest.raises(SystemExit, match='/29 or shorter'):
        bgperf2.config(bench_args(output='/dev/null'))


def test_a_batch_refuses_it_before_the_first_cell():
    '''At the default prefix length too, which skips the length checks.'''
    test = {'name': 'subnet', 'neighbors': [4], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'bird'},
                        {'name': 'bird', 'label': 'small',
                         'local_address_prefix': '10.10.0.0/31'}]}
    with pytest.raises(SystemExit, match="test 'subnet': .*/29 or shorter"):
        bgperf2.check_batch_test(test)


def test_a_batch_scenario_target_is_left_to_its_file():
    '''As `bench -f`: a scenario file lays out its own addresses.'''
    bgperf2.check_batch_prefix_length(
        {'name': 'subnet', 'targets': [{'name': 'bird', 'file': 's.yaml',
                                        'local_address_prefix': '10.10.0.0/31'}]},
        ['s.yaml'], None, None)
