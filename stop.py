# Copyright (C) 2026 bgperf2 contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

'''Stopping a run on purpose, without recording it as done.

A SIGTERM abandons the run in flight -- a long MRT cell cannot be finished in
the time a terminating host allows -- and the guarantee kept is that nothing
half-done is recorded as done. Whatever decides when to send that signal, and
how to continue afterwards, lives outside the engine.

Pure; the test suite exercises it with no signals.
'''

import threading


class StopRequested(Exception):
    '''Raised inside a run that must abandon what it is doing.

    Carries the reason so the caller can print it rather than inventing one.
    A run that raises this recorded no result and must not be checkpointed as
    though it had.
    '''

    def __init__(self, reason):
        super(StopRequested, self).__init__(reason)
        self.reason = reason


class StopSignal:
    '''Why this process is stopping, recorded once and readable everywhere.

    **The first reason wins.** Whatever asked for the stop first is what a
    reader needs, not whatever touched it last.

    A `threading.Event` is deliberately the backing store: the controller's
    sampler threads already wait on `controller_stop`, so anything that needs
    to be woken can wait on this the same way rather than polling a flag.
    '''

    def __init__(self):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason = None

    def request(self, reason):
        '''Ask for a stop. Returns True if this call is the one that set it.'''
        with self._lock:
            first = self._reason is None
            if first:
                self._reason = reason
        # Outside the lock: a waiter waking up must find the reason already
        # readable, which it is, and nothing here may block holding the lock.
        self._event.set()
        return first

    def is_set(self):
        return self._event.is_set()

    @property
    def reason(self):
        with self._lock:
            return self._reason

    def wait(self, timeout=None):
        return self._event.wait(timeout)

    def raise_if_set(self):
        '''Abandon the current run if a stop has been asked for.

        Called from the loops that would otherwise run for tens of minutes.
        '''
        if self._event.is_set():
            raise StopRequested(self.reason)


class CellCancelled(StopRequested):
    '''One batch cell was cancelled by its supervisor; the batch continues.

    Raised only after the cell's owned cleanup finished and its receipt was
    written as stopped. Nothing about the cancelled cell is recorded as done.
    '''


class CellStop:
    '''The process stop, or a supervisor cancel of this one cell.

    The cancel is a file the supervisor writes in the cell's control directory.
    A process stop always wins and keeps its own reason, so a SIGTERM during a
    cancelled cell still ends the batch.
    '''

    def __init__(self, process, path, attempt_id):
        self.process = process
        self.path = path
        self.attempt_id = attempt_id
        self.local = StopSignal()

    def _poll(self):
        if not self.local.is_set() and self.path.is_file():
            import json
            try:
                value = json.loads(self.path.read_text())
            except (OSError, ValueError):
                value = None
            if (not isinstance(value, dict) or value.get('attempt_id') != self.attempt_id
                    or not isinstance(value.get('reason'), str)):
                self.local.request('Invalid native cell cancel request')
            else:
                self.local.request(value['reason'])

    @property
    def cancelled(self):
        self._poll()
        return self.local.is_set() and not self.process.is_set()

    def is_set(self):
        self._poll()
        return self.process.is_set() or self.local.is_set()

    @property
    def reason(self):
        return self.process.reason if self.process.is_set() else self.local.reason

    def request(self, reason):
        return self.local.request(reason)

    def wait(self, timeout=None):
        import time
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(.1)
        return True

    def raise_if_set(self):
        if self.is_set():
            raise StopRequested(self.reason)
