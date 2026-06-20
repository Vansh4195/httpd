"""Bounded thread pool with a bounded job queue (backpressure).

HTTP serving is I/O-bound (socket and file reads release the GIL), so a thread
pool is the right concurrency model. The bounded queue provides backpressure:
when it is full, ``submit`` returns False and the caller closes the connection
rather than unboundedly buffering work.
"""
from __future__ import annotations

import queue
import threading
from typing import Callable

__all__ = ["ThreadPool"]

_SENTINEL = object()


class ThreadPool:
    def __init__(self, workers: int, queue_factor: int = 4):
        if workers < 1:
            raise ValueError("workers must be >= 1")
        self.workers = workers
        self._queue: queue.Queue = queue.Queue(maxsize=workers * queue_factor)
        self._threads: list[threading.Thread] = []
        self._started = False
        self._shutdown = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            for i in range(self.workers):
                t = threading.Thread(target=self._worker, name=f"httpd-worker-{i}", daemon=True)
                t.start()
                self._threads.append(t)

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job is _SENTINEL:
                    return
                try:
                    job()
                except Exception:  # noqa: BLE001 - a worker must never die
                    import traceback

                    traceback.print_exc()
            finally:
                self._queue.task_done()

    def submit(self, job: Callable[[], None], timeout: float = 0.0) -> bool:
        """Enqueue a job. Return False if the queue is full (backpressure)."""
        if self._shutdown:
            return False
        try:
            if timeout > 0:
                self._queue.put(job, timeout=timeout)
            else:
                self._queue.put_nowait(job)
            return True
        except queue.Full:
            return False

    def shutdown(self, wait: bool = True, timeout: float | None = None) -> None:
        """Stop accepting work and (optionally) join workers within ``timeout``."""
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
        # Push one sentinel per worker so each exits its loop.
        for _ in self._threads:
            try:
                self._queue.put_nowait(_SENTINEL)
            except queue.Full:
                # If the queue is saturated, block briefly to deliver sentinels.
                self._queue.put(_SENTINEL)
        if wait:
            deadline_per = timeout
            for t in self._threads:
                t.join(timeout=deadline_per)

    @property
    def qsize(self) -> int:
        return self._queue.qsize()
