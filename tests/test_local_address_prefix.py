'''The peering subnet is refused when gen_conf() could not lay it out.

Found by the basedpyright triage (static-checks S3b): `gen_conf()` puts the
target, by default, at `local_address_prefix.broadcast - 1`. A /31 and a /32
have no broadcast address, so `--local-address-prefix
10.10.0.0/31` raised `TypeError: unsupported operand type(s) for -: 'NoneType'
and 'int'` inside `gen_conf()`, after `bench()` had already removed the
previous run's containers, or at whichever batch cell first reached it.
'''
from argparse import Namespace

import pytest
import yaml
from mako.template import Template

import bgperf2

NO_BROADCAST = ['10.10.0.0/31', '10.10.0.0/32', '10.10.0.1']
# The default target, below broadcast, lands on the default monitor, at the
# address as written plus two.
COLLIDING = ['10.10.0.0/30', '10.10.0.4/29']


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


@pytest.mark.parametrize('prefix', NO_BROADCAST)
def test_a_defaulted_target_without_a_broadcast_address_is_refused(prefix):
    with pytest.raises(ValueError, match='no broadcast address'):
        bgperf2.check_local_address_prefix(prefix)


@pytest.mark.parametrize('prefix', COLLIDING)
def test_a_defaulted_target_on_the_monitor_is_refused(prefix):
    with pytest.raises(ValueError, match='on one address'):
        bgperf2.check_local_address_prefix(prefix)


@pytest.mark.parametrize('prefix', COLLIDING)
def test_the_collision_is_what_gen_conf_renders(prefix):
    '''The refusal names the layout gen_conf() actually produces.'''
    conf = yaml.safe_load(Template(bgperf2.gen_conf(
        scenario_args(local_address_prefix=prefix))).render())
    assert conf['target']['local-address'] == conf['monitor']['local-address']


def test_an_unreadable_prefix_is_refused_by_name():
    with pytest.raises(ValueError, match="IPv4 prefix such as 10.10.0.0/16, got 'ten.ten'"):
        bgperf2.check_local_address_prefix('ten.ten')


@pytest.mark.parametrize('prefix', ['10.10.0.0/16', '10.10.0.0/29', None,
                                    # Host bits set, but the defaults differ:
                                    # this ran before the guard and still must.
                                    '10.10.5.0/16'])
def test_a_usable_subnet_passes(prefix):
    bgperf2.check_local_address_prefix(prefix)


@pytest.mark.parametrize('prefix, addresses', [
    ('10.10.0.0/31', ('10.10.0.1', '10.10.0.0')),
    ('10.10.0.0/30', ('10.10.0.1', '10.10.0.2')),
    ('10.10.0.4/29', ('10.10.0.5', '10.10.0.2'))])
def test_an_explicit_target_address_needs_no_default(prefix, addresses):
    bgperf2.check_local_address_prefix(prefix, addresses)


def test_a_default_monitor_outside_the_subnet_is_refused():
    """Host bits near the top of a /29: the default monitor is .8, past it.
    It passed the guard and failed in Docker after the teardown."""
    with pytest.raises(ValueError, match=r'default monitor on 10.10.0.8, outside the subnet.*10.10.0.0/29'):
        bgperf2.check_local_address_prefix('10.10.0.6/29')


def test_explicit_addresses_outside_the_subnet_are_left_alone():
    """A supported layout: the prefix-length walk steps over them."""
    bgperf2.check_local_address_prefix('10.10.0.0/16', ('1.0.0.1', '1.0.2.1'))


@pytest.mark.parametrize('prefix, addresses, fix', [
    ('10.10.0.0/30', (None, None), 'use a larger subnet'),
    ('10.10.0.4/29', (None, None), r'write the prefix as its network address \(10.10.0.0/29\)'),
    ('10.10.0.0/16', ('10.10.0.2', None), 'give the target a different address'),
    ('10.10.0.0/29', (None, '10.10.0.6'), 'give the monitor a different address')])
def test_a_collision_names_the_fix_for_its_cause(prefix, addresses, fix):
    """One hint for every cause sent some users back to the same error."""
    with pytest.raises(ValueError, match=fix):
        bgperf2.check_local_address_prefix(prefix, addresses)


def test_an_explicit_monitor_is_compared_with_the_default_target():
    with pytest.raises(ValueError, match='on one address'):
        bgperf2.check_local_address_prefix('10.10.0.0/29', (None, '10.10.0.6'))
    bgperf2.check_local_address_prefix('10.10.0.0/30', (None, '10.10.0.1'))


def test_an_explicit_target_is_compared_with_the_default_monitor():
    with pytest.raises(ValueError, match='on one address'):
        bgperf2.check_local_address_prefix('10.10.0.0/16', ('10.10.0.2', None))


