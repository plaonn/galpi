"""The one connection Store keeps open for looking, and what has to be done because it stays open.

A connection that is the last one on the file folds the write-ahead log into it and removes -wal and -shm as it closes, so one look cost disk
writes and syncs, and the pages it had read were forgotten with it. While this one is open no other connection is the last.

One has it at a time and nobody waits for it: whoever finds it lent is given a connection of their own, as every look was before.
"""

from contextlib import closing
import os
import sqlite3
import threading
import time
import weakref

CACHE_KIB = 8000  # pages this one holds from a look to the next, until something is written. The others live for one call and keep SQLite's own few
EMPTY_EVERY = 55  # minimum seconds between tries; an early wake can delay the next try until the following loop turn


class Lent(sqlite3.Connection):
    """The kept connection. close() gives it back, so that `with closing(...)` means to its borrower what it always did."""

    home = None  # whom to give it back to, while lent

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.borrower = threading.get_ident()  # opening it is part of the first borrowing
        self.cursors = weakref.WeakSet()

    def cursor(self, factory=sqlite3.Cursor):
        if self.borrower != threading.get_ident():  # held on to after it was given back: never used by two at once
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        made = super().cursor(factory)
        self.cursors.add(made)
        return made

    def execute(self, sql, parameters=()):  # SQLite's own makes its cursor without asking cursor()
        return self.cursor().execute(sql, parameters)

    def close(self):
        home, self.home = self.home, None
        if home:
            home.give_back(self)

    def shut(self):
        super().close()


class Reader:
    def __init__(self, store):
        self.store = weakref.proxy(store)  # no circle: a store that is let go of closes what it kept at once
        self.mutex = threading.Lock()  # over lent, closed and held changing hands; nothing is waited for while it is held
        self.lent = self.closed = False
        self.held = self.file = self.shut = None  # the connection, which file it was opened on, and what closes it for good
        self.emptied, self.tick = None, time.monotonic

    def borrow(self):
        """A connection to look with, which the caller closes like any other."""
        with self.mutex:
            ours = not self.lent
            self.lent = True
        if not ours:
            return self.store._connect()
        try:
            file = self._file()
            if self.held and self.file != file:  # another file is at the path now: a connection opened anew always read the one that is there
                self._drop()
            if file is not None:
                if not self.held:
                    db = self.store._connect(factory=Lent, check_same_thread=False)  # used by one thread at a time, though not always the same one
                    self.held, self.file, self.shut = db, file, weakref.finalize(self, db.shut)  # the file as it was before it was opened
                    self.shut.atexit = False
                    db.execute(f"PRAGMA cache_size=-{CACHE_KIB}")
                self.held.home, self.held.borrower = self, threading.get_ident()
                return self.held
        except BaseException:
            self._back(False)
            raise
        self._back(True)  # there is no file: nothing to keep, and a connection of one's own does what it always did
        return self.store._connect()

    def give_back(self, db):
        """Kept with nothing of the look left on it, or else closed for good."""
        clean = False
        try:
            for cursor in list(db.cursors):  # one not read to its end holds on to what it saw even after ROLLBACK: later looks would see that
                cursor.close()
            db.rollback()
            clean = not db.in_transaction
        except sqlite3.Error:
            pass  # the answer stands; the connection does not
        finally:
            db.borrower = None
            self._back(clean)

    def _back(self, keep):
        if not keep:
            self._drop()
        with self.mutex:
            self.lent = False
            over = self.closed
            if over:
                shut, self.held, self.shut = self.shut, None, None
        if over and shut:
            shut()

    def _drop(self):
        """By whoever has it lent."""
        shut, self.held, self.shut = self.shut, None, None
        if shut:
            shut()

    def _file(self):
        try:
            found = os.stat(self.store.path)
        except OSError:
            return None
        return found.st_dev, found.st_ino

    def close(self):
        """Keep nothing from now on: an idle connection is closed here, and a lent one by its borrower. No error for either."""
        with self.mutex:
            self.closed = True
            shut = None
            if not self.lent:
                shut, self.held, self.shut = self.shut, None, None
        if shut:
            shut()

    def empty_log(self):
        """No close empties the log while a connection is kept, and it holds pages as they were before words were deleted or shortened. So it is
        emptied here without waiting for anybody: busy now, it is tried again on a later loop turn. An empty one is left alone, so a quiet
        minute writes nothing."""
        if self.emptied is not None and self.tick() - self.emptied < EMPTY_EVERY:
            return
        try:
            if os.path.getsize(os.path.realpath(self.store.path) + "-wal"):
                self.emptied = self.tick()
                if self.store.watcher is not None and self.store.watcher.checkpoint() is not None:
                    return
                with closing(self.store._connect(timeout=0)) as db:
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except (OSError, sqlite3.Error):
            pass  # no log, or a busy database: nothing that should stop whoever settles
