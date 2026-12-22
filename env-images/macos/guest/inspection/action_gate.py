"""Lease gate: queued operations wait; reservation drains existing work before lease starts."""

from contextlib import contextmanager
import secrets
import math
import threading
import time


class GateError(RuntimeError):
    code = "ACTION_LOCKED"


class ActionGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.token = None
        self.expires = 0
        self.active = 0
        self.reserved = False

    def _expire(self):
        if self.token and not self.reserved and time.monotonic() >= self.expires:
            self.token = None
            self.condition.notify_all()

    def acquire(self, lease_s=10, timeout_s=10, idle=None, takeover=False):
        if (
            any(type(v) not in (int, float) or not math.isfinite(v) for v in (lease_s, timeout_s))
            or not 0 < lease_s <= 30
            or not 0 <= timeout_s <= 30
        ):
            raise ValueError("Gate lease/timeout out of bounds")
        deadline = time.monotonic() + timeout_s
        with self.condition:
            if takeover:
                self.token = None
                self.reserved = False
                self.condition.notify_all()
            while True:
                self._expire()
                if not self.token:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise GateError("Timed out waiting for external lease")
                self.condition.wait(min(remaining, 0.05))
            token = self.token = secrets.token_hex(32)
            self.reserved = True
            try:
                while self.active or (idle and not idle()):
                    if self.token != token:
                        raise GateError("Reservation superseded by shutdown")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise GateError("In-flight work did not finish")
                    self.condition.wait(min(remaining, 0.02))
                if self.token != token:
                    raise GateError("Reservation superseded by shutdown")
                self.expires = time.monotonic() + lease_s
                self.reserved = False
                return {"token": token, "lease_s": lease_s}
            except Exception:
                if self.token == token:
                    self.token = None
                    self.reserved = False
                self.condition.notify_all()
                raise

    def check(self, token):
        with self.condition:
            self._expire()
            if not self.token or not secrets.compare_digest(self.token, token):
                raise GateError("Invalid or expired gate token")

    def release(self, token):
        with self.condition:
            self.check(token)
            self.token = None
            self.condition.notify_all()

    @contextmanager
    def operation(self, timeout_s=60):
        deadline = time.monotonic() + timeout_s
        with self.condition:
            while True:
                self._expire()
                if not self.token:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise GateError("Timed out waiting for operation gate")
                self.condition.wait(min(remaining, 0.05))
            self.active += 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()
