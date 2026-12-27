"""The list as it was last made, for the next screen that asks while it is still so.

Nobody is given it who was not let in first: that is looked at for every request, before this. It is given only while nothing was written since it was
made (changes.py), the same assistants are registered, and no moment has passed at which the same records would be told differently. What a program beside
the server writes is not counted, so it is never older than AGE."""

import time

AGE = 10  # seconds


class Told(dict):
    """An answer with the first second at which it would be another one though nothing was written."""

    def __init__(self, holds, *given):
        super().__init__(*given)
        self.holds = holds


class Kept:
    def __init__(self, age=AGE, clock=time.monotonic):
        self.age, self.clock, self.last = age, clock, None

    def put(self, version, members, holds, value):
        """version: as it was before the records were read, so that what was written meanwhile makes this one old."""
        self.last = (version, members, holds, self.clock() + self.age, value)

    def get(self, version, members, now):
        """(version, value), or None."""
        last = self.last
        if last and last[:2] == (version, members) and now < last[2] and self.clock() < last[3]:
            return last[0], last[4]
