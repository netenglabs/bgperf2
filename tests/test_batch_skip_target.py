'''--skip-target-after-failure: a failed target stops; the others continue.'''
import argparse

import bgperf2


def config(tmp_path):
    path = tmp_path / 'ladder.yaml'
    path.write_text(''.join(
        '  -\n'
        f'     name: n{n}\n'
        f'     neighbors: [{n}]\n'
        '     prefixes: [1]\n'
        '     filter_test: [None]\n'
        '     targets:\n'
        '       - {name: bird, label: bird-a}\n'
        '       - {name: frr_c, label: frr-b}\n'
        for n in (1, 2)).join(['tests:\n', '']))
    return path


def run(tmp_path, monkeypatch, fail, skip):
    calls = []
    monkeypatch.setattr(bgperf2, 'check_batch_images', lambda targets: None)
    monkeypatch.setattr(bgperf2, 'check_batch_monitor_images', lambda tests: None)
    monkeypatch.setattr(bgperf2, 'install_stop_handlers', lambda: None)
    monkeypatch.setattr(bgperf2, 'stop_signal', bgperf2.StopSignal())

    def bench(args):
        calls.append((args.target, args.neighbor_num))
        if fail == 'cancel' and args.target == 'bird':
            raise bgperf2.CellCancelled('Campaign runtime guard: cell_deadline')
        row = [args.target, args.target, '', args.neighbor_num, 1, 1, 1] + [0] * 22
        if fail == 'row' and args.target == 'bird':
            row[22] = 'FAILED'
        return row
    monkeypatch.setattr(bgperf2, 'bench', bench)
    args = argparse.Namespace(batch_config=str(config(tmp_path)), results_dir=str(tmp_path / 'results'),
                              resume=False, dir=str(tmp_path / 'work'), bench_name='bgperf',
                              defer_graphs=True, skip_target_after_failure=skip)
    bgperf2.batch(args)
    return calls


def test_failed_target_is_skipped_at_later_steps_and_others_continue(tmp_path, monkeypatch):
    calls = run(tmp_path, monkeypatch, 'row', True)
    assert calls == [('bird', 1), ('frr_c', 1), ('frr_c', 2)]


def test_cancelled_target_is_skipped_too(tmp_path, monkeypatch):
    calls = run(tmp_path, monkeypatch, 'cancel', True)
    assert calls == [('bird', 1), ('frr_c', 1), ('frr_c', 2)]


def test_without_the_option_every_cell_runs(tmp_path, monkeypatch):
    calls = run(tmp_path, monkeypatch, 'row', False)
    assert calls == [('bird', 1), ('frr_c', 1), ('bird', 2), ('frr_c', 2)]
