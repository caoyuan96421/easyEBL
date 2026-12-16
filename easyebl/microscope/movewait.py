"""A modal "stage moving" dialog for programmed moves (lithography, scripts with a GUI).

While the stage moves the microscope port carries nothing else, so a subsystem
that moves the stage on its own shows :class:`StageMoveDialog`: it blocks the
user's interaction with the application, shows the target and the live
positions / axis states (and how far each axis is still off while it settles),
offers STOP, and closes by itself when the move ends.

A move that fails keeps the dialog open with the error and asks: **Retry** – the same targets again
(:meth:`~easyebl.microscope.stage.StageControl.retry`) – or **Abort** (Esc): the dialog closes and the error
goes to whatever asked for the move.  Not asked: a move that was stopped (STOP), a refused target
(``ValueError``).  The last try's Future is :attr:`StageMoveDialog.future`.

* :func:`run_blocking_move` – on the GUI thread: start a move, show the dialog
  until it ends, return the final positions (raises the move's error).
* :class:`StageMoveDialog` ``(stage, future)`` – for a move started elsewhere (e.g.
  on a worker thread): open it on the GUI thread with :meth:`QDialog.exec` or
  :meth:`QDialog.open`; it closes when *future* is done.
"""
from __future__ import annotations

import concurrent.futures

from PySide6 import QtCore, QtWidgets

from .stage import AXES, StageControl

__all__ = ["StageMoveDialog", "run_blocking_move"]


def _describe(targets: dict, relative: bool, stage: StageControl) -> str:
    return ", ".join(f"{a} {'by ' if relative else ''}{v:{'+' if relative else ''}g} {stage.unit(a)}"
                     for a, v in targets.items())


