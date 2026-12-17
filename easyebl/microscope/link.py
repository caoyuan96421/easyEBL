"""One RS-232 port: a prioritised, single-file request queue.  The SEM and the stage controller
each have a port of their own (the stage's: 4800 baud, framed lines – docs/s3000/stage_controller_link.md),
so each gets a :class:`MicroscopeLink` – its own worker, queue, poller, connection state and
failure log – and both share one event bus.  :meth:`MicroscopeLink.open` /
:meth:`MicroscopeLink.simulated` return the SEM's link; the stage's is its :attr:`~MicroscopeLink.stage_link`
(closed with it).  Neither waits for the other: a stage move never holds the SEM's port.

Each port answers one request at a time (the SEM 0.25–0.75 s per transaction, the stage
controller 0.13–0.19 s per query).  A link executes its queued requests in priority order:

==============  =====  ==============================================
priority        value  used for
==============  =====  ==============================================
``SEM_SET``     0      SEM settings and actions (always first)
``STAGE_CMD``   1      stage moves and the refresh after a move
``READ``        2      explicit SEM / stage reads
``POLL``        3      background polling (:mod:`~easyebl.microscope.poll`)
==============  =====  ==============================================

A request is one or a few transactions, so a SEM setting waits at most for the
transaction in progress.  Stage **halts bypass the queue** (they go straight to
the stage client, which sends S0 even while the bus is busy).

A link is *connected* or *not connected* (``disconnected``): a port that could not be opened, a
port error, or a reply lost (after the driver's tries – a lost reply may or may not have been
executed) makes it not connected, and every request is refused (:class:`NotConnected`) until
:meth:`MicroscopeLink.reconnect` – any time – closes the port, opens it again and lets the module
re-read the instrument.

When the link becomes not connected, the raw port log (every TX / RX line
and note) and the last jobs the worker ran are written to a file in
:func:`default_log_dir` (``%APPDATA%/easyEBL/linklogs``), a few seconds later so that
late replies are in it too; an ``info`` event names the file.
"""
from __future__ import annotations

import concurrent.futures
import itertools
import os
import queue
import threading
import time
from typing import Callable

from ..imaging.engine.frames import EventBus
from .s3000 import ConnectionUncertain, Session, TransportError

__all__ = ["MicroscopeLink", "SEM_SET", "STAGE_CMD", "READ", "POLL", "default_log_dir"]

SEM_SET, STAGE_CMD, READ, POLL = 0, 1, 2, 3
RECONNECT = -1  # before everything else waiting
_NAMES = {RECONNECT: "reconnect", SEM_SET: "SEM", STAGE_CMD: "stage", READ: "read", POLL: "poll"}


class NotConnected(ConnectionError):
    """The link's port is not connected: Reconnect it (Hardware menu)."""

    quiet = True  # refused requests are not reported one by one: the link's state says it


def default_log_dir() -> str:
    """Where link-failure logs go: ``EASYEBL_LINK_LOG_DIR``, else ``%APPDATA%/easyEBL/linklogs``
    (``~/.config/easyebl/linklogs`` elsewhere)."""
    env = os.environ.get("EASYEBL_LINK_LOG_DIR")
    if env:
        return env
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "easyEBL", "linklogs")
    return os.path.join(os.path.expanduser("~"), ".config", "easyebl", "linklogs")


class _Request:
    __slots__ = ("priority", "seq", "fn", "future", "what", "key")

    def __init__(self, priority, seq, fn, what, key):
        self.priority, self.seq, self.fn, self.what, self.key = priority, seq, fn, what, key
        self.future: concurrent.futures.Future = concurrent.futures.Future()

    def __lt__(self, other):
        return (self.priority, self.seq) < (other.priority, other.seq)


