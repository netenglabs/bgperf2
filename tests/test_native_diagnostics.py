"""Public native diagnostics and destructive-operation boundaries, without Docker."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

import bgperf2 as engine
import native_diagnostics as diagnostics
import native_resources as resources


ATTEMPT = 'bgperf_bench_' + 'a' * 32
CID = 'b' * 64
NID = 'c' * 64


def fixture(tmp_path, *, leased=True):
    root = tmp_path / 'results'
    work = tmp_path / 'work' / ATTEMPT
    artifacts = root / ATTEMPT
    artifacts.mkdir(parents=True)
    work.mkdir(parents=True)
    row = [''] * len(engine.stats_header().split(','))
    row[6], row[20], row[21], row[22] = 1111608, 7, 0, 'FAILED'
    receipt = dict(schema='bgperf2/native-mrt-result/v1', attempt_id=ATTEMPT, status='failed',
                   work=str(work), artifacts=str(artifacts), row=row, expected_prefixes=1111608,
                   identity=dict(expected_count=1111608, observed_count=1111608,
                                 missing_count=0, unexpected_count=0))
    if leased:
        receipt['controller_lease'] = resources.LEASE
    engine.atomic_write_json(str(root / (ATTEMPT+'.mrt.json')), receipt)
    phase = dict(sequence=0, attempt_id=ATTEMPT, host=socket.gethostname(), phase='created', pid=os.getpid())
    (artifacts / 'phases.jsonl').write_text(json.dumps(phase) + '\n')
    sample = dict(source='mrt-injector25', text='Notification Error: Cease (6), Connection Collision Resolution (7)')
    engine.atomic_write_json(str(artifacts / 'run.tester-health.json'), dict(error_samples=[sample]))
    return root, work


def argv(root, *options):
    return ['diagnose', '--results-dir', str(root), '--attempt', ATTEMPT, *options]


def diagnose(*arguments):
    return diagnostics.diagnose(engine, engine.create_args_parser().parse_args(arguments))


def test_offline_command_never_connects_and_preserves_native_failure(tmp_path):
    root, work = fixture(tmp_path)
    # Exercise the CLI and imports in a new interpreter, with every socket
    # connect refused even if a daemon is available on the development host.
    script = ("import runpy,socket,sys\n"
              "def refused(*args): raise AssertionError('unexpected socket connection')\n"
              "socket.socket.connect=refused\nsys.argv=sys.argv[1:]\n"
              "runpy.run_path(sys.argv[0],run_name='__main__')")
    command = [sys.executable, '-c', script, 'bgperf2.py', *argv(root, '--work-dir', str(work.parent))]
    output = subprocess.run(command, cwd=Path(engine.__file__).parent, check=True, capture_output=True)
    summary = json.loads(output.stdout)['attempts'][0]
    assert summary['status'] == 'failed'
    assert summary['delivery']['exact'] and summary['delivery']['received'] == 1111608
    assert summary['generator']['errors'] == 7 and summary['generator']['timeouts'] == 0
    assert 'Collision' in summary['generator']['health']['error_samples'][0]['text']


@pytest.mark.parametrize('reason', ['cell deadline exceeded', None])
def test_stopped_without_a_row_has_no_measurement(tmp_path, reason):
    root, _ = fixture(tmp_path)
    path = root / (ATTEMPT+'.mrt.json')
    receipt = json.loads(path.read_text())
    receipt.update(row=None, status='stopped', cancel_reason=reason)
    del receipt['identity']
    engine.atomic_write_json(str(path), receipt)
    (root / ATTEMPT / 'run.tester-health.json').unlink()
    result = diagnose(*argv(root))['attempts'][0]
    assert result['status'] == 'stopped' and result['delivery']['exact'] is None
    assert result['generator']['errors'] is None and result['containers'] is None
    assert (reason or 'reason unavailable') in result['explanation'][0]


def test_host_inventory_includes_foreign_load_and_overlapping_v4_bridges(monkeypatch):
    monkeypatch.setattr(engine.dckr, 'containers', lambda all: [dict(Id=CID, Names=['/other'])])
    def bridge(subnet):
        return dict(Driver='bridge', Id=NID, Name=subnet, IPAM=dict(Config=[dict(Subnet=subnet)]))
    monkeypatch.setattr(engine.dckr, 'networks', lambda: [bridge('10.10.1.0/24'), bridge('fd00::/64')])
    host = diagnose('diagnose', '--host')
    assert host['busy'] and host['running_containers'] == [dict(id=CID, name='other')]
    assert [n['name'] for n in host['benchmark_networks']] == ['10.10.1.0/24']


@pytest.mark.parametrize('leased', [False, True])
def test_cleanup_refuses_an_active_controller_before_docker(tmp_path, leased):
    root, _ = fixture(tmp_path, leased=leased)
    destination = tmp_path/'snapshot'
    with resources.lease(root / ATTEMPT) if leased else resources.lease(tmp_path):
        with pytest.raises(ValueError, match='active'):
            diagnose(*argv(root, '--cleanup-owned', '--snapshot-dir', str(destination)))
    assert not destination.exists()


@pytest.mark.parametrize('mismatch', ['mount', 'label', 'unlabelled', 'shared', 'unlabelled_network', 'name', 'id'])
def test_foreign_or_ambiguous_resources_refused_before_stop(tmp_path, monkeypatch, mismatch):
    root, work = fixture(tmp_path)
    name = '/' + ATTEMPT + '_target'
    detail = dict(Id=CID, Name=name, Mounts=[dict(Type='bind', Source=str(work/'target'))],
                  Config=dict(Labels={resources.OWNER_LABEL: ATTEMPT}), State=dict(Running=True))
    network = dict(Id=NID, Name=ATTEMPT+'-br', Driver='bridge', Containers={CID: {}},
                   Labels={resources.OWNER_LABEL: ATTEMPT})
    if mismatch == 'mount': detail['Mounts'] = []
    if mismatch == 'label': detail['Config']['Labels'][resources.OWNER_LABEL] = 'other'
    if mismatch == 'shared': network['Containers']['f'*64] = {}
    if mismatch == 'unlabelled': detail['Config']['Labels'] = {}
    if mismatch == 'unlabelled_network': network['Labels'] = {}
    if mismatch == 'name': detail['Name'] = '/other'
    if mismatch == 'id': detail['Id'] = 'f'*64
    monkeypatch.setattr(engine.dckr, 'containers', lambda **kw: [dict(Id=CID, Names=[name])])
    monkeypatch.setattr(engine.dckr, 'inspect_container', lambda cid: detail)
    monkeypatch.setattr(engine.dckr, 'networks', lambda **kw: [network])
    monkeypatch.setattr(engine.dckr, 'inspect_network', lambda nid: network)
    destination = tmp_path / 'snapshot'
    with pytest.raises(ValueError):
        diagnose(*argv(root, '--cleanup-owned', '--snapshot-dir', str(destination)))
    assert not destination.exists()


def test_historical_relative_receipts_resolve_from_original_working_directory(tmp_path, monkeypatch):
    root, work = fixture(tmp_path, leased=False)
    path = root / (ATTEMPT + '.mrt.json')
    receipt = json.loads(path.read_text())
    receipt.update(artifacts=str(Path('results') / ATTEMPT), work=str(Path('work') / ATTEMPT))
    engine.atomic_write_json(str(path), receipt)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(engine.dckr, 'containers', lambda **kwargs: [])
    monkeypatch.setattr(engine.dckr, 'networks', lambda: [])
    assert diagnose(*argv(root, '--live'))['attempts'][0]['live']['containers'] == []
    monkeypatch.chdir(work)
    with pytest.raises(ValueError, match='original canonical'):
        diagnose(*argv(root, '--live'))


@pytest.mark.parametrize('cleanup', [False, True])
def test_ordinary_attempt_snapshot_and_cleanup_without_a_ledger(tmp_path, monkeypatch, cleanup):
    root, work = fixture(tmp_path)
    name = '/' + ATTEMPT + '_target'
    details = {CID: dict(Id=CID, Name=name, Mounts=[dict(Type='bind', Source=str(work/'target'))],
                         Config=dict(Labels={resources.OWNER_LABEL: ATTEMPT}),
                         State=dict(Running=False, OOMKilled=True, ExitCode=137))}
    monkeypatch.setattr(engine.dckr, 'containers', lambda **kw: [dict(Id=i, Names=[d['Name']]) for i,d in details.items()])
    monkeypatch.setattr(engine.dckr, 'inspect_container', details.__getitem__)
    monkeypatch.setattr(engine.dckr, 'networks', lambda **kw: [])
    monkeypatch.setattr(engine.dckr, 'logs', lambda cid, **kw: [b'daemon log'])
    monkeypatch.setattr(engine.dckr, 'remove_container', lambda cid, **kw: details.pop(cid))
    destination = tmp_path / 'snapshot'
    live = diagnose(*argv(root, '--cleanup-owned' if cleanup else '--live',
                          '--snapshot-dir', str(destination)))['attempts'][0]['live']
    assert (destination / (CID+'.log')).read_bytes() == b'daemon log'
    assert (destination / 'preserved.json').exists()
    assert (not details) if cleanup else (CID in details)
    if cleanup:
        assert live['cleanup'] == 'completed'
    else:
        assert live['containers'][0]['oom_killed'] and live['containers'][0]['exit_code'] == 137
    with pytest.raises(FileExistsError):
        diagnose(*argv(root, '--live', '--snapshot-dir', str(destination)))
