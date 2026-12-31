"""Files the user attaches to what they say, and which assistant may read each one.

Only the user puts a file in, from the web page: first staged beside a conversation, then attached to the message they send there.
The assistant of that conversation at the time of the upload is written on the file and never changes. Reading needs a grant for that very file:
the message that carries it gives one to that assistant, and afterwards only the user adds or takes away. Having the conversation, having had it,
a moved branch or a changed worker gives nothing: an assistant without a grant is not told that there is a file at all.

A name alone is not who a file was shown to: the same name can be given to another app or token. Upload and grant carry the registration the name
stood for then, and reading needs the same one to be both what the name stands for now and what the request was made with. A replaced token, a
new OAuth consent or a registration that cannot be established reads nothing until the user shares the file again. A refreshed OAuth token is the
same registration.

The originals lie in DATA/files under names made up here; what is known about them is in the same database as the rest. An attached original is
never changed. What was only staged goes when it expires, and so does an upload that did not finish.

Only the user deletes a sent file, from the web page. First, in one change, the record loses its name, type, size, hash and grants and nothing reads
it any more; then the bytes are removed. What is still to be removed stays written down until it is, so a failure or a crash in between leaves a
file that cannot be read and a removal to finish, never a readable one and never a success that did not happen. What is left says that the message
had a file, and when it was deleted. Bytes already handed out and copies made earlier are not reached.

Every grant, every taking back and every deletion is also written to a journal kept apart from the database and its backups (journal.py), so that
an older copy of the database does not bring back what was taken away. A change is committed here together with a note that the journal lacks it,
and sync() writes the notes there in order. Nothing is called done before that. When the journal cannot be trusted no attached file is read or
shared; deleting and taking back still work.

A small picture of a picture, made by the user's own browser and stripped of everything but pixels, may lie beside it, so that looking at a
conversation does not fetch originals. It goes with its original.
"""

from functools import lru_cache
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import unicodedata

import images
from journal import Broken, Journal
import recovery
from store import Refused, number, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL REFERENCES chats(id), who TEXT NOT NULL, registration TEXT NOT NULL,
 message INTEGER REFERENCES messages(id),
 name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'file', mime TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL, sha256 TEXT NOT NULL DEFAULT '',
 stored TEXT NOT NULL UNIQUE, state TEXT NOT NULL CHECK(state IN ('uploading','staged','attached','deleted')),
 created_at INTEGER NOT NULL, expires_at INTEGER, deleted_at INTEGER, thumb INTEGER NOT NULL DEFAULT 0,
 CHECK((state IN ('attached','deleted')) = (message IS NOT NULL)), CHECK((state='deleted') = (deleted_at IS NOT NULL)),
 CHECK(state<>'deleted' OR name='' AND mime='' AND sha256='' AND size=0 AND registration=''));
