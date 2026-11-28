"""Stopping a run on purpose: the reason is kept, and a stop always raises.

Deciding when to stop, such as watching for a host being reclaimed, is the
caller's job; the engine only honours SIGTERM.
"""
import threading

import pytest

from stop import StopRequested, StopSignal


class TestTheReasonIsRecordedOnce:
    def test_the_first_reason_wins(self):
        stop = StopSignal()
        assert stop.request('first')
        assert not stop.request('SIGTERM')
        assert stop.reason == 'first'

    def test_nothing_is_set_until_it_is_asked_for(self):
        stop = StopSignal()
        assert not stop.is_set()
        assert stop.reason is None
        stop.raise_if_set()

    def test_raise_carries_the_reason(self):
        stop = StopSignal()
        stop.request('SIGTERM')
        with pytest.raises(StopRequested) as excinfo:
            stop.raise_if_set()
        assert excinfo.value.reason == 'SIGTERM'

    def test_a_waiter_finds_the_reason_already_readable(self):
        """Set outside the lock, so a woken thread never reads None."""
        stop = StopSignal()
        seen = []

        def waiter():
            stop.wait(5)
            seen.append(stop.reason)

        t = threading.Thread(target=waiter)
        t.start()
        stop.request('SIGTERM')
        t.join(5)
        assert seen == ['SIGTERM']


class TestCellStop:
    """A supervisor cancel stops one cell; a process stop still wins."""

    def _stop(self, tmp_path):
        from stop import CellStop
        return CellStop(StopSignal(), tmp_path / 'cancel.json', 'bgperf_bench_' + 'a' * 32)

    def test_unset_until_the_cancel_file_appears(self, tmp_path):
        stop = self._stop(tmp_path)
        assert not stop.is_set() and not stop.cancelled
        (tmp_path / 'cancel.json').write_text(
            '{"attempt_id": "bgperf_bench_' + 'a' * 32 + '", "reason": "cell_deadline"}')
        assert stop.is_set() and stop.cancelled and stop.reason == 'cell_deadline'
        with pytest.raises(StopRequested):
            stop.raise_if_set()

    def test_a_process_stop_is_not_a_cell_cancel(self, tmp_path):
        stop = self._stop(tmp_path)
        (tmp_path / 'cancel.json').write_text(
            '{"attempt_id": "bgperf_bench_' + 'a' * 32 + '", "reason": "cell_deadline"}')
        stop.process.request('SIGTERM')
        assert stop.is_set() and not stop.cancelled and stop.reason == 'SIGTERM'

    def test_a_foreign_cancel_still_stops_with_its_own_reason(self, tmp_path):
        stop = self._stop(tmp_path)
        (tmp_path / 'cancel.json').write_text('{"attempt_id": "other", "reason": "x"}')
        assert stop.cancelled and stop.reason == 'Invalid native cell cancel request'
