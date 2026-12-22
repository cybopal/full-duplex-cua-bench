"""Single-flight background sensor; heartbeats never certify a stalled scan."""

from concurrent.futures import ThreadPoolExecutor
import time


class ScanWorker:
    def __init__(self, clock=time.monotonic, max_age_s=7):
        self.clock, self.max_age_s = clock, max_age_s
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.started = self.completed = None

    def submit(self, function, *args):
        if self.future is not None:
            raise RuntimeError("Scan already in flight")
        self.started = self.clock()
        self.future = self.pool.submit(function, *args)

    def poll(self):
        now = self.clock()
        if self.started is not None and now - self.started > self.max_age_s:
            raise RuntimeError("Code-entry scan exceeded freshness budget")
        if self.future is None or not self.future.done():
            return None
        result = self.future.result()
        self.future = None
        self.completed = now
        self.started = None
        return result

    def close(self):
        self.pool.shutdown(wait=True)