class MicroscopeLink:
    """Owner of the microscope port: queue, worker thread, connection state and events.

    ``events`` (an :class:`~easyebl.imaging.engine.frames.EventBus`) carries
    ``state`` (connection), ``error``, ``sem`` (readback changes), ``stage``
    (positions / motion) and ``stage_event`` (limits, faults) events.
    """

    def __init__(self, session: Session, port: str = "", simulated: bool = False, *, role: str = "sem",
                 events: EventBus | None = None):
        self.session = session
        self.port = port
        self.simulated = simulated
        #: "sem" (the SEM's port) or "stage" (the stage controller's own port)
        self.role = role
        self.channel = session.stage_channel if role == "stage" else session.sem_channel
        self.events = events if events is not None else EventBus()
        #: the SEM link's companion: the stage controller's link (None on the stage link itself)
        self.stage_link: "MicroscopeLink | None" = None
        self._q: "queue.PriorityQueue[_Request]" = queue.PriorityQueue()
        self._seq = itertools.count()
        self._keys: dict = {}  # key -> pending request (de-duplication)
        self._klock = threading.Lock()
        self._state = "connected" if self.channel.is_open else "disconnected"
        self._error: str | None = None if self.channel.is_open else (
            str(self.channel.error) if self.channel.error else "not open")
        self._busy: _Request | None = None
        self.completed = 0
        self.executed: list[tuple[int, str]] = []  # (priority, what) – last 200, for tests and the log
        #: (time, priority, what, outcome) of the last 200 jobs – written with the raw log on a failure
        self.history: list[tuple[float, int, str, str]] = []
        #: link-failure logs: directory (None: :func:`default_log_dir`; "" : none written) and the
        #: wait before writing, so that late replies are in the file
        self.log_dir: str | None = "" if simulated else None
        self.log_delay_s = 3.0
        self.saved_logs: list[str] = []
        self._closed = threading.Event()
        self._worker = threading.Thread(target=self._run, name=f"easyebl-{role}-link", daemon=True)
        self._worker.start()
        self.sem = None  # SEMControl (set by its constructor)
        self.stage = None  # StageControl
        self._poller = None

    @property
    def poller(self):
        """The background poller every module registers its readbacks with (created on first use)."""
        if self._poller is None:
            from .poll import Poller

            self._poller = Poller(self)
        return self._poller

    # ------------------------------------------------------------------ construction
    @classmethod
    def open(cls, port: str, stage_port: str | None = None, **session_kw) -> "MicroscopeLink":
        """The SEM on *port* (9600 8N1) and – with *stage_port* – the stage controller on its own port
        (4800 8N1, framed): the SEM's link, the stage's in its :attr:`stage_link`."""
        session = Session.open(port, stage_port=stage_port, **session_kw)
        link = cls(session, port=port)
        if session.separate_stage:
            link.stage_link = cls(session, port=str(stage_port), role="stage", events=link.events)
        return link

    @classmethod
    def simulated(cls, command_delay_s: float = 0.25, **sim_kw) -> "MicroscopeLink":
        """The S-3000 simulator with the instrument's response time (``command_delay_s`` per transaction):
        the SEM's link, the stage controller's (a framed port of its own) in :attr:`stage_link`."""
        from .sim import simulated_session

        link = cls(simulated_session(command_delay_s=command_delay_s, **sim_kw), port="simulator", simulated=True)
        link.stage_link = cls(link.session, port="simulator", simulated=True, role="stage", events=link.events)
        return link

    @property
    def name(self) -> str:
        return "stage link" if self.role == "stage" else "microscope link"

    # ------------------------------------------------------------------ state
    @property
    def state(self) -> str:
        """``connected``; ``disconnected`` – not connected: the port could not be opened, failed, or a
        reply was lost (it may or may not have been executed) – until :meth:`reconnect`; ``closed``."""
        return self._state

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def connected(self) -> bool:
        return self._state == "connected"

    @property
    def pending(self) -> int:
        return self._q.qsize()

    @property
    def busy_with(self) -> str | None:
        r = self._busy
        return r.what if r is not None else None

    def _set_state(self, state: str, error: str | None = None) -> None:
        if state == self._state and error == self._error:
            return
        self._state, self._error = state, error
        self.events.emit("state", f"{self.name} {state}" + (f": {error}" if error else ""),
                         state=state, error=error, role=self.role)

    def log_entries(self):
        """Timestamped raw TX/RX lines of the port."""
        return self.channel.log_entries()

    # ------------------------------------------------------------------ queue
    def submit(self, fn: Callable[[Session], object], priority: int = READ, what: str = "",
               key=None) -> concurrent.futures.Future:
        """Queue ``fn(session)``.  With *key*, a request with the same key that is still
        waiting is reused (its future is returned) instead of queueing a duplicate."""
        if self._closed.is_set():
            raise RuntimeError("microscope link closed")
        with self._klock:
            if key is not None:
                old = self._keys.get(key)
                if old is not None and not old.future.done() and old is not self._busy:
                    return old.future
            r = _Request(priority, next(self._seq), fn, what or getattr(fn, "__name__", "request"), key)
            if key is not None:
                self._keys[key] = r
        self._q.put(r)
        return r.future

    def call(self, fn, priority: int = READ, what: str = "", timeout: float | None = 60.0):
        """Queue and wait (for scripts and tests – not for GUI threads)."""
        return self.submit(fn, priority, what).result(timeout)

    def _run(self) -> None:
        while not self._closed.is_set():
            try:
                r = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if r is None or self._closed.is_set():
                if r is not None:
                    r.future.cancel()
                break
            if not r.future.set_running_or_notify_cancel():
                continue
            if self._state != "connected" and r.priority != RECONNECT:
                r.future.set_exception(NotConnected(f"{self.name} not connected ({self.port}) – Reconnect "
                                                    "(Hardware menu)"))
                with self._klock:
                    if r.key is not None and self._keys.get(r.key) is r:
                        del self._keys[r.key]
                continue
            self._busy = r
            t_start, outcome = time.time(), "ok"
            try:
                res = r.fn(self.session)
            except BaseException as e:  # noqa: BLE001 - delivered to the caller
                outcome = f"{type(e).__name__}: {e}"
                r.future.set_exception(e)
                self._failed(r, e)
            else:
                r.future.set_result(res)
                if self._state == "disconnected":
                    self._set_state("connected")
            finally:
                self._busy = None
                self.completed += 1
                self.executed.append((r.priority, r.what))
                del self.executed[:-200]
                self.history.append((t_start, r.priority, r.what, outcome))
                del self.history[:-200]
                with self._klock:
                    if r.key is not None and self._keys.get(r.key) is r:
                        del self._keys[r.key]
        # drain: whatever is left is cancelled
        while True:
            try:
                r = self._q.get_nowait()
            except queue.Empty:
                break
            if r is not None:
                r.future.cancel()

    def _failed(self, r: _Request, e: BaseException) -> None:
        before = self._state
        if isinstance(e, (ConnectionUncertain, TransportError)):  # a lost reply or a port error
            self._set_state("disconnected", str(e))
        if not getattr(e, "quiet", False):
            self.events.emit("error", f"{r.what}: {type(e).__name__}: {e}", what=r.what, priority=r.priority)
        if self._state != before and self._state == "disconnected":
            reason = f"{r.what}: {type(e).__name__}: {e}"
            t = threading.Timer(max(0.0, self.log_delay_s), self._save_failure_log, (reason,))
            t.daemon = True
            t.start()

    def _save_failure_log(self, reason: str) -> str | None:
        """Write the raw port log and the job history to a file (link failures); returns its path."""
        d = default_log_dir() if self.log_dir is None else self.log_dir
        if not d:
            return None
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = os.path.join(d, f"link_{'stage_' if self.role == 'stage' else ''}{stamp}.log")
        try:
            os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"# {self.name} {self._state} on {self.port or '?'} at "
                         f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                fh.write(f"# {reason}\n\n# jobs (start, kind, what, outcome), oldest first\n")
                for t, prio, what, outcome in list(self.history):
                    ts = time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}"
                    fh.write(f"{ts} {_NAMES.get(prio, prio)!s:<5} {what}  -> {outcome}\n")
                fh.write("\n# raw port log (TX / RX / NOTE), oldest first\n")
                for entry in self.log_entries():
                    fh.write(entry.format() + "\n")
        except Exception as e:  # noqa: BLE001 - a log must never break the link
            self.events.emit("error", f"the link log could not be written to {path}: {e}")
            return None
        self.saved_logs.append(path)
        self.events.emit("info", f"{self.name} log saved: {path}", path=path)
        return path

    def reconnect(self) -> concurrent.futures.Future:
        """Close this link's port and open it again (same settings) – any time, connected or not.  The
        link, its module and the windows keep their objects; nothing is resent.  Runs as the next job
        (after the one on the wire); then the module catches up: the SEM re-reads its settings, the
        stage sends its start-up settings and re-reads its positions.  The simulator has no port: only
        the state is cleared.  The Future raises when the port cannot be opened (still not connected)."""
        def job(session):
            try:
                self.channel.reopen()
            except Exception as e:  # noqa: BLE001
                self._set_state("disconnected", str(e))
                raise
            if self.role == "sem":
                session.sem.resync(confirm=True)  # (late lines from before are dropped)
            if self.role == "stage" or not session.separate_stage:
                session.stage.resync(confirm=True)
                session.stage.sync()  # (an answer held back from before: out, before the start-up settings)
            self._set_state("connected")
            self.events.emit("info", f"{self.name} connected ({self.port})", role=self.role)
            return True

        fut = self.submit(job, RECONNECT, f"reconnect {self.port}")

        def after(f):
            if f.cancelled() or f.exception() is not None:
                return
            mods = (self.stage,) if self.role == "stage" else (self.sem,) if self.session.separate_stage \
                else (self.sem, self.stage)
            for mod in mods:
                hook = getattr(mod, "reconnected", None)
                if hook is not None:
                    try:
                        hook()
                    except Exception as e:  # noqa: BLE001
                        self.events.emit("error", f"{self.name}: after reconnecting: {e}")

        fut.add_done_callback(after)
        return fut

    def set_port(self, port: str, baudrate: int | None = None) -> concurrent.futures.Future:
        """Move this link to another serial port (e.g. Configure changed it) and reconnect there, in
        place.  The stage's port is always 4800 baud; the SEM's keeps its baud rate unless given."""
        if self.simulated:
            raise RuntimeError("the simulator has no port to change")
        from .s3000 import SerialTransport

        if self.role == "stage":
            opener = lambda: SerialTransport(port, baudrate=4800)  # noqa: E731
        else:
            old = getattr(self.channel._transport, "_ser", None)
            rate = int(baudrate or (old.baudrate if old is not None else 9600))
            opener = lambda: SerialTransport(port, baudrate=rate)  # noqa: E731
        self.channel._opener = opener
        self.port = str(port)
        return self.reconnect()

    def links(self) -> list["MicroscopeLink"]:
        """This link and its stage link (if any)."""
        return [self] + ([self.stage_link] if self.stage_link is not None else [])

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        """Close the port (the SEM's link: its stage link first; with no stage link, the session)."""
        if self._closed.is_set():
            return
        if self.stage_link is not None:
            self.stage_link.close()
        mods = (self.stage,) if self.role == "stage" else (self.sem,) if self.session.separate_stage \
            else (self.stage, self.sem)
        for mod in mods:
            if mod is not None:
                try:
                    mod.close()
                except Exception:  # noqa: BLE001
                    pass
        if self._poller is not None:
            self._poller.close()
        self._closed.set()
        self._q.put(_Request(-99, -1, None, "stop", None))
        self._worker.join(5.0)
        try:
            if self.session.separate_stage:
                self.channel.close()
            else:
                self.session.close()
        except Exception:  # noqa: BLE001
            pass
        self._set_state("closed")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def describe_priority(p: int) -> str:
    return _NAMES.get(p, str(p))


def wait_all(futures, timeout: float = 30.0) -> None:
    """Wait for several futures (tests / scripts)."""
    deadline = time.monotonic() + timeout
    for f in futures:
        f.result(max(0.0, deadline - time.monotonic()))
