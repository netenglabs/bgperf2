'''The controller idle sampler reads mpstat in any host locale.

Found by the basedpyright triage (static-checks S3b): `re.match(...).groups()`
on the mpstat row. In a comma-decimal locale (en_DK, de_DE, fr_FR) mpstat
prints `3,70 ... 93,10`, the match returned None, and the sampler thread died on
its first sample. `min_idle` then stayed at its starting 100, which by design
reads as no host-load finding, so a saturated controller went unreported.
'''
import queue
import subprocess
import threading
import time

import pytest

import bgperf2

C_LOCALE = '''Linux 7.0.0-44-generic (host) \t12/03/2026 \t_x86_64_\t(32 CPU)

09:00:01 PM  CPU    %usr   %nice    %sys %iowait    %irq   %soft  %steal  %guest  %gnice   %idle
09:00:02 PM  all    3.70    0.00    1.20    0.00    0.00    0.10    0.00    0.00    0.00   94.90
Average:     all    3.70    0.00    1.20    0.00    0.00    0.10    0.00    0.00    0.00   94.90
'''
COMMA_LOCALE = C_LOCALE.replace('.', ',')


def test_the_idle_column_is_read_from_the_all_row():
    assert bgperf2.mpstat_idle(C_LOCALE) == 94.90


def test_an_unreadable_row_is_no_sample_rather_than_an_exception():
    assert bgperf2.mpstat_idle(COMMA_LOCALE) is None
    assert bgperf2.mpstat_idle('') is None


def run_sampler(monkeypatch, outputs, samples):
    '''Run the sampler against a fake mpstat; return the env it ran under,
    whether the thread was still alive after `outputs` ran out, and the samples.'''
    calls = []
    exhausted = threading.Event()

    def fake_check_output(argv, env=None):
        calls.append(env)
        if len(calls) >= len(outputs):
            exhausted.set()
            time.sleep(0.01)
        output = outputs[min(len(calls), len(outputs)) - 1]
        if isinstance(output, BaseException):
            raise output
        return output.encode()

    monkeypatch.setattr(bgperf2, 'check_output', fake_check_output)
    bgperf2.controller_stop.clear()
    q = queue.Queue()
    thread = None
    try:
        thread = bgperf2.controller_idle_percent(q)
        assert exhausted.wait(5), 'the sampler stopped calling mpstat'
        alive = thread.is_alive()
        got = []
        deadline = time.time() + 5
        while len(got) < samples and time.time() < deadline:
            try:
                got.append(q.get(timeout=0.05)['idle'])
            except queue.Empty:
                pass
    finally:
        bgperf2.controller_stop.set()
        if thread is not None:
            thread.join(timeout=5)
    return calls, alive, got


def test_mpstat_runs_in_the_c_locale(monkeypatch):
    calls, _, _ = run_sampler(monkeypatch, [C_LOCALE], samples=1)
    assert calls and all(env and env.get('LC_ALL') == 'C' for env in calls)


def test_an_unreadable_sample_does_not_end_the_sampler(monkeypatch):
    '''The first sample is unreadable, the second is not: the run still gets
    a measured idle rather than the starting 100.'''
    _, alive, got = run_sampler(monkeypatch, [COMMA_LOCALE, C_LOCALE], samples=1)
    assert alive, 'the sampler thread died on an unreadable sample'
    assert got and got[0] == 94.90


def test_non_utf8_output_does_not_end_the_sampler(monkeypatch):
    garbled = C_LOCALE.replace('host', 'h\udcffst').encode('utf-8', 'surrogateescape')
    calls = []

    def fake_check_output(argv, env=None):
        calls.append(env)
        return garbled

    monkeypatch.setattr(bgperf2, 'check_output', fake_check_output)
    bgperf2.controller_stop.clear()
    q = queue.Queue()
    thread = bgperf2.controller_idle_percent(q)
    try:
        assert q.get(timeout=5)['idle'] == 94.90
        assert thread.is_alive()
    finally:
        bgperf2.controller_stop.set()
        thread.join(timeout=5)


def test_each_sample_is_its_own_dict(monkeypatch):
    q = queue.Queue()
    monkeypatch.setattr(bgperf2, 'check_output', lambda argv, env=None: C_LOCALE.encode())
    bgperf2.controller_stop.clear()
    thread = bgperf2.controller_idle_percent(q)
    try:
        first, second = q.get(timeout=5), q.get(timeout=5)
    finally:
        bgperf2.controller_stop.set()
        thread.join(timeout=5)
    assert first is not second


@pytest.mark.parametrize('failure', [
    subprocess.CalledProcessError(1, ['mpstat', '1', '1']),
    FileNotFoundError(2, 'No such file or directory', 'mpstat')])
def test_a_failing_mpstat_does_not_end_the_sampler(monkeypatch, failure):
    _, alive, got = run_sampler(monkeypatch, [failure, C_LOCALE], samples=1)
    assert alive, 'the sampler thread died when mpstat failed'
    assert got and got[0] == 94.90


def test_a_failure_after_a_good_sample_is_said_again(monkeypatch, capsys):
    """One warning per run, not one per sampler: a later failure would
    otherwise pass in silence."""
    run_sampler(monkeypatch, [COMMA_LOCALE, C_LOCALE, COMMA_LOCALE, C_LOCALE], samples=2)
    assert capsys.readouterr().out.count('sample skipped') == 2


def test_an_unreadable_sample_pauses_rather_than_spins(monkeypatch):
    """An mpstat that returns unreadable text at once must not turn the
    sampler into a busy loop on the controller it measures."""
    calls = []

    def instant(argv, env=None):
        calls.append(argv)
        return COMMA_LOCALE.encode()

    monkeypatch.setattr(bgperf2, 'check_output', instant)
    bgperf2.controller_stop.clear()
    thread = bgperf2.controller_idle_percent(queue.Queue())
    try:
        time.sleep(0.5)
    finally:
        bgperf2.controller_stop.set()
        thread.join(timeout=5)
    assert len(calls) <= 2, '{0} mpstat calls in half a second'.format(len(calls))


def test_a_new_sampler_retires_an_older_one(monkeypatch):
    """controller_stop is cleared at the next run's start; a sampler that
    missed the set would otherwise keep running mpstat beside the new one."""
    def missing(argv, env=None):
        raise FileNotFoundError('mpstat')

    monkeypatch.setattr(bgperf2, 'check_output', missing)
    bgperf2.controller_stop.clear()
    old = bgperf2.controller_idle_percent(queue.Queue())
    new = bgperf2.controller_idle_percent(queue.Queue())
    try:
        old.join(timeout=3)
        assert not old.is_alive(), 'the older sampler outlived a newer one'
        assert new.is_alive()
    finally:
        bgperf2.controller_stop.set()
        new.join(timeout=5)