def test_an_ipv6_prefix_is_refused():
    """The addresses are also the BGP router IDs, which are 32-bit."""
    with pytest.raises(ValueError, match='IPv4 prefix'):
        bgperf2.check_local_address_prefix('fd00::/64')


@pytest.mark.parametrize('addresses, flag', [
    (('10.10.0.x', None), '--target-local-address'),
    ((None, '10.10.0.x'), '--monitor-local-address')])
def test_an_unreadable_address_is_refused_by_name(addresses, flag):
    """A ValueError, which every entry point turns into a message; netaddr's
    own AddrFormatError is not one and would surface as a traceback."""
    with pytest.raises(ValueError, match=flag):
        bgperf2.check_local_address_prefix('10.10.0.0/16', addresses)


def test_the_no_broadcast_hint_is_itself_accepted():
    """The refusal says /29 or shorter; a /29 must then pass."""
    with pytest.raises(ValueError, match='/29 or shorter'):
        bgperf2.check_local_address_prefix('10.10.0.0/31')
    bgperf2.check_local_address_prefix('10.10.0.0/29')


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
    with pytest.raises(SystemExit, match='no broadcast address'):
        bgperf2.bench(bench_args())


def test_config_refuses_it():
    with pytest.raises(SystemExit, match='no broadcast address'):
        bgperf2.config(bench_args(output='/dev/null'))


def test_a_batch_refuses_it_before_the_first_cell():
    '''At the default prefix length too, which skips the length checks.'''
    test = {'name': 'subnet', 'neighbors': [4], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'bird'},
                        {'name': 'bird', 'label': 'small',
                         'local_address_prefix': '10.10.0.0/31'}]}
    with pytest.raises(SystemExit, match="test 'subnet': .*no broadcast address"):
        bgperf2.check_batch_test(test)


def test_a_batch_target_with_its_own_target_address_runs():
    test = {'name': 'subnet', 'neighbors': [1], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'bird', 'local_address_prefix': '192.168.0.0/30',
                         'target_local_address': '192.168.0.1'}]}
    bgperf2.check_batch_test(test)


def test_a_batch_target_with_a_null_subnet_is_refused_before_the_first_cell():
    """`local_address_prefix:` with no value reached gen_conf() as None at that
    target's first cell, after earlier cells had run (static-checks S6)."""
    test = {'name': 'subnet', 'neighbors': [4], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'bird'},
                        {'name': 'bird', 'label': 'blank',
                         'local_address_prefix': None}]}
    with pytest.raises(SystemExit, match="test 'subnet': local_address_prefix is set with no value"):
        bgperf2.check_batch_test(test)


def test_a_batch_scenario_target_is_left_to_its_file():
    '''As `bench -f`: a scenario file lays out its own addresses.'''
    bgperf2.check_batch_prefix_length(
        {'name': 'subnet', 'targets': [{'name': 'bird', 'file': 's.yaml',
                                        'local_address_prefix': '10.10.0.0/31'}]},
        ['s.yaml'], None, None)


def test_an_explicit_ipv6_address_is_refused():
    """The prefix check alone let an IPv6 --target-local-address through."""
    with pytest.raises(ValueError, match='--target-local-address must be an IPv4'):
        bgperf2.check_local_address_prefix('10.10.0.0/16', ('2001:db8::1', None))
    with pytest.raises(ValueError, match='--monitor-local-address must be an IPv4'):
        bgperf2.check_local_address_prefix('10.10.0.0/16', (None, '2001:db8::1'))


def test_a_default_past_the_end_of_the_address_space_is_refused():
    """netaddr raises IndexError there, which no entry point catches."""
    with pytest.raises(ValueError, match='no room for the default monitor'):
        bgperf2.check_local_address_prefix('255.255.255.254/31', ('10.0.0.1', None))


def test_a_batch_refusal_names_the_batch_keys():
    test = {'name': 'subnet', 'neighbors': [1], 'prefixes': [100],
            'filter_test': ['None'],
            'targets': [{'name': 'bird', 'local_address_prefix': '10.10.0.0/30'}]}
    with pytest.raises(SystemExit) as raised:
        bgperf2.check_batch_test(test)
    message = str(raised.value)
    assert 'local_address_prefix 10.10.0.0/30' in message
    assert 'target_local_address' in message
    assert '--' not in message


def test_a_default_monitor_on_the_broadcast_address_is_refused():
    """`10.10.0.5/29`: target .6, monitor .7, the broadcast address. The
    advice, `10.10.0.0/29`, then passes."""
    with pytest.raises(ValueError, match=r'default monitor on 10.10.0.7, the broadcast address.*10.10.0.0/29'):
        bgperf2.check_local_address_prefix('10.10.0.5/29')
    bgperf2.check_local_address_prefix('10.10.0.0/29')
