"""That something was written, and nothing of what. A screen asks to be told (GET /api/wait) and then reads as it always has."""

import asyncio
import secrets
import threading

import latency

WAITERS = 32  # requests that may wait at once: each holds a connection


class Busy(Exception):
    """No more may wait, or this server is stopping."""


def _tell(told):
    if not told.done():
        told.set_result(None)


class Changes:
    """The version of what this process has committed: `start.count`. It is in memory only. A new start has a new name, so nothing from before is taken
    for seen. What another process writes is not counted: screens still ask for everything from time to time."""

    def __init__(self, limit=WAITERS):
        self.limit, self.start, self.count, self.closing = limit, secrets.token_hex(8), 0, False
        self.lock, self.waiting = threading.Lock(), {}  # future -> its event loop

    def _name(self):
        return f"{self.start}.{self.count}"

    def version(self):
        with self.lock:
            return self._name()

    def bump(self):
        """Something was committed, on whatever thread. Returns the versions before and after."""
        with self.lock:
            before = self._name()
            self.count += 1
            after, woken, self.waiting = self._name(), self.waiting, {}
        self._wake(woken)
        return before, after

    def close(self):
        """The server is stopping: nobody is kept waiting, and nobody new."""
        with self.lock:
            self.closing, woken, self.waiting = True, self.waiting, {}
        self._wake(woken)

    @staticmethod
    def _wake(woken):
        for told, loop in woken.items():
            try:
                loop.call_soon_threadsafe(_tell, told)
            except RuntimeError:  # its loop is gone, and whoever waited with it
                pass

    async def wait(self, seen, seconds, gone):
        """The version: at once if it is not `seen`, else when it changes, after `seconds`, or when `gone()` returns (whoever asked hung up)."""
        loop = asyncio.get_running_loop()
        told = loop.create_future()
        with self.lock:  # compared and put down in one step, so no write falls between
            if self.closing:
                raise Busy
            if self._name() != seen:
                return self._name()
            if len(self.waiting) >= self.limit:
                raise Busy
            self.waiting[told] = loop
        left, began = loop.create_task(gone()), loop.time()
        try:
            await asyncio.wait({told, left}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            latency.waited(min(loop.time() - began, seconds))  # held longer than asked is lateness, and counts
            with self.lock:
                self.waiting.pop(told, None)
            if not left.cancel() and not left.cancelled():
                left.exception()  # looked at, so that it is not reported as forgotten
        if self.closing:
            raise Busy
        return self.version()
