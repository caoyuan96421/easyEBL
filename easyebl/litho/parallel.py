"""Compiling on all the CPUs: one shared pool of worker processes for the litho compile.

A large job is cut into parts of runs; each part is compiled by a worker process straight into the
job's shared memory (nothing large is sent back).  Processes, not threads: the compile is many small
numpy passes, which in threads of one process wait on each other (the GIL).  The workers are started
once (the first large compile, or :func:`warm`) and kept.
"""
from __future__ import annotations

import atexit
import concurrent.futures
import multiprocessing
import os
import threading

__all__ = ["workers", "pmap", "warm", "shutdown", "Unavailable"]

_pool: concurrent.futures.ProcessPoolExecutor | None = None
_lock = threading.Lock()


class Unavailable(RuntimeError):
    """No worker processes (they could not start, or one died): do the work here instead."""


def workers() -> int:
    """How many worker processes compile side by side: half the logical CPUs (about the cores – the
    compile is bound by memory traffic: more processes than that only wait on each other; an
    i7-12700, 20 logical CPUs: 10 processes 1.5 s, 20 processes 2.6 s); Windows: at most 61."""
    n = max(1, (os.cpu_count() or 2) // 2)
    return min(n, 61) if os.name == "nt" else n


def _get_pool() -> concurrent.futures.ProcessPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            if multiprocessing.parent_process() is not None:
                raise Unavailable("in a worker process")
            try:
                _pool = concurrent.futures.ProcessPoolExecutor(
                    workers(), mp_context=multiprocessing.get_context("spawn"))
            except Exception as e:  # noqa: BLE001
                raise Unavailable(str(e)) from e
        return _pool


def _reset() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


def _noop(_=None) -> int:
    return os.getpid()


def warm() -> None:
    """Start the worker processes now (in the background), so the first large compile need not wait for
    them."""
    try:
        pool = _get_pool()
        for _ in range(workers()):
            pool.submit(_noop)
    except Exception:  # noqa: BLE001 - started on first use instead
        pass


def pmap(fn, items, progress=None) -> list:
    """``[fn(x) for x in items]`` on the worker processes (in order; the first error raised).  *fn* and
    the items must pickle.  :class:`Unavailable` when the workers cannot run it.  ``progress(fraction)``
    after each result (it may raise to stop: the items not started are cancelled)."""
    items = list(items)
    pool = _get_pool()
    try:
        futs = [pool.submit(fn, x) for x in items]
    except Exception as e:  # noqa: BLE001 - a broken / shut-down pool
        _reset()
        raise Unavailable(str(e)) from e
    try:
        out = []
        for f in futs:
            out.append(f.result())
            if progress is not None:
                progress(len(out) / len(futs))
        return out
    except concurrent.futures.process.BrokenProcessPool as e:
        _reset()
        raise Unavailable(str(e)) from e
    finally:
        for f in futs:
            f.cancel()


def shutdown() -> None:
    """Stop the worker processes."""
    _reset()


atexit.register(shutdown)
