"""Whose turn it is to read. Building the list or a conversation takes thousands of small questions to the database, and several of them at once in one
process take many times longer than one after another. So they go one at a time, and whoever is served last is told so instead of being kept."""

import asyncio
from contextlib import asynccontextmanager
from itertools import count
import time

import latency

AT_ONCE = 1  # measured: with two or more at once all of them together take longer, and what is written meanwhile waits longer too
PATIENCE = 10  # seconds one waits for its turn. The screen keeps what it shows and asks again
OVERDUE = 2  # seconds after which one goes before all who came later, whatever they ask for: otherwise conversations could keep the list out for good
WAITING = 16  # that many wait at most: more screens than that are not one person looking


class Crowded(Exception):
    """No turn came in time."""


class Turns:
    """For one event loop. A turn is waited for without holding a thread, which writes need too."""

    def __init__(self, at_once=AT_ONCE, patience=PATIENCE, waiting=WAITING, overdue=OVERDUE):
        self.at_once, self.patience, self.most, self.overdue = at_once, patience, waiting, overdue
        self.running, self.line, self.order = 0, {}, count()  # line: (rank, order) -> (what tells the one waiting, since when)

    @asynccontextmanager
    async def turn(self, rank=0):
        """rank: the lowest goes first; among the same, and among those who are overdue, who came first."""
        with latency.stage("gate"):
            await self._enter(rank)
        try:
            yield
        finally:
            self._leave()

    async def _enter(self, rank):
        if self.running < self.at_once:
            self.running += 1
            return
        if len(self.line) >= self.most:
            raise Crowded
        place = (rank, next(self.order))
        called = asyncio.get_running_loop().create_future()
        self.line[place] = called, time.monotonic()
        try:
            await asyncio.wait({called}, timeout=self.patience)
        except asyncio.CancelledError:
            if called.done():  # called and gone at the same moment: the turn goes on to the next
                self._leave()
            raise
        finally:
            self.line.pop(place, None)
        if not called.done():
            raise Crowded

    def _leave(self):
        if self.line:
            late = time.monotonic() - self.overdue
            first = min(self.line, key=lambda place: (0, place[1]) if self.line[place][1] <= late else (1, *place))
            self.line.pop(first)[0].set_result(None)  # the turn is handed over: nobody new slips in between
        else:
            self.running -= 1
