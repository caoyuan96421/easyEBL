"""One background poller for the microscope readbacks that change behind our back: a fixed loop.

Only what the user changes on the SEM panel or what drifts is polled; everything else is read
at start, after easyEBL sets it, and on demand (*Read All*, *Read*).  The loop (one read at a
time, at the lowest link priority ``POLL``, the next as soon as the last is back)::

    MAG → FOCUS C → FOCUS F → [HV every 2nd round] → stage X/Y → MAG → …

and every :data:`~easyebl.microscope.stage.ZT_PERIOD_S` (10 s) the stage Z/T read takes the place
of one stage X/Y read.  A round takes ≈ 2 s on the S-3000 (a SEM item 0.2–0.5 s, a stage
controller 1.0–1.3 s), so HV comes every ≈ 5 s.

Each read is a :class:`PollTask`: its place in the round (*order*), how often (*every* n rounds)
or – for a task that *replaces* another – its period in seconds.  Settings and moves (higher
link priorities) wait at most for the read in progress; while a stage move holds the port
(``link.exclusive``) or the poller is :meth:`~Poller.held` nothing is started.  Read times and
periods are measured (``cost``, ``period``; running averages) for the record.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .link import POLL

__all__ = ["Poller", "PollTask"]


@dataclass
class PollTask:
    name: str
    read: Callable  # read(session) – runs on the link worker
    order: int = 0  # its place in the round (smallest first)
    every: int = 1  # read every n-th round
    replaces: str | None = None  # instead of this task's read, once period_s has passed
    period_s: float | None = None  # (with replaces) s between reads
    key: object = None  # de-duplication key shared with explicit reads of the same thing
    what: str = ""
    owner: object = None
    enabled: Callable[[], bool] = lambda: True
    cost: float = 0.3  # s, running average of the measured read time (for the record)
    last: float | None = None  # monotonic time of the last poll
    period: float | None = None  # s, running average of the time between polls
    reads: int = 0
    failures: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def is_enabled(self) -> bool:
        try:
            return bool(self.enabled())
        except Exception:  # noqa: BLE001
            return False

    def due(self, now: float) -> bool:
        """A replacing task: its period has passed (or it was never read)."""
        return self.last is None or now - self.last >= float(self.period_s or 0.0)


class Poller:
    """The fixed read loop over a :class:`MicroscopeLink` (see the module docstring)."""

    #: weight of the newest measurement in the running averages
    ALPHA = 0.3

    def __init__(self, link):
        self.link = link
        self._tasks: list[PollTask] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._held = 0  # > 0: no reads are started (see held())
        self.reads = 0
        self.rounds = 0
        self._thread = threading.Thread(target=self._loop, name="easyebl-microscope-poll", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ tasks
    def add(self, name: str, read: Callable, *, order: int = 0, every: int = 1, replaces: str | None = None,
            period_s: float | None = None, owner=None, key=None, what: str = "", enabled=None,
            cost_s: float = 0.3) -> PollTask:
        t = PollTask(name, read, order=int(order), every=max(1, int(every)), replaces=replaces,
                     period_s=period_s, key=key, what=what or f"poll {name}", owner=owner,
                     enabled=enabled or (lambda: True), cost=float(cost_s))
        with self._lock:
            self._tasks = [x for x in self._tasks if x.name != name] + [t]
        return t

    @contextlib.contextmanager
    def held(self):
        """No background reads are started while held (nests); a read in progress finishes."""
        with self._lock:
            self._held += 1
        try:
            yield self
        finally:
            with self._lock:
                self._held -= 1

    @property
    def is_held(self) -> bool:
        return self._held > 0

    def remove(self, owner) -> None:
        with self._lock:
            self._tasks = [t for t in self._tasks if t.owner is not owner]

    def tasks(self) -> list[PollTask]:
        with self._lock:
            return list(self._tasks)

    def task(self, name: str) -> PollTask | None:
        return next((t for t in self.tasks() if t.name == name), None)

    def stats(self) -> list[dict]:
        """Per task: name, measured read time (s), measured period (s), reads, failures."""
        return [{"name": t.name, "cost_s": t.cost, "period_s": t.period, "reads": t.reads,
                 "failures": t.failures} for t in self.tasks()]

    def round_tasks(self, round_no: int) -> list[PollTask]:
        """The reads of round *round_no* (before replacements), in order."""
        return sorted((t for t in self.tasks() if t.replaces is None and round_no % t.every == 0),
                      key=lambda t: t.order)

    def _instead(self, t: PollTask, now: float) -> PollTask:
        """*t*, or a task replacing it whose period has passed."""
        for r in self.tasks():
            if r.replaces == t.name and r.is_enabled() and r.due(now):
                return r
        return t

    # ------------------------------------------------------------------ loop
    def _ready(self) -> bool:
        # nothing is queued behind an exclusive job (a stage move): its result could wait for minutes
        return self.link.connected and not self.link.exclusive and not self._held

    def _loop(self) -> None:
        while not self._stop.is_set():
            did = False
            for t in self.round_tasks(self.rounds):
                while not self._ready():
                    if self._stop.wait(0.05):
                        return
                if not t.is_enabled():
                    continue
                if not self._read(self._instead(t, time.monotonic())):
                    return
                did = True
            self.rounds += 1
            if not did:
                self._stop.wait(0.25)

    def _read(self, t: PollTask) -> bool:
        """One read of *t* on the link (waits for it); False: the link is closed."""
        box = {}

        def run(session, t=t, box=box):
            t0 = time.perf_counter()
            try:
                return t.read(session)
            finally:
                box["dt"] = time.perf_counter() - t0

        try:
            fut = self.link.submit(run, POLL, t.what, key=t.key)
        except RuntimeError:  # link closed
            return False
        ok = True
        deadline = time.monotonic() + 120
        while True:
            try:
                fut.result(timeout=1.0)
                break
            except concurrent.futures.TimeoutError:
                if self.link.exclusive:  # waiting behind a stage move is not a failure
                    deadline = time.monotonic() + 120
                if time.monotonic() > deadline or self._stop.is_set():
                    ok = False
                    break
            except Exception:  # noqa: BLE001 - failed / cancelled
                ok = False
                break
        now = time.monotonic()
        a = self.ALPHA
        if "dt" in box:  # it ran (an explicit read of the same key may have served it instead)
            t.cost = box["dt"] if t.reads == 0 else (1 - a) * t.cost + a * box["dt"]
        if t.last is not None:
            d = now - t.last
            t.period = d if t.period is None else (1 - a) * t.period + a * d
        t.last = now
        if ok:
            t.reads += 1
            self.reads += 1
        else:
            t.failures += 1
            self._stop.wait(1.0)
        return True

    def close(self) -> None:
        self._stop.set()