class StageMoveDialog(QtWidgets.QDialog):
    """Modal wait dialog for one stage move (see the module docstring)."""

    def __init__(self, stage: StageControl, future: concurrent.futures.Future, description: str = "",
                 parent=None, check=None, cancelled=None):
        """*check*: ``f(final positions)`` → why the move is not good enough (asked like an error), or None.
        *cancelled*: ``f()`` → True: what asked for the move was cancelled – close without asking."""
        super().__init__(parent)
        self.stage, self.future = stage, future
        self.check, self.cancelled = check, cancelled or (lambda: False)
        self.notes: list = []  # what failed and what the user chose, in turn
        self.problem: str | None = None  # the error shown (Retry / Abort)
        self._stops = stage.stop_count
        self.setWindowTitle("Stage moving")
        self.setModal(True)
        self.setWindowFlag(QtCore.Qt.WindowCloseButtonHint, False)
        lay = QtWidgets.QVBoxLayout(self)
        self.l_head = head = QtWidgets.QLabel("Stage moving" + (f": {description}" if description else ""))
        head.setStyleSheet("font-weight:bold")
        head.setWordWrap(True)
        lay.addWidget(head)
        note = QtWidgets.QLabel("The microscope port is reserved for the move: SEM settings wait until it ends.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#999")
        lay.addWidget(note)
        self.l_pos = QtWidgets.QLabel()
        self.l_pos.setStyleSheet("font-family:Consolas")
        lay.addWidget(self.l_pos)
        self.l_error = QtWidgets.QLabel()
        self.l_error.setWordWrap(True)
        self.l_error.setStyleSheet("color:#ff6b6b;font-weight:bold")
        self.l_error.hide()
        lay.addWidget(self.l_error)
        self.bar = bar = QtWidgets.QProgressBar()
        bar.setRange(0, 0)  # busy indicator
        lay.addWidget(bar)
        self.b_stop = QtWidgets.QPushButton("STOP")
        self.b_stop.setMinimumHeight(40)
        self.b_stop.setStyleSheet("QPushButton{background:#c62828;color:white;font-weight:bold}")
        self.b_stop.clicked.connect(self.stop)
        lay.addWidget(self.b_stop)
        row = QtWidgets.QHBoxLayout()
        self.b_retry = QtWidgets.QPushButton("Retry")
        self.b_retry.setToolTip("move to the same targets again")
        self.b_retry.clicked.connect(self.retry)
        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_abort.setToolTip("give this move up: the error goes to what asked for the move")
        self.b_abort.clicked.connect(self.abort)
        for b in (self.b_retry, self.b_abort):
            b.setMinimumHeight(40)
            b.setAutoDefault(False)  # Enter does not answer by accident
            b.hide()
            row.addWidget(b)
        lay.addLayout(row)
        self.stopped = False
        self._timer = QtCore.QTimer(self, interval=200, timeout=self._tick)
        self._timer.start()
        self._show_positions()  # (a move already over is noticed by the timer, when the dialog runs)

    def stop(self):
        self.stopped = True
        self.stage.stop()
        self.b_stop.setEnabled(False)
        self.b_stop.setText("STOP sent – waiting for the axes")

    def _show_positions(self):
        st = self.stage
        rows = []
        for a in AXES:
            p = st.positions.get(a)
            v = "—" if p is None else (f"{p:12,.1f}" if st.unit(a) == "µm" else f"{p:12.3f}")
            rows.append(f"{a}  {v} {st.unit(a):2s}  {st.motion_state(a)}")
        off = st.settling
        if off:
            rows.append("settling: " + ", ".join(
                f"{a} {d:+.2f} {st.unit(a)}" if st.unit(a) == "µm" else f"{a} {d:+.4f} {st.unit(a)}"
                for a, d in off.items() if abs(d) > st.settle_tol.get(a, 0.0)) + " off")
        self.l_pos.setText("\n".join(rows))

    def _tick(self):
        self._show_positions()
        if self.problem is not None:
            if self.cancelled():  # (e.g. the run was aborted meanwhile)
                self.abort()
            return
        if not self.future.done():
            return
        if self._ok():
            why = self.check(self.future.result()) if self.check is not None else None
            if why is None:
                self._timer.stop()
                self.done(QtWidgets.QDialog.Accepted)
                return
        else:
            if (self.stopped or self.future.cancelled() or self.cancelled() or self.stage.stop_count != self._stops
                    or isinstance(self.future.exception(), (ValueError, concurrent.futures.CancelledError))):
                self._timer.stop()
                self.done(QtWidgets.QDialog.Rejected)
                return
            e = self.future.exception()
            why = f"{type(e).__name__}: {e}"
        self._ask(why)

    def _ask(self, why: str) -> None:
        """The move failed (*why*): Retry or Abort."""
        self.problem = why
        self.notes.append(f"stage move failed: {why}")
        self.setWindowTitle("Stage move failed")
        self.l_error.setText(f"The move failed – {why}")
        self._buttons(True)
        QtWidgets.QApplication.beep()

    def _buttons(self, failed: bool) -> None:
        for w in (self.l_error, self.b_retry, self.b_abort):
            w.setVisible(failed)
        for w in (self.bar, self.b_stop):
            w.setVisible(not failed)

    def retry(self) -> None:
        if self.problem is None:
            return
        self.notes.append("stage move: Retry")
        self._stops = self.stage.stop_count
        try:
            self.future = self.stage.retry(self.future)
        except Exception as e:  # noqa: BLE001 - not started (busy, no answer, …): asked again
            self._ask(f"{type(e).__name__}: {e}")
            return
        self.problem = None
        self.setWindowTitle("Stage moving")
        self._buttons(False)

    def abort(self) -> None:
        if self.problem is None:
            return
        self.notes.append("stage move: Abort")
        self._timer.stop()
        self.done(QtWidgets.QDialog.Rejected)

    def _ok(self) -> bool:
        f = self.future
        return not f.cancelled() and f.exception() is None

    def reject(self):  # Esc: STOP, the dialog stays until the move has ended; after an error: Abort
        if self.problem is not None:
            self.abort()
        elif not self.future.done():
            self.stop()


def run_blocking_move(stage: StageControl, targets: dict, relative: bool = False, approach: bool = True,
                      parent=None) -> dict:
    """Move and wait with :class:`StageMoveDialog` (GUI thread); the final positions, or the move's
    exception (:class:`~easyebl.microscope.stage.StageBusy`, ``MotionError``, ``CancelledError``)."""
    fut = stage.move(targets, relative=relative, approach=approach)
    d = StageMoveDialog(stage, fut, _describe(targets, relative, stage), parent)
    d.exec()
    d.deleteLater()
    return d.future.result(0)
