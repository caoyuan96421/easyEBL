"""Carriage-return line channel shared by the SEM and stage clients.

One background thread reads the transport, splits the byte stream on CR
(0x0D) and offers each complete line to the registered handlers in order.
Every transmitted and received line is kept in a timestamped raw log so that
stale replies, malformed lines and unexpected acknowledgements can be
diagnosed later (manual section 10).

The channel also owns the *bus lock*. Both clients take it for a normal
transaction, which guarantees that only one request is outstanding on a
half-duplex port at a time, whether the SEM and stage share the port or not.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

from .errors import TransportError, ValidationError
from .transport import Transport

CR = b"\r"

#: Handler signature: ``handler(text, raw_bytes) -> bool``; return True to consume the line.
LineHandler = Callable[[str, bytes], bool]


@dataclass(frozen=True)
class LogEntry:
    """One raw-log record."""

    timestamp: float
    direction: str  # "TX", "RX" or "NOTE"
    data: bytes
    note: str = ""

    def format(self) -> str:
        t = time.strftime("%H:%M:%S", time.localtime(self.timestamp))
        ms = int((self.timestamp % 1) * 1000)
        shown = self.data.decode("ascii", errors="backslashreplace").replace("\r", "<CR>").replace("\n", "<LF>")
        tail = f"  # {self.note}" if self.note else ""
        return f"{t}.{ms:03d} {self.direction:<4} {shown}{tail}"


def validate_line_text(text: str) -> bytes:
    """Encode one command line, refusing anything the protocol does not allow.

    The text must be printable ASCII without CR, LF or tabs; the CR terminator
    is appended here and must not be included by the caller.
    """
    if not isinstance(text, str) or not text:
        raise ValidationError("Command text must be a non-empty string")
    if text != text.strip(" "):
        raise ValidationError(f"Leading or trailing spaces are not allowed: {text!r}")
    if "  " in text:
        raise ValidationError(f"Fields must be separated by exactly one space: {text!r}")
    for ch in text:
        if ch in "\r\n\t":
            raise ValidationError("Do not include CR, LF or TAB; the CR terminator is added automatically")
        if not (32 <= ord(ch) < 127):
            raise ValidationError(f"Non-printable or non-ASCII character {ch!r} in {text!r}")
    return text.encode("ascii") + CR


class LineChannel:
    """Assemble CR-terminated lines from a transport and dispatch them.

    With an *opener* (a function that opens the port and returns its transport) the channel can
    exist before the port opens and can :meth:`reopen` it at any time (same channel, handlers and
    log); ``transport=None`` with an opener: not open yet (:meth:`open`)."""

    def __init__(self, transport: Transport | None, *, opener: Callable[[], Transport] | None = None,
                 log_size: int = 20000, poll_interval: float = 0.05):
        self._transport = transport
        self._opener = opener
        self._poll = poll_interval
        self._write_lock = threading.Lock()
        self.bus_lock = threading.Lock()
        self._handlers: list[LineHandler] = []
        self._handlers_lock = threading.Lock()
        self._buf = bytearray()
        self._log: deque[LogEntry] = deque(maxlen=log_size)
        self._log_lock = threading.Lock()
        self._log_listeners: list[Callable[[LogEntry], None]] = []
        self._error_listeners: list[Callable[[Exception], None]] = []
        self.unclaimed: deque[str] = deque(maxlen=1000)
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if transport is None:
            self._stop.set()  # not open
        else:
            self._start_reader()

    def _start_reader(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="s3000-reader", daemon=True)
        self._thread.start()

    @property
    def is_open(self) -> bool:
        return self._transport is not None and not self._stop.is_set()

    @property
    def can_reopen(self) -> bool:
        return self._opener is not None

    def open(self) -> None:
        """Open the port with the opener (a no-op while open).  Raises :class:`TransportError`."""
        if self.is_open:
            return
        self.reopen()

    def reopen(self) -> None:
        """Close the port (if open) and open it again with the opener; the channel, its handlers and
        its log stay.  Without an opener (a simulator) only the reader is restarted.  Raises
        :class:`TransportError` when the port cannot be opened (the channel stays closed)."""
        self._stop.set()
        if self._thread is not None and threading.current_thread() is not self._thread:
            self._thread.join(timeout=2)
        if self._opener is not None and self._transport is not None:
            try:
                self._transport.close()
            except Exception:  # noqa: BLE001 - it is being replaced
                pass
        self._buf.clear()
        self._forget_connection()
        if self._opener is not None:
            self._transport = None
            try:
                self._transport = self._opener()
            except Exception as exc:  # noqa: BLE001
                self.error = exc
                self._append_log(LogEntry(time.time(), "NOTE", b"", f"port not opened: {exc}"))
                raise exc if isinstance(exc, TransportError) else TransportError(str(exc)) from exc
        self.error = None
        self._start_reader()
        self._append_log(LogEntry(time.time(), "NOTE", b"", "port opened"))

    def _forget_connection(self) -> None:
        """(subclasses) forget the state of the previous connection."""

    # ------------------------------------------------------------------ handlers
    def add_handler(self, handler: LineHandler, *, first: bool = False) -> None:
        with self._handlers_lock:
            if first:
                self._handlers.insert(0, handler)
            else:
                self._handlers.append(handler)

    def add_log_listener(self, listener: Callable[[LogEntry], None]) -> None:
        self._log_listeners.append(listener)

    def add_error_listener(self, listener: Callable[[Exception], None]) -> None:
        self._error_listeners.append(listener)

    # ------------------------------------------------------------------ log
    def note(self, text: str) -> None:
        """Add a free-text annotation to the raw log."""
        self._append_log(LogEntry(time.time(), "NOTE", b"", text))

    def _append_log(self, entry: LogEntry) -> None:
        with self._log_lock:
            self._log.append(entry)
        for listener in list(self._log_listeners):
            try:
                listener(entry)
            except Exception:  # pragma: no cover - listener bugs must not kill I/O
                pass

    def log_entries(self) -> list[LogEntry]:
        with self._log_lock:
            return list(self._log)

    def dump_log(self, path: str) -> None:
        """Write the raw log to a text file (one entry per line)."""
        with open(path, "w", encoding="utf-8") as fh:
            for entry in self.log_entries():
                fh.write(entry.format() + "\n")

    @property
    def partial(self) -> bytes:
        """Bytes received since the last CR (retained until :meth:`discard_partial`)."""
        return bytes(self._buf)

    def discard_partial(self, note: str = "") -> bytes:
        """Drop the bytes received since the last CR (a broken reply, before a read is retried);
        logged.  Returns them."""
        data = bytes(self._buf)
        if data:
            del self._buf[: len(data)]
            self._append_log(LogEntry(time.time(), "RX", data, note or "partial line discarded"))
        return data

    # ------------------------------------------------------------------ I/O
    @property
    def closed(self) -> bool:
        return self._stop.is_set()

    def send_line(self, text: str, *, note: str = "") -> None:
        """Encode, terminate with CR and write one line. Does not wait for a reply."""
        data = validate_line_text(text)
        if self._stop.is_set() or self._transport is None:
            raise TransportError("port not open" + (f": {self.error}" if self.error else ""))
        with self._write_lock:
            self._transport.write(data)
            self._append_log(LogEntry(time.time(), "TX", data, note))

    def _run(self) -> None:
        stop, transport = self._stop, self._transport  # this connection's (a reopen makes new ones)
        while not stop.is_set():
            try:
                chunk = transport.read(self._poll)
            except Exception as exc:
                if stop.is_set():
                    break
                self.error = exc
                self._append_log(LogEntry(time.time(), "NOTE", b"", f"transport error: {exc}"))
                stop.set()
                for listener in list(self._error_listeners):
                    try:
                        listener(exc)
                    except Exception:  # pragma: no cover
                        pass
                break
            if chunk:
                self._feed(chunk)

    def _feed(self, chunk: bytes) -> None:
        self._buf.extend(chunk)
        while True:
            idx = self._buf.find(CR)
            if idx < 0:
                return
            raw = bytes(self._buf[: idx + 1])
            del self._buf[: idx + 1]
            self._append_log(LogEntry(time.time(), "RX", raw))
            # The manual documents CR only. Tolerate a stray LF for parsing but keep it in the log.
            text = raw[:-1].decode("ascii", errors="replace").strip("\n")
            if not text:
                continue
            self._dispatch(text, raw)

    def _dispatch(self, text: str, raw: bytes) -> None:
        with self._handlers_lock:
            handlers: Iterable[LineHandler] = list(self._handlers)
        for handler in handlers:
            try:
                if handler(text, raw):
                    return
            except Exception as exc:  # pragma: no cover - defensive
                self._append_log(LogEntry(time.time(), "NOTE", b"", f"handler error: {exc!r}"))
        self.unclaimed.append(text)
        self._append_log(LogEntry(time.time(), "NOTE", b"", f"unclaimed line {text!r}"))

    def close(self) -> None:
        self._stop.set()
        try:
            if self._transport is not None:
                self._transport.close()
        finally:
            if self._thread is not None and threading.current_thread() is not self._thread:
                self._thread.join(timeout=2)


#: a line on the stage controller's own port: ``*0`` C (an answer) / D (a message that starts an
#: exchange), the sender (``001`` the PC, ``010`` the controller), ``A``, a sequence letter, ``--``, the line
_RE_FRAME = re.compile(r"\*0([CD])0(01|10)A([A-Z])--(.*)$")
FRAME_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


class FramedLineChannel(LineChannel):
    """The stage controller on its own port (docs/s3000/stage_controller_link.md): every line the
    PC sends is framed ``*0D001A<letter>--<command without '#'>`` with a letter one higher each time
    (A … Z, then A again); the controller answers ``*0C010A<the same letter>--<reply>`` and sends its
    own messages (motion events, limit / touch lines) as ``*0D010A<its letter>--<line>``.

    The handlers see the bare lines, as on the SEM relay.  An answer is passed on once, for a letter
    still outstanding (sent, not answered, not given up – a halt may go out while a read waits); any
    other answer is late (its request was given up: :meth:`drop_outstanding`) and is logged and dropped.  Bytes before ``*0``
    (seen after the port was opened) are ignored; a line with no frame is logged and dropped."""

    def __init__(self, transport: Transport, **kw):
        self._letter_i = -1
        #: the letter of the last line sent (None before the first)
        self.letter: str | None = None
        self.late_replies = 0
        self._outstanding: dict[str, float] = {}  # letter -> time sent, answer not seen yet
        super().__init__(transport, **kw)

    def _forget_connection(self) -> None:
        self.drop_outstanding()

    def drop_outstanding(self) -> None:
        """The client gave up waiting: an answer to anything sent so far is late from now on."""
        with self._write_lock:
            self._outstanding.clear()

    def drop_letters(self, letters) -> None:
        """Answers to these lines are late from now on (dummy reads: nobody waits for them)."""
        with self._write_lock:
            for letter in letters:
                self._outstanding.pop(letter, None)

    def send_line(self, text: str, *, note: str = "") -> str:
        """Send *text* framed; returns its letter."""
        cmd = text[1:] if text.startswith("#") else text
        validate_line_text(cmd)
        with self._write_lock:  # the letter and the write together: two senders never swap letters
            self._letter_i = (self._letter_i + 1) % len(FRAME_LETTERS)
            letter = self.letter = FRAME_LETTERS[self._letter_i]
            data = validate_line_text(f"*0D001A{self.letter}--{cmd}")
            if self._stop.is_set() or self._transport is None:
                raise TransportError("port not open" + (f": {self.error}" if self.error else ""))
            self._outstanding[self.letter] = time.monotonic()
            self._transport.write(data)
            self._append_log(LogEntry(time.time(), "TX", data, note))
            return letter

    def _dispatch(self, text: str, raw: bytes) -> None:
        i = text.find("*0")
        m = _RE_FRAME.match(text[i:]) if i >= 0 else None
        if m is None:
            self.unclaimed.append(text)
            self._append_log(LogEntry(time.time(), "NOTE", b"", f"line without the stage frame dropped: {text!r}"))
            return
        kind, letter, line = m[1], m[3], m[4]
        if kind == "C":
            with self._write_lock:
                ours = self._outstanding.pop(letter, None) is not None
            if not ours:
                self.late_replies += 1
                self._append_log(LogEntry(time.time(), "NOTE", b"",
                                          f"late answer {letter} (last sent: {self.letter}) dropped: {line!r}"))
                return
        if not line:
            return
        super()._dispatch(line, raw)
