"""What gave or took away the reading of an attached file, kept apart from the database and from its backups.

A backup is the records as they were. Restored alone it would bring back a file deleted since, and a share taken back since. Every grant, every
taking back and every deletion is therefore also written here, one line each, in order, and a restore plays what came after its copy.

The folder holds `events` (append only), `key` and `lock`. Each line carries an HMAC of itself and of the line before under the key, so a changed,
dropped or reordered line is seen. A list cut off at the end looks like an older list: whoever trusts it must bring a later point it has to reach
(the database's own, a backup's, or an independent signed head/checkpoint kept outside the data and restore directories). The key is not in the
database, not in a backup and not the backup's key.

A line names a file by the random name it is stored under, an assistant by name and by its registration mark, and a time. Nothing of the file.
"""

from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat

EXERCISE = "exercise"  # in the folder of a copy that a restore exercise may write to
KINDS = ("grant", "revoke", "delete")
FIELDS = ("n", "uid", "at", "kind", "stored", "who", "registration")


class Broken(Exception):
    """The journal or its checkpoint is not there, not whole, not this key's, or older than it has to be. Nothing is to be decided from it."""


def _mac(key, before, value):
    return hmac.new(key, before.encode() + b"\n" + json.dumps(value, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def _signed_mac(key, what, body_text):
    return hmac.new(key, f"{what}\n{body_text}".encode(), hashlib.sha256).hexdigest()


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_regular(path):
    """Read a regular file without following symlinks."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def parse_key_hex(text):
    """Parse and validate a hex journal key (at least 32 bytes)."""
    try:
        key = bytes.fromhex(str(text).strip())
    except ValueError:
        raise Broken("the journal's key cannot be read") from None
    if len(key) < 32:
        raise Broken("the journal's key is too short")
    return key


class Read:
    """A journal as it was read and checked."""

    def __init__(self, ident, first, events, length):
        self.ident, self.first, self.events, self.length = ident, first, events, length  # length: bytes of whole lines

    @property
    def head(self):
        """(number of events, mac of the last)."""
        return (len(self.events), self.events[-1]["mac"]) if self.events else (0, self.first)

    def holds(self, n, mac):
        """Whether it reaches that point, and by the same history."""
        return type(n) is int and 0 <= n <= len(self.events) and hmac.compare_digest(str(mac), self.events[n - 1]["mac"] if n else self.first)


class Journal:
    def __init__(self, folder, key=None, checkpoint=None, key_bytes=None):
        self.folder = Path(folder)
        self.events_at = self.folder / "events"
        self.key_at = Path(key) if key else self.folder / "key"
        self.checkpoint_at = Path(checkpoint) if checkpoint else None
        self._key_bytes = bytes(key_bytes) if key_bytes is not None else None

    def exists(self):
        return self.events_at.exists()

    def exercise_id(self):
        """The mark of a copy made for a restore exercise, or None for a journal in use. Never the same journal can be both."""
        path = self.folder / EXERCISE
        if not (path.exists() or path.is_symlink()):
            return None
        try:
            mark = _read_regular(path).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            raise Broken("the exercise mark of the journal cannot be read") from None
        if not mark:
            raise Broken("the exercise mark of the journal is empty")
        return mark

    def copy_for_exercise(self, read, data, into, mark):
        """A separate journal and checkpoint under `into` holding what `read` holds. This journal is only read. The key is not copied."""
        into = Path(into)
        into.mkdir(mode=0o700, parents=True)
        copy = Journal(into / "file-journal", self.key_at, checkpoint=into / "checkpoint" / "file-checkpoint", key_bytes=self._key_bytes)
        copy.folder.mkdir(mode=0o700)
        for name, body in ((EXERCISE, (mark + "\n").encode()), ("events", data[:read.length])):  # marked before it can be read as a journal
            with open(os.open(copy.folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
                to.write(body)
                to.flush()
                os.fsync(to.fileno())
        _sync(copy.folder)
        copy.write_checkpoint(copy.read())
        return copy

    def create(self):
        """A new journal, only where there is none. A key already there is kept."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.locked():
            if self.exists():
                return
            if self._key_bytes is None and not self.key_at.exists():
                with open(os.open(self.key_at, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as to:
                    to.write(secrets.token_hex(32) + "\n")
                    to.flush()
                    os.fsync(to.fileno())
            ident = secrets.token_hex(16)
            part = self.folder / "events.new"
            part.unlink(missing_ok=True)
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as to:
                to.write(json.dumps({"journal": ident, "v": 1, "mac": _mac(self._key(), "", ["journal", 1, ident])}) + "\n")
                to.flush()
                os.fsync(to.fileno())
            os.rename(part, self.events_at)
            _sync(self.folder)
            if self.checkpoint_at:
                self.write_checkpoint(self.read())

    def _key(self):
        if self._key_bytes is not None:
            if len(self._key_bytes) < 32:
                raise Broken("the journal's key is too short")
            return self._key_bytes
        try:
            raw = _read_regular(self.key_at).decode("ascii")
        except (OSError, UnicodeDecodeError):
            raise Broken("the journal's key cannot be read") from None
        return parse_key_hex(raw)

    @contextmanager
    def locked(self):
        """One writer at a time, across processes."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def raw(self):
        """The whole lines, for a copy kept elsewhere."""
        try:
            data = _read_regular(self.events_at)
        except OSError:
            raise Broken("the journal cannot be read") from None
        return data[:self.read(data).length]

    def read(self, data=None):
        """Read and check every line. An unfinished last line was never reported as written, and is left out."""
        key = self._key()
        try:
            data = _read_regular(self.events_at) if data is None else data
        except OSError:
            raise Broken("there is no journal") from None
        lines = data.split(b"\n")[:-1]
        try:
            head = json.loads(lines[0])
            ident, last = head["journal"], head["mac"]
            if head["v"] != 1 or not hmac.compare_digest(last, _mac(key, "", ["journal", 1, ident])):
                raise Broken("the journal is not this key's")
            first, events = last, []
            for line in lines[1:]:
                *value, mac = json.loads(line)
                if len(value) != len(FIELDS) or value[0] != len(events) + 1 or value[3] not in KINDS or not hmac.compare_digest(mac, _mac(key, last, value)):
                    raise Broken("a line of the journal was changed, dropped or moved")
                events.append(dict(zip(FIELDS, value)) | {"mac": mac})
                last = mac
        except (ValueError, KeyError, TypeError, IndexError):
            raise Broken("the journal cannot be read") from None
        return Read(ident, first, events, sum(len(line) + 1 for line in lines))

    def sign_checkpoint(self, read):
        """Serialize a signed head checkpoint for `read` under this journal's key."""
        n, mac = read.head
        body = json.dumps({"v": 1, "ident": read.ident, "n": n, "mac": mac}, separators=(",", ":"), sort_keys=True)
        return json.dumps({"body": body, "mac": _signed_mac(self._key(), "checkpoint", body)}, separators=(",", ":")).encode()

    def parse_checkpoint(self, data):
        """Verify and parse a signed checkpoint blob under this journal's key."""
        try:
            outer = json.loads(data)
            body_text = outer["body"]
            if not isinstance(body_text, str) or not hmac.compare_digest(str(outer["mac"]), _signed_mac(self._key(), "checkpoint", body_text)):
                raise Broken("the journal checkpoint was changed, or the journal key is another")
            body = json.loads(body_text)
            if (body.get("v") != 1 or not isinstance(body.get("ident"), str) or not body["ident"]
                    or type(body.get("n")) is not int or body["n"] < 0 or not isinstance(body.get("mac"), str) or not body["mac"]):
                raise Broken("the journal checkpoint is malformed")
            return body
        except Broken:
            raise
        except (ValueError, KeyError, TypeError):
            raise Broken("the journal checkpoint cannot be read") from None

    def read_checkpoint(self, path=None):
        """Read and verify the independent signed checkpoint file."""
        target = Path(path) if path is not None else self.checkpoint_at
        if target is None:
            raise Broken("no journal checkpoint is configured")
        try:
            data = _read_regular(target)
        except OSError:
            raise Broken("the journal checkpoint is missing or unreadable") from None
        return self.parse_checkpoint(data)

    def verify_checkpoint(self, read, path=None):
        """Verify that `read` matches and reaches at least the independent signed checkpoint."""
        cp = self.read_checkpoint(path)
        if cp["ident"] != read.ident or not read.holds(cp["n"], cp["mac"]):
            raise Broken("the journal is older than its independent checkpoint, or another's")
        return cp

    def begin_checkpoint(self, read):
        """The first checkpoint of a journal in which nothing was ever written, when a crash came between the two. The caller has made sure
        that the records know of no file either. Anything else is never signed again here (see backup_files.recover_checkpoint)."""
        if read.events:
            raise Broken("the independent journal checkpoint is missing")
        return self.write_checkpoint(read)

    def write_checkpoint(self, read, path=None):
        """Monotonically write the independent signed checkpoint atomically. Never rolls back or replaces a foreign/tampered one."""
        target = Path(path) if path is not None else self.checkpoint_at
        if target is None:
            return None
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            existing = self.read_checkpoint(target)
            if existing["ident"] != read.ident or not read.holds(existing["n"], existing["mac"]):
                raise Broken("cannot move checkpoint backward or across another journal")
            if existing["n"] == read.head[0] and hmac.compare_digest(existing["mac"], read.head[1]):
                return existing
        payload = self.sign_checkpoint(read)
        part = target.parent / f".{target.name}.{secrets.token_hex(6)}.tmp"
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
                to.write(payload)
                to.flush()
                os.fsync(to.fileno())
            os.replace(part, target)
            _sync(target.parent)
        finally:
            part.unlink(missing_ok=True)
        return self.parse_checkpoint(payload)

    def append(self, read, events):
        """Under locked(), after read(): add events (dicts without n) and make them last. Returns them as they now stand in the journal."""
        key, last, out, lines = self._key(), read.head[1], [], []
        for event in events:
            value = [len(read.events) + len(out) + 1, *(event[name] for name in FIELDS[1:])]
            last = _mac(key, last, value)
            lines.append(json.dumps([*value, last], separators=(",", ":")) + "\n")
            out.append(dict(zip(FIELDS, value)) | {"mac": last})
        body = "".join(lines).encode()
        fd = os.open(self.events_at, os.O_WRONLY | os.O_NOFOLLOW)
        try:
            os.ftruncate(fd, read.length)  # an unfinished line left by a crash goes
            os.lseek(fd, read.length, os.SEEK_SET)
            while body:
                body = body[os.write(fd, body):]
            os.fsync(fd)
        finally:
            os.close(fd)
        read.events += out
        read.length = os.path.getsize(self.events_at)
        if self.checkpoint_at:
            self.write_checkpoint(read)
        return out
