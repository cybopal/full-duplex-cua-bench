"""Standard-library logging and bounded text helpers shared across processes."""

import datetime
import fcntl
import json
import os
import threading
import time


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def clip(text, limit):
    if len(text) <= limit:
        return text
    marker = "\n[TRUNCATED: original_chars=%d; limit=%d]" % (len(text), limit)
    return text[: max(0, limit - len(marker))] + marker


class Timeline:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.Lock()

    def log(self, event, **data):
        row = {"timestamp": utc(), "monotonic_s": time.monotonic(), "event": event, **data}
        encoded = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode()
        with self.lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                pending = memoryview(encoded)
                while pending:
                    pending = pending[os.write(fd, pending) :]
            finally:
                os.close(fd)
        return row


def summary(value, limit=2000):
    return clip(json.dumps(value, ensure_ascii=False, default=str), limit)