CREATE INDEX IF NOT EXISTS files_message ON files(message);
CREATE INDEX IF NOT EXISTS files_chat ON files(chat);
CREATE TABLE IF NOT EXISTS review_file_drafts(
 file INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
 task INTEGER NOT NULL REFERENCES tasks(id), turn INTEGER NOT NULL, action TEXT NOT NULL, card TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_grants(
 file INTEGER NOT NULL REFERENCES files(id), who TEXT NOT NULL, registration TEXT NOT NULL, granted_at INTEGER NOT NULL, revoked_at INTEGER,
 PRIMARY KEY(file, who, registration));
CREATE TABLE IF NOT EXISTS file_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, file INTEGER NOT NULL, action TEXT NOT NULL, who TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_removals(stored TEXT PRIMARY KEY, file INTEGER NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS file_events(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE, at INTEGER NOT NULL, kind TEXT NOT NULL,
 stored TEXT NOT NULL, who TEXT NOT NULL, registration TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_journal(one INTEGER PRIMARY KEY CHECK(one=1), ident TEXT NOT NULL, n INTEGER NOT NULL, mac TEXT NOT NULL);
"""

ONE = 20 * 1024 * 1024  # bytes in one file
PER_MESSAGE = 5  # files on one message, and so staged beside one conversation
TOTAL = 2 * 1024 * 1024 * 1024  # bytes of all files kept, the reserved ones too
SPARE = 1024 * 1024 * 1024  # an upload is refused rather than leave the disk with less than this
STAGED_FOR = 24 * 3600  # how long an upload waits to be sent
UPLOADING_FOR = 15 * 60  # an upload not finished by then is given up
NAME = 150  # characters of a file's name
AS_PICTURE = 5 * 1024 * 1024  # bytes: a larger picture is not handed to an assistant as a picture
TEXT_PART = 40_000  # characters of a text file in one read
LISTED = 50
THUMB = 64 * 1024  # bytes of a small picture
THUMB_SIDE = 400

PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
NOT_YOURS = "읽을 수 있는 첨부가 아닙니다."  # the same for none, staged, revoked and another's: which it is is not told
GONE = "첨부한 파일이 만료됐거나 없습니다. 지우고 다시 올려 주세요."
UNSURE = "이 비서의 등록을 하나로 확인할 수 없어 파일을 맡길 수 없습니다. 토큰과 OAuth가 둘 다 유효할 때도 공유할 수 없습니다."
CHANGED = "파일을 올린 뒤 이 대화의 담당 비서나 그 연결이 바뀌었습니다. 파일을 빼고 다시 올려 주세요. 이 말은 보내지 않았습니다."
DELETED = "삭제한 파일입니다."
UNFINISHED = "이 파일은 이제 아무도 열 수 없지만 삭제를 다 마치지 못했습니다(원본 지우기 또는 복원에 대비한 기록). 메시지의 ‘다시 삭제’를 눌러 주세요."
UNRECORDED = "공유는 거뒀지만 복원에 대비한 기록을 남기지 못했습니다. 서버에 알려 주세요. 기록은 나중에 다시 씁니다."
NOT_READY = "첨부 기록을 확인할 수 없어 지금은 파일을 올리거나 열거나 공유할 수 없습니다. 서버를 확인해 주세요."
UNFINISHED_STAGED = "보낼 목록에서는 뺐지만 서버에서 원본을 아직 지우지 못했습니다. 서버가 나중에 다시 지웁니다."
STORED = re.compile(r"[0-9a-f]{32}")  # the only names kept under DATA/files


def registration(kind, value):
    """What one authenticated registration is known by in the records. Not the token, its digest or the app, and not to be turned back into them."""
    return hashlib.sha256(f"galpi-attachment-reader\0{kind}\0{value}".encode()).hexdigest()


def display_name(given):
    """A name fit to show and to offer as a download: no directories, control or direction characters, nothing hidden."""
    name = unicodedata.normalize("NFC", str(given or ""))
    name = "".join(" " if c.isspace() else c for c in name if c.isspace() or not unicodedata.category(c).startswith("C"))
    name = " ".join(name.replace("/", "_").replace("\\", "_").split()).lstrip(". ").rstrip(". ")
    if not name:
        return "file"
    if len(name) <= NAME:
        return name
    stem, separator, ext = name.rpartition(".")
    return (stem[:NAME - len(ext) - 1] + "." + ext) if separator and 0 < len(ext) <= 12 else name[:NAME]


def ident(ref):
    n = number(ref, "F")
    if n >= 1 << 63:
        raise Refused("없는 파일입니다.")
    return n


def looks_like(data):
    """The picture type the first bytes announce, or None."""
    for mime, starts in (("image/png", (images.PNG,)), ("image/jpeg", (b"\xff\xd8\xff",)), ("image/gif", (b"GIF87a", b"GIF89a"))):
        if data.startswith(starts):
            return mime
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


def inspect(name, data):
    """(kind, mime) by what the bytes are. Refused when the name says picture and the bytes do not begin as that picture.
    "image" is only what images.py lets be drawn; any other picture is kept as a plain file. Nothing is fetched."""
    claimed, found = PICTURES.get(Path(name).suffix.lower()), looks_like(data)
    if claimed and found != claimed:
        raise Refused("파일 내용이 확장자와 다릅니다. 올바른 이름으로 다시 올려 주세요.")
    if found:
        return ("image", found) if claimed and images.still(found, data) else ("file", "application/octet-stream")
    if b"\0" not in data:
        try:
            data.decode("utf-8")
            return "text", "text/plain"
        except UnicodeDecodeError:
            pass
    return "file", "application/octet-stream"


def _folder(files_at, *below):
    """A directory under DATA/files, reached one step at a time and through no link. None when a step below DATA/files is not there."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(files_at, flags)  # not there, or a link: an error, not "nothing there"
    for name in below:
        try:
            inner = os.open(name, flags, dir_fd=fd)
        except FileNotFoundError:
            return None
        finally:
            os.close(fd)
        fd = inner
    return fd


def open_file(files_at, stored, kind="objects"):
    """An original opened for reading: a plain file, under one of our names, with no link on the way. OSError otherwise."""
    if not STORED.fullmatch(stored):
        raise OSError("not a name of ours")
    folder = _folder(files_at, kind, stored[:2])
    if folder is None:
        raise FileNotFoundError("no original")
    try:
        fd = os.open(stored, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("not a plain file")
    return open(fd, "rb")


def remove_file(files_at, stored):
    """The bytes kept under one of our names are gone when this returns. Anything unexpected in their place is an error: nothing is claimed."""
    if not STORED.fullmatch(stored):
        raise OSError("not a name of ours")
    for below in (("objects", stored[:2]), ("parts",), ("thumbs", stored[:2])):
        folder = _folder(files_at, *below)
        if folder is None:
            continue
        try:
            try:
                if not stat.S_ISREG(os.stat(stored, dir_fd=folder, follow_symlinks=False).st_mode):
                    raise OSError("not a plain file")
                os.unlink(stored, dir_fd=folder)
            except FileNotFoundError:
                pass
            os.fsync(folder)  # also when it was gone already: an earlier removal may not have reached the disk
        finally:
            os.close(folder)


def note(db, at, kind, stored, who="", registration=""):
    """In the caller's transaction: something the journal does not have yet."""
    db.execute("INSERT INTO file_events(uid,at,kind,stored,who,registration) VALUES(?,?,?,?,?,?)", (secrets.token_hex(16), at, kind, stored, who, registration))


def replay(db, events):
    """Do here, in order, what the journal says happened after this copy of the records. Only files the copy has attached are touched."""
    for e in events:
        f = db.execute("SELECT * FROM files WHERE stored=? AND state='attached'", (e["stored"],)).fetchone()
        if not f:
            continue
        if e["kind"] == "delete":
            tombstone(db, e["at"], f, record=False)
        elif e["kind"] == "grant":
            db.execute("INSERT INTO file_grants(file,who,registration,granted_at) VALUES(?,?,?,?) ON CONFLICT(file,who,registration)"
                       " DO UPDATE SET revoked_at=NULL,granted_at=excluded.granted_at", (f["id"], e["who"], e["registration"], e["at"]))
        else:
            db.execute("UPDATE file_grants SET revoked_at=? WHERE file=? AND who=? AND revoked_at IS NULL", (e["at"], f["id"], e["who"]))


def tombstone(db, at, f, record=True):
    """In the caller's transaction: from here on nothing reads this attached file, and what told anything about it is gone."""
    db.execute("INSERT OR IGNORE INTO file_removals(stored,file,size) VALUES(?,?,?)", (f["stored"], f["id"], f["size"]))
    if record:
        note(db, at, "delete", f["stored"])
    db.execute("UPDATE files SET state='deleted',deleted_at=?,name='',kind='file',mime='',size=0,sha256='',registration='',thumb=0 WHERE id=?", (at, f["id"]))
    db.execute("DELETE FROM file_grants WHERE file=?", (f["id"],))
    db.execute("INSERT INTO file_log(at,file,action,who) VALUES(?,?,'삭제','user')", (at, f["id"]))


class Files:
    """Part of Chats: the same database, transaction and conversations."""

    trusted = None  # whether the journal and this database were found to go together; None until looked
    checkpoint_at = None
    _files_quarantined = False

    @property
    def journal(self):
        return Journal(self.journal_at or Path(self.s.path).parent / "file-journal", self.journal_key, self.checkpoint_at)

    def sync(self):
        """Bring this database and the journal level: write there what this database has that it lacks, and do here what it has that this database
        lacks (an older copy was put back). True when level."""
        look = self.s._look
        head_of = lambda db, now: db.execute("SELECT * FROM file_journal").fetchone()
        try:
            if look(lambda db, now: recovery.files_quarantined(db)):
                self._files_quarantined = True
                self.trusted = False
                return False
            self._files_quarantined = False
            journal = self.journal
            if journal.exercise_id() != look(lambda db, now: recovery.exercise_mark(db)):  # before anything is made, locked or written there
                raise Broken("a restore exercise and a journal in use do not go together")
            has_history = look(lambda db, now: head_of(db, now) or db.execute(
                "SELECT 1 FROM files WHERE state IN ('attached','deleted') UNION ALL SELECT 1 FROM file_events").fetchone())
            if not journal.exists():
                if has_history or (self.checkpoint_at and (Path(self.checkpoint_at).exists() or Path(self.checkpoint_at).is_symlink())):
                    raise Broken("the journal of these files is missing")
                journal.create()  # virgin only: creates initial journal and initial n=0 checkpoint
            with journal.locked():
                read = journal.read()
                head = look(head_of)
                if head and (head["ident"] != read.ident or not read.holds(head["n"], head["mac"])):
                    raise Broken("the journal is older than this database, or another's")
                if self.checkpoint_at:
                    cp_path = Path(self.checkpoint_at)
                    if cp_path.exists() or cp_path.is_symlink():
                        journal.verify_checkpoint(read)
                    elif has_history:
                        raise Broken("the independent journal checkpoint is missing")
                    else:
                        journal.begin_checkpoint(read)  # a first start that stopped halfway: nothing was ever written, here or there
                pending = look(lambda db, now: [dict(r) for r in db.execute("SELECT * FROM file_events ORDER BY id")])
                mine, known = {p["uid"] for p in pending}, {e["uid"] for e in read.events}
                foreign = [e for e in read.events[head["n"] if head else 0:] if e["uid"] not in mine]
                fresh = [p for p in pending if p["uid"] not in known]
                if fresh:
                    journal.append(read, fresh)
                elif self.checkpoint_at:
                    journal.write_checkpoint(read)
                n, mac = read.head

                def level(db, now):
                    replay(db, foreign)
                    if foreign:  # what was done here comes after it in the journal, so it has the last word here too
                        replay(db, db.execute("SELECT * FROM file_events ORDER BY id").fetchall())
                    db.execute("DELETE FROM file_events WHERE id<=?", (pending[-1]["id"] if pending else 0,))
                    db.execute("INSERT INTO file_journal(one,ident,n,mac) VALUES(1,?,?,?) ON CONFLICT(one) DO UPDATE SET ident=excluded.ident,"
                               "n=excluded.n,mac=excluded.mac", (read.ident, n, mac))

                if pending or foreign or (head["n"] != n if head else n):  # with nothing written anywhere there is nothing to hold to
                    self.s._run(level)
        except Broken:
            self.trusted = False
            return False
        except (OSError, sqlite3.Error):
            return False
        self.trusted = True
        return True

    def _ready(self):
        """Never called inside a transaction."""
        if not self.trusted:
            self.sync()
        return bool(self.trusted)

    @property
    def files_at(self):
        return Path(self.s.path).parent / "files"

    def object_path(self, stored):
        return self.files_at / "objects" / stored[:2] / stored

    def part_path(self, stored):
        return self.files_at / "parts" / stored

    def _current(self, who):
        """The registration the name stands for now, or None when that cannot be established, whatever the reason."""
        try:
            return self.registered(who) or None
        except Exception:  # noqa: BLE001  an unreadable token or connection file opens nothing
            return None

    def _confirmed(self, me, presented):
        """The registration a request was made with, if it is still what that name stands for and files may be read at all."""
        return presented if presented and presented == self._current(me) and self._ready() else None

    def _folders(self, *paths):
        for path in (self.files_at, *paths):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _file_log(self, db, now, ident, action, who="user"):
        db.execute("INSERT INTO file_log(at,file,action,who) VALUES(?,?,?,?)", (now, ident, action, who))

    def _drop(self, db, now, rows, why):
        """Forget what was never attached. Its bytes are written down as to be removed, which is done once the change holds."""
        for f in rows:
            if db.execute("DELETE FROM files WHERE id=? AND state IN ('uploading','staged')", (f["id"],)).rowcount:
                db.execute("INSERT OR IGNORE INTO file_removals(stored,file,size) VALUES(?,?,?)", (f["stored"], f["id"], f["size"]))
                self._file_log(db, now, f["id"], why)

    def _expired(self, db, now):
        self._drop(db, now, db.execute("SELECT * FROM files WHERE state IN ('uploading','staged') AND expires_at<=?", (now,)).fetchall(), "만료")

    def _removed(self, db, now, stored, ident):
        if db.execute("DELETE FROM file_removals WHERE stored=?", (stored,)).rowcount:
            db.execute("INSERT INTO file_log(at,file,action,who) SELECT ?,id,'원본 삭제','user' FROM files WHERE id=? AND state='deleted'", (now, ident))

    def _clear(self, ident=None):
        """Remove what is written down as to be removed, and only then forget that it was. False when some of what was asked for is left."""
        done = True
        try:
            rows = self.s._look(lambda db, now: db.execute("SELECT stored,file FROM file_removals WHERE ?1 IS NULL OR file=?1", (ident,)).fetchall())
            for r in rows:
                try:
                    remove_file(self.files_at, r["stored"])
                    self.s._run(lambda db, now: self._removed(db, now, r["stored"], r["file"]))
                except (OSError, sqlite3.Error):
                    done = False
        except sqlite3.Error:
            return False
        return done

    def _shorten_log(self):
        """SQLite's write-ahead file still holds pages as they were. Emptied now if no one is reading; otherwise by a later settling (reader.py)."""
        try:
            if self.s.watcher is not None and self.s.watcher.checkpoint(wait=1) is not None:
                return
            with closing(sqlite3.connect(self.s.path, timeout=1)) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    def tidy(self):
        """Give up what expired, level with the journal and finish removals that were left. Never touches a readable original, nor a file on disk
        the database does not name: after a restore from an older copy such a file may be the only one there is."""
        self.sync()
        if self.s._look(lambda db, now: db.execute("SELECT 1 FROM files WHERE state IN ('uploading','staged') AND expires_at<=?", (now,)).fetchone()):
            self.s._run(self._expired)
        self._clear()

    def open_original(self, stored):
        return open_file(self.files_at, stored)

    def read_original(self, stored):
        with self.open_original(stored) as f:
            return f.read()

    # the user's side

    def reserve(self, ref, name, size, review=None):
        """Room for one upload beside a conversation, taken before a byte of it is read, so that several at once cannot pass a limit together."""
        if type(size) is not int or size <= 0:
            raise Refused("빈 파일은 올릴 수 없습니다.")
        if size > ONE:
            raise Refused(f"파일 하나는 {ONE // 1024 // 1024}MB까지입니다.")
        if not self._ready():
            raise Refused(NOT_READY)
        name, stored = display_name(name), secrets.token_hex(16)
        self._folders(self.files_at / "parts", self.files_at / "objects")

        def work(db, now):
            self._expired(db, now)
            c = self._chat(db, ref)
            if review is not None:
                self._review_file_scope(db, c, review)
            self.s._member(c["who"])
            mine = self._current(c["who"])
            if not mine:
                raise Refused(UNSURE)
            if c["archived_at"]:
                raise Refused("보관한 대화입니다. 먼저 다시 열어 주세요.")
            if review is None:
                count = db.execute("SELECT COUNT(*) FROM files f WHERE f.chat=? AND f.state IN ('uploading','staged') AND NOT EXISTS (SELECT 1 FROM review_file_drafts d WHERE d.file=f.id)", (c["id"],)).fetchone()[0]
            else:
                count = db.execute("SELECT COUNT(*) FROM files f JOIN review_file_drafts d ON d.file=f.id WHERE f.state IN ('uploading','staged') AND d.task=? AND d.turn=? AND d.action=? AND d.card=?", review).fetchone()[0]
            if count >= PER_MESSAGE:
                raise Refused(f"한 번에 {PER_MESSAGE}개까지 첨부할 수 있습니다.")
            used = db.execute("SELECT (SELECT COALESCE(SUM(size),0) FROM files)+(SELECT COALESCE(SUM(size),0) FROM file_removals)").fetchone()[0]
            if used + size > TOTAL:
                raise Refused("첨부를 담을 공간이 가득 찼습니다.")
            if shutil.disk_usage(self.files_at).free - size < SPARE:
                raise Refused("서버의 저장 공간이 부족해 올릴 수 없습니다.")
            ident = db.execute("INSERT INTO files(chat,who,registration,name,size,stored,state,created_at,expires_at) VALUES(?,?,?,?,?,?,'uploading',?,?)",
                               (c["id"], c["who"], mine, name, size, stored, now, now + UPLOADING_FOR)).lastrowid
            if review is not None:
                db.execute("INSERT INTO review_file_drafts VALUES(?,?,?,?,?)", (ident, *review))
            self._file_log(db, now, ident, "올리기 시작")
            return {"id": ident, "name": name, "size": size, "stored": stored}

        held = self._run(work)
        self._clear()  # only once it holds: a refusal takes the forgetting back with it
        return held

    def release(self, held):
        """The upload did not arrive whole."""
        self._run(lambda db, now: self._drop(
            db, now, db.execute("SELECT * FROM files WHERE id=? AND state='uploading'", (held["id"],)).fetchall(), "올리지 못함"))
        self._clear(held["id"])
        self.part_path(held["stored"]).unlink(missing_ok=True)

    def stage(self, held):
        """All of it is in the part file: look at it, put it in its place and make it sendable."""
        part, final = self.part_path(held["stored"]), self.object_path(held["stored"])
        try:
            data = part.read_bytes()
        except FileNotFoundError:
            raise Refused(GONE) from None  # given up while it was coming in
        if len(data) != held["size"]:
            raise Refused("파일을 끝까지 받지 못했습니다. 다시 올려 주세요.")
        kind, mime = inspect(held["name"], data)
        final.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(part, "rb+") as f:
            os.fsync(f.fileno())
        os.replace(part, final)
        folder = os.open(final.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

        def work(db, now):
            if not db.execute("UPDATE files SET state='staged',kind=?,mime=?,sha256=?,expires_at=? WHERE id=? AND state='uploading'",
                              (kind, mime, hashlib.sha256(data).hexdigest(), now + STAGED_FOR, held["id"])).rowcount:
                raise Refused(GONE)  # given up while it was coming in
            return self._shown_file(db, db.execute("SELECT * FROM files WHERE id=?", (held["id"],)).fetchone())

        try:
            return self._run(work)
        except BaseException:
            final.unlink(missing_ok=True)
            raise

    def unstage(self, ref):
        """The user takes back what was not sent. An attached file stays."""
        def work(db, now):
            f = self._file(db, ref)
            if f["state"] == "deleted":
                raise Refused(DELETED)
            if f["state"] == "attached":
                raise Refused("이미 보낸 파일은 여기서 뺄 수 없습니다. 메시지에서 삭제해 주세요.")
            self._drop(db, now, [f], "보내기 전에 지움")
            return f["id"]

        if not self._clear(self._run(work)):
            raise Refused(UNFINISHED_STAGED)
        return {}

    def delete(self, ref):
        """The user takes a sent file away for good. Asked again, it finishes what was left or finds nothing to do."""
        def work(db, now):
            f = self._file(db, ref)
            if f["state"] == "attached":
                tombstone(db, now, f)
            elif f["state"] != "deleted":
                raise Refused("아직 보내지 않은 파일입니다. 보낼 파일 목록에서 빼 주세요.")
            return f["id"]

        ident = self._run(work)  # from here on nothing reads it
        recorded = self.sync()
        done = self._clear(ident)
        self._shorten_log()
        if not (done and recorded):
            raise Refused(UNFINISHED)
        return {}

    def _file(self, db, ref):
        f = db.execute("SELECT * FROM files WHERE id=?", (ident(ref),)).fetchone()
        if not f:
            raise Refused("없는 파일입니다.")
        return f

    def _attach(self, db, now, c, message, refs, review=None):
        """In the transaction that posts the message: all of them go on it, or nothing is said."""
        if not self.trusted:
            raise Refused(NOT_READY + " 이 말은 보내지 않았습니다.")
        for f in self._to_send(db, now, c, refs, review):
            db.execute("UPDATE files SET state='attached',message=?,expires_at=NULL WHERE id=?", (message, f["id"]))
            db.execute("INSERT INTO file_grants(file,who,registration,granted_at) VALUES(?,?,?,?)", (f["id"], f["who"], f["registration"], now))
            note(db, now, "grant", f["stored"], f["who"], f["registration"])
            self._file_log(db, now, f["id"], "첨부", f["who"])

    def _to_send(self, db, now, c, refs, review=None):
        if not isinstance(refs, list) or len(refs) > PER_MESSAGE or len({str(r).upper() for r in refs}) != len(refs):
            raise Refused(f"첨부는 한 번에 {PER_MESSAGE}개까지입니다.")
        found = []
        for ref in refs:
            f = db.execute("SELECT * FROM files WHERE id=?", (ident(ref),)).fetchone()
            if not f or f["state"] != "staged" or f["chat"] != c["id"] or f["expires_at"] <= now:
                raise Refused(GONE + " 이 말은 보내지 않았습니다.")
            scope = db.execute("SELECT task,turn,action,card FROM review_file_drafts WHERE file=?", (f["id"],)).fetchone()
            if (tuple(scope) if scope else None) != review:
                raise Refused(GONE + " 이 말은 보내지 않았습니다.")
            if f["who"] != c["who"] or f["registration"] != self._current(c["who"]):
                raise Refused(CHANGED)
            found.append(f)
        return found

    def share(self, ref, who, on):
        """The user lets one more assistant read one file, or stops one (the first one too). What was already read cannot be taken back.
        Letting one read binds the registration it has now; stopping ends every registration of that name that was ever let."""
        if on and not self._ready():
            raise Refused(NOT_READY)

        def work(db, now):
            f = self._file(db, ref)
            if f["state"] != "attached":
                raise Refused(DELETED if f["state"] == "deleted" else "보낸 파일만 공유할 수 있습니다.")
            if on:
                self.s._member(who)
                mine = self._current(who)
                if not mine:
                    raise Refused(UNSURE)
                if not db.execute("INSERT INTO file_grants(file,who,registration,granted_at) VALUES(?,?,?,?) ON CONFLICT(file,who,registration)"
                                  " DO UPDATE SET revoked_at=NULL,granted_at=excluded.granted_at WHERE file_grants.revoked_at IS NOT NULL",
                                  (f["id"], who, mine, now)).rowcount:
                    return self._shown_file(db, f)
                note(db, now, "grant", f["stored"], who, mine)
            elif not db.execute("UPDATE file_grants SET revoked_at=? WHERE file=? AND who=? AND revoked_at IS NULL", (now, f["id"], who)).rowcount:
                if not recovery.files_quarantined(db):
                    return self._shown_file(db, f)  # quarantined: the live journal may hold a later share, which this has to outlast
            if not on:
                note(db, now, "revoke", f["stored"], who)
            self._file_log(db, now, f["id"], "공유" if on else "공유 철회", who)
            return self._shown_file(db, f)

        out = self._run(work)
        if not self.sync() and not on:
            raise Refused(UNRECORDED)
        return out

    def _shown_file(self, db, f, current=None):
        """As the user sees it. readers can read it now; again were let once, and their registration is no longer that one.
        Of a deleted one only when it went is told, and whether that is still to be finished. Without a journal to trust nothing is told of a sent one."""
        if self.trusted is False and f["state"] != "staged":
            return {"id": f"F-{f['id']}", "locked": True} | ({"quarantined": True} if self._files_quarantined else {})
        if f["state"] == "deleted":
            left = db.execute("SELECT 1 FROM file_removals WHERE file=?1 UNION ALL SELECT 1 FROM file_events WHERE stored=?2 AND kind='delete'",
                              (f["id"], f["stored"])).fetchone()
            return {"id": f"F-{f['id']}", "deleted": stamp(f["deleted_at"])} | ({"unfinished": True} if left else {})
        current = current or self._current
        readers, again, suspended = [], [], []
        for g in db.execute("SELECT who,registration FROM file_grants WHERE file=? AND revoked_at IS NULL ORDER BY granted_at,who", (f["id"],)):
            who = g["who"]
            mine = current(who)
            (readers if g["registration"] == mine else again).append(who)
            if not mine and who not in suspended:
                suspended.append(who)
        out = {"id": f"F-{f['id']}", "name": f["name"], "size": f["size"], "picture": f["kind"] == "image", "for": f["who"], "readers": readers}
        if f["thumb"]:
            out["thumb"] = True
        again = [who for who in dict.fromkeys(again) if who not in readers]
        if suspended:
            out["suspended"] = suspended
        if f["state"] == "staged" and f["registration"] != current(f["who"]):
            out["changed"] = True
        return out | ({"again": again} if again else {})

    def _files_shown(self, db, now, chat):
        """(message -> its files, the staged ones) of a conversation, for the user's screen."""
        on, waiting, current = {}, [], lru_cache(None)(self._current)  # each name looked up once for the whole screen
        for f in db.execute("SELECT * FROM files WHERE chat=? AND (state IN ('attached','deleted') OR state='staged' AND expires_at>? AND NOT EXISTS (SELECT 1 FROM review_file_drafts d WHERE d.file=files.id)) ORDER BY id", (chat, now)):
            (waiting if f["state"] == "staged" else on.setdefault(f["message"], [])).append(self._shown_file(db, f, current))
        return on, waiting

    def original(self, ref):
        """For the owner's session: the row of an attached or staged file and where its bytes are."""
        if not self._ready():
            raise Refused(NOT_READY)

        def work(db, now):
            f = db.execute("SELECT * FROM files WHERE id=?", (ident(ref),)).fetchone()
            if not f or not (f["state"] == "attached" or f["state"] == "staged" and f["expires_at"] > now):
                raise Refused("없는 파일입니다.")
            return dict(f) | {"path": self.object_path(f["stored"])}

        return self.s._look(work)

    def set_thumbnail(self, ref, data):
        """A small JPEG of a picture that waits to be sent, made by the user's browser. Only pixels are kept of it."""
        small = len(data) <= THUMB and images.bare_jpeg(data, THUMB_SIDE)
        if not small or not self._ready():
            raise Refused("작은 그림을 받지 않았습니다.")

        def waiting(db, now):
            f = self._file(db, ref)
            if f["state"] != "staged" or f["kind"] != "image" or f["expires_at"] <= now:
                raise Refused(GONE)
            return f

        stored = self.s._look(waiting)["stored"]
        final = self.thumb_path(stored)
        self._folders(self.files_at / "thumbs", final.parent)
        part = final.with_name(f"{stored}.{secrets.token_hex(4)}")
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
            to.write(small)
            to.flush()
            os.fsync(to.fileno())
        os.replace(part, final)

        def work(db, now):
            db.execute("UPDATE files SET thumb=1 WHERE id=?", (waiting(db, now)["id"],))

        try:
            self._run(work)
        except BaseException:
            final.unlink(missing_ok=True)
            raise
        return {}

    def thumb_path(self, stored):
        return self.files_at / "thumbs" / stored[:2] / stored

    def read_thumbnail(self, stored):
        with open_file(self.files_at, stored, "thumbs") as f:
            return f.read()

    # the assistants' side: everything here goes through a grant

    @staticmethod
    def _file_told(f):
        kind = {"image": "picture", "text": "text"}.get(f["kind"], "other")
        return {"id": f"F-{f['id']}", "name": f["name"], "size": f["size"], "kind": kind, "content": f["sha256"][:32]}  # the same content, the same mark

    def _readable(self, db, me, mine, message):
        return [self._file_told(f) for f in db.execute(
            "SELECT f.* FROM files f JOIN file_grants g ON g.file=f.id AND g.who=? AND g.registration=? AND g.revoked_at IS NULL"
            " WHERE f.message=? AND f.state='attached' ORDER BY f.id", (me, mine, message))]

    def _with_files(self, db, me, mine, view):
        """A message as it is read by an assistant, with the files it may read on it. Without any, the view is as it always was.
        mine: the confirmed registration of the request, without which there are none."""
        found = mine and self._readable(db, me, mine, view["id"])
        return view | {"files": found} if found else view

    def attachments(self, me, chat="", presented=None):
        """The files I may read, newest first. Of a conversation that is not mine, neither its number nor whether it has others is told."""
        nothing = {"total": 0, "files": []}
        mine = self._confirmed(me, presented)

        def work(db, now):
            only = self._chat(db, chat)["id"] if chat else None
            rows = db.execute(
                "SELECT f.*,c.who holder,m.at said FROM files f JOIN file_grants g ON g.file=f.id AND g.who=?1 AND g.registration=?3 AND g.revoked_at IS NULL"
                " JOIN chats c ON c.id=f.chat JOIN messages m ON m.id=f.message WHERE f.state='attached' AND (?2 IS NULL OR f.chat=?2) ORDER BY f.id DESC",
                (me, only, mine)).fetchall()
            return {"total": len(rows), "files": [self._file_told(f) | {"at": stamp(f["said"])} | ({"chat": f"H-{f['chat']}", "message": f["message"]} if f["holder"] == me else {})
                                                  for f in rows[:LISTED]]}

        found = self.s._look(work) if mine else nothing
        return found if mine and self._confirmed(me, presented) else nothing  # replaced meanwhile: nothing

    def attachment(self, me, ref, offset=0, presented=None):
        """(what it is, its text or picture bytes or None)."""
        if type(offset) is not int or offset < 0:
            raise Refused("offset을 확인해 주세요.")
        try:
            wanted = ident(ref)
        except Refused:
            raise Refused(NOT_YOURS) from None

        def granted():
            mine = self._confirmed(me, presented)
            f = mine and self.s._look(lambda db, now: db.execute(
                "SELECT f.* FROM files f JOIN file_grants g ON g.file=f.id AND g.who=? AND g.registration=? AND g.revoked_at IS NULL"
                " WHERE f.id=? AND f.state='attached'", (me, mine, wanted)).fetchone())
            if not f:
                raise Refused(NOT_YOURS)
            return dict(f)

        def handed(out, body):
            granted()  # asked again after the bytes were read: a share taken back or a registration replaced meanwhile gives nothing
            return out, body

        f = granted()
        out = self._file_told(f)
        if f["kind"] == "image" and f["size"] > AS_PICTURE:
            return handed(out | {"unread": f"{AS_PICTURE // 1024 // 1024}MB가 넘는 그림은 내용을 전달하지 못합니다."}, None)
        if f["kind"] not in ("image", "text"):
            return handed(out | {"unread": "내용을 전달하지 않는 파일입니다. 글(UTF-8)과, 움직이지 않는 정상적인 PNG·JPEG만 읽을 수 있습니다. 압축을 풀거나 변환하지 않으니 "
                                           "필요하면 사용자에게 글이나 PNG·JPEG로 달라고 하세요."}, None)
        try:
            data = self.read_original(f["stored"])
        except OSError:
            granted()  # deleted meanwhile says no more than a share taken back
            raise Refused("원본을 읽지 못했습니다. 사용자에게 알려 주세요.") from None
        if hashlib.sha256(data).hexdigest() != f["sha256"]:
            raise Refused("원본이 올릴 때와 달라 읽지 않았습니다. 사용자에게 알려 주세요.")
        if f["kind"] == "image":
            return handed(out | {"mime": f["mime"]}, data)
        text = data.decode("utf-8-sig")
        part, end = text[offset:offset + TEXT_PART], min(offset + TEXT_PART, len(text))
        return handed(out | {"chars": len(text), "offset": offset} | ({"next_offset": end} if end < len(text) else {}), part)
