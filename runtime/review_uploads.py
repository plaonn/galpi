"""Files the owner attaches while sending a result back: the way in of the two review forms, and of nothing else.

Until the button's request is saved, a file here is known to this module only. Its bytes and what was said about them are kept in
DATA/review-uploads/<batch>/, not in the records, so no conversation's tray, count, list or backup sees it. batch is the random name a page gives
one submission, and slot a file's place in it. The limit on one message is counted per batch, so what another tab holds or an abandoned try left
does not use it up.

Saving hands the whole submission to the records in one transaction, through the same attaching a message of the owner's goes through
(Files._attach), which looks once more at the conversation, its assistant and the registration each file was uploaded for.

Everything that counts or changes the drafts runs inside the store's write transaction, which also serialises it between requests and with the
upkeep (sweep). The server's one-minute loop runs that, so what expired, and what a stop or a failure left behind, goes without anyone reviewing.

Saving puts a file under DATA/files before its row is committed. Its draft says so first ("placed"), and a name placed that way which neither the
records nor their journal know is taken back (_reclaim): only that name, only what is provably the draft's own, and nothing when in doubt."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat

import files
import images
from journal import Broken
import recovery
import review as rv
from store import USER, Refused, clean

PER_REVIEW = 5 * files.PER_MESSAGE  # unsent files of all submissions on one review, so that abandoned ones do not pile up without end
OLD_PAGE = "갈피 화면이 바뀌었습니다. 새로고침한 뒤 다시 첨부해 주세요. 이 말은 보내지 않았습니다."
NOT_THIS = "첨부할 검수 대상을 확인해 주세요."
USED = "이미 다른 요청에 쓴 첨부 번호입니다. 새로고침한 뒤 다시 첨부해 주세요. 이 말은 보내지 않았습니다."
FIVE = f"한 번에 {files.PER_MESSAGE}개까지 첨부할 수 있습니다."
FULL = "첨부를 담을 공간이 가득 찼습니다."
ARCHIVED = "보관한 대화입니다. 먼저 다시 열어 주세요."
LOST = files.GONE + " 이 말은 보내지 않았습니다."


def batch_name(value):
    """Whether this is a name a page can have given one submission: 128 random bits in hex."""
    return isinstance(value, str) and bool(files.STORED.fullmatch(value))


def _slot(value):
    return type(value) is int and 0 <= value < files.PER_MESSAGE


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path, value):
    part = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as to:
        json.dump(value, to)
        to.flush()
        os.fsync(to.fileno())
    os.replace(part, path)
    _sync_folder(path.parent)


def _sync_folder(path):
    opened = os.open(path, os.O_RDONLY)
    try:
        os.fsync(opened)
    finally:
        os.close(opened)


def _leftover(folder_fd, name, draft, record):
    """Whether what lies under `name` is this draft's own bytes: the very file, or a copy of them, whole or cut off. record: the size and
    SHA-256 the draft's bytes have to have for a copy to be compared with them."""
    found = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
    if not stat.S_ISREG(found.st_mode):
        return False
    try:
        if os.path.samestat(found, os.lstat(draft)):
            return True
        data = draft.read_bytes()
    except FileNotFoundError:
        return False  # nothing left to compare with
    if found.st_nlink != 1 or record and (len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["sha256"]):
        return False
    with open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd), "rb") as there:
        return data.startswith(there.read(len(data) + 1))


def _place_bytes(source, target):
    try:
        os.link(source, target)
    except OSError:  # DATA/files is on another filesystem, or one without links
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
            to.write(source.read_bytes())
            to.flush()
            os.fsync(to.fileno())


def _remove(folder, stored):
    for name in (stored, f"{stored}.part", f"{stored}.thumb"):
        (folder / name).unlink(missing_ok=True)


class ReviewUploads:
    def __init__(self, chats):
        self.c = chats

    @property
    def root(self):
        return Path(self.c.s.path).parent / "review-uploads"

    # The drafts. A record with a size waits to be sent; one without is what is left of a sent one, so that the same request asked again is known.

    def _batch(self, batch):
        """(what the submission is for, {slot: record}) of one batch; (None, {}) when there is none."""
        folder = self.root / batch
        found = {}
        for slot in range(files.PER_MESSAGE):
            record = _read(folder / f"{slot}.json")
            if record:
                found[slot] = record
        return (_read(folder / "scope.json") if found else None), found

    def _names(self):
        """The batches there are folders for. Anything else in the root, and any link, is not this module's and is left alone."""
        try:
            with os.scandir(self.root) as entries:
                return [e.name for e in entries if batch_name(e.name) and e.is_dir(follow_symlinks=False)]
        except FileNotFoundError:
            return []

    def _batches(self):
        return {name: self._batch(name) for name in self._names()}

    # Upkeep

    def sweep(self):
        """For the server's one-minute loop. Never raises: the loop has other work. Nothing is opened while there are no drafts."""
        try:
            if self._names():
                self.c._ready()  # outside a transaction: nothing placed is taken back while the records and their journal are not level
                self.c.s._run(self._sweep)
        except Exception as e:  # noqa: BLE001
            print(f"review drafts not tidied: {type(e).__name__}", flush=True)

    def _sweep(self, db, now):
        """In a write transaction: bring the drafts to what the records and the clock say. Outside this module's own folders only what a draft placed
        and the records never took is removed (_reclaim); no record is touched. What cannot be removed, read or judged stays, still counted, and is
        tried again."""
        for batch in self._names():
            try:
                self._tidy(db, now, batch)
            except OSError as e:
                print(f"review drafts not tidied: {type(e).__name__}", flush=True)

    def _tidy(self, db, now, batch):
        folder, held = self.root / batch, {}
        for slot in range(files.PER_MESSAGE):
            try:  # any other failure to read leaves the whole batch as it is
                held[slot] = json.loads((folder / f"{slot}.json").read_text())
            except (FileNotFoundError, ValueError):
                pass  # none, or never written whole: what it named goes with the rest that no record names
        sent = {r["stored"] for r in self._sent(db, held)}
        for slot, record in list(held.items()):
            try:
                if "size" in record and record["stored"] in sent:  # saved, and the drafts were not closed after it
                    held[slot] = self._receipt(folder, slot, record, now)
                    continue
                # Also before it expires: no submission is being saved now, so what is placed and unknown was left behind.
                done = "size" not in record or self._reclaim(db, folder, record)
                if record["expires"] <= now and done:
                    _remove(folder, record["stored"])
                    (folder / f"{slot}.json").unlink(missing_ok=True)
                    del held[slot]
            except OSError as e:
                print(f"review drafts not tidied: {type(e).__name__}", flush=True)
        if not held:
            shutil.rmtree(folder, ignore_errors=True)
            return
        named = {"scope.json", *(f"{slot}.json" for slot in held)}
        for record in held.values():
            if "size" in record:
                named.update((record["stored"], f"{record['stored']}.part", f"{record['stored']}.thumb"))
        with os.scandir(folder) as entries:  # half-written records and pictures, bytes whose record is gone
            left = [e.path for e in entries if e.name not in named and not e.is_dir(follow_symlinks=False)]
        for path in left:
            os.unlink(path)

    def _receipt(self, folder, slot, record, now):
        """The records hold this file now. Only which it was stays here, for as long as an unsent one would have."""
        _remove(folder, record["stored"])
        kept = {"stored": record["stored"], "expires": now + files.STAGED_FOR}
        _write(folder / f"{slot}.json", kept)
        return kept

    def _sent(self, db, held):
        """The records' own rows of this batch's files that are on a message. The records say it, not the draft."""
        if not held:
            return []
        stored = [r["stored"] for r in held.values()]
        return db.execute(f"SELECT id,stored,message FROM files WHERE stored IN ({','.join('?' * len(stored))}) AND message IS NOT NULL", stored).fetchall()

    def _asked(self, task, turn, action, card):
        if type(task) is not int or type(turn) is not int or not 0 < task < 1 << 63 or turn <= 0 or action not in ("return", "reopen") or not isinstance(card, str):
            raise Refused(NOT_THIS)
        return {"task": task, "turn": turn, "action": action, "card": card}

    def _review(self, db, scope):
        """(task, its conversation) while the review that was asked about is still the one waiting."""
        c = self.c
        t = c.s._row(db, "tasks", f"T-{scope['task']}", "T")
        if not t["chat"] or t["requester"] != USER or t["turn"] != scope["turn"]:
            raise Refused("작업이 바뀌어 첨부하지 않았습니다.")
        chat = c._chat(db, f"H-{t['chat']}")
        if t["worker"] != chat["who"]:
            raise Refused("작업이 바뀌어 첨부하지 않았습니다.")
        if scope["action"] == "return":
            if t["state"] != "open" or t["holder"] != USER or t["role"] != "reviewer" or not scope["card"]:
                raise Refused("검수 차례가 바뀌어 첨부하지 않았습니다.")
            c._on_card(db, t, scope["card"], "고쳐 달라는 말")
        elif scope["card"] or t["state"] != "closed" or t["result"] not in ("accepted", "completed"):
            raise Refused("작업이 바뀌어 첨부하지 않았습니다.")
        return t, chat

    # What was placed under DATA/files and never saved

    def _referenced(self, db, stored):
        """Whether the records or their journal name this file. None when they cannot be trusted to say."""
        c = self.c
        if recovery.is_quarantined(db) or recovery.files_quarantined(db) or not c.trusted:
            return None
        if db.execute("SELECT 1 FROM files WHERE stored=?1 UNION ALL SELECT 1 FROM file_removals WHERE stored=?1"
                      " UNION ALL SELECT 1 FROM file_events WHERE stored=?1", (stored,)).fetchone():
            return True
        try:
            read = c.journal.read()
        except (Broken, OSError):
            return None
        head = db.execute("SELECT * FROM file_journal").fetchone()
        if head and (head["ident"] != read.ident or not read.holds(head["n"], head["mac"])):
            return None
        return any(event["stored"] == stored for event in read.events)

    def _reclaim(self, db, folder, record):
        """Take back what a submission that was never saved placed under this draft's own name. Only inside a write transaction: none is being saved
        then. True when the draft may be given up: nothing is there, or what is there is not provably a leftover and stays. False when that cannot be
        told now: the draft is kept and this is asked again."""
        c, stored = self.c, record["stored"]
        if "placed" not in record or not batch_name(stored):  # a stored name has the same shape
            return True
        there = []
        for kind, draft, expected in (("objects", folder / stored, record), ("thumbs", folder / f"{stored}.thumb", None)):
            try:
                fd = files._folder(c.files_at, kind, stored[:2])  # through no link
                if fd is None:
                    continue
                try:
                    os.stat(stored, dir_fd=fd, follow_symlinks=False)
                finally:
                    os.close(fd)
            except FileNotFoundError:
                continue
            there.append((kind, draft, expected))
        if not there:
            return True
        referenced = self._referenced(db, stored)
        if referenced is None:
            return False
        if referenced or record["placed"] != recovery.restore_key(db):  # saved once, or placed beside records that were since put back
            print("review drafts: a file under DATA/files was left where it is", flush=True)
            return True
        for kind, draft, expected in there:
            fd = files._folder(c.files_at, kind, stored[:2])
            if fd is None:  # never work from the current directory instead
                continue
            try:
                if _leftover(fd, stored, draft, expected):
                    os.unlink(stored, dir_fd=fd)
                    os.fsync(fd)
                else:
                    print("review drafts: a file under DATA/files was left where it is", flush=True)
            finally:
                os.close(fd)
        return True

    # Uploading

    def reserve(self, review, name, size):
        """Room for one file of a submission, taken before a byte of it is read. review: [task, turn, action, card, batch, slot]."""
        c = self.c
        if type(size) is not int or size <= 0:
            raise Refused("빈 파일은 올릴 수 없습니다.")
        if size > files.ONE:
            raise Refused(f"파일 하나는 {files.ONE // 1024 // 1024}MB까지입니다.")
        if not isinstance(review, list) or len(review) != 6 or not batch_name(review[4]):
            raise Refused(OLD_PAGE)
        *asked, batch, slot = review
        scope = self._asked(*asked)
        if not _slot(slot):
            raise Refused(FIVE)
        if not c._ready():
            raise Refused(files.NOT_READY)
        name, stored = files.display_name(name), secrets.token_hex(16)
        c._folders(c.files_at / "parts", c.files_at / "objects")

        def work(db, now):
            _, chat = self._review(db, scope)
            c.s._member(chat["who"])
            mine = c._current(chat["who"])
            if not mine:
                raise Refused(files.UNSURE)
            if chat["archived_at"] is not None:
                raise Refused(ARCHIVED)
            self._sweep(db, now)
            batches = self._batches()
            held_scope, held = batches.get(batch, (None, {}))
            if held and held_scope != scope or self._sent(db, held):
                raise Refused(USED)
            # Only this submission's earlier try at this same place makes way: its answer was lost, or it is still coming in.
            others = [(b, s, r) for b, (_, found) in batches.items() for s, r in found.items() if "size" in r and (b, s) != (batch, slot)]
            waiting = [r for b, _, r in others if batches[b][0] == scope]
            if len(waiting) >= PER_REVIEW:
                minutes = max(1, -(-(min(r["expires"] for r in waiting) - now) // 60))
                wait = f"{-(-minutes // 60)}시간" if minutes > 60 else f"{minutes}분"
                raise Refused(f"이 검수에 올려 두고 보내지 않은 파일이 {len(waiting)}개라 더 올릴 수 없습니다. 전송에 실패한 채 열어 둔 화면이 있으면 거기서 다시 보내거나 취소해 주세요."
                              f" 남은 것은 만료되면 지워지며, 가장 이른 것은 약 {wait} 안에 지워집니다.")
            used = db.execute("SELECT (SELECT COALESCE(SUM(size),0) FROM files)+(SELECT COALESCE(SUM(size),0) FROM file_removals)").fetchone()[0]
            if used + sum(r["size"] for _, _, r in others) + size > files.TOTAL:
                raise Refused(FULL)
            c._space(db, size + sum(r["size"] for _, _, r in others if r["state"] == "uploading"))
            folder = self.root / batch
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder.mkdir(mode=0o700, exist_ok=True)
            if slot in held:
                if "size" in held[slot] and not self._reclaim(db, folder, held[slot]):
                    raise Refused(files.NOT_READY)
                _remove(folder, held[slot]["stored"])
            _write(folder / "scope.json", scope)
            _write(folder / f"{slot}.json", {"stored": stored, "name": name, "size": size, "state": "uploading", "chat": chat["id"],
                                             "who": chat["who"], "registration": mine, "created": now, "expires": now + files.UPLOADING_FOR})
            return {"batch": batch, "slot": slot, "stored": stored, "name": name, "size": size}

        return c._run(work)

    def part_path(self, held):
        return self.root / held["batch"] / f"{held['stored']}.part"

    def _record(self, held):
        """The draft this upload still is, or None when a later try or a cancel took its place."""
        record = _read(self.root / held["batch"] / f"{held['slot']}.json")
        return record if record and record["stored"] == held["stored"] else None

    def release(self, held):
        """The upload did not arrive whole."""
        def work(db, now):
            folder = self.root / held["batch"]
            if self._record(held):
                (folder / f"{held['slot']}.json").unlink(missing_ok=True)
            _remove(folder, held["stored"])

        self.c._run(work)

    def stage(self, held):
        part = self.part_path(held)
        try:
            data = part.read_bytes()
        except FileNotFoundError:
            raise Refused(files.GONE) from None
        if len(data) != held["size"]:
            raise Refused("파일을 끝까지 받지 못했습니다. 다시 올려 주세요.")
        kind, mime = files.inspect(held["name"], data)
        with open(part, "rb+") as f:
            os.fsync(f.fileno())

        def work(db, now):
            record = self._record(held)
            if not record:
                raise Refused(files.GONE)
            os.replace(part, part.with_name(held["stored"]))
            _write(part.with_name(f"{held['slot']}.json"), record | {"state": "staged", "kind": kind, "mime": mime,
                                                                    "sha256": hashlib.sha256(data).hexdigest(), "expires": now + files.STAGED_FOR})
            return {"slot": held["slot"], "name": held["name"], "size": held["size"], "picture": kind == "image"}

        return self.c._run(work)

    def set_thumbnail(self, batch, slot, data):
        """A small JPEG of a picture that waits here, made by the owner's browser. Only pixels are kept of it."""
        small = len(data) <= files.THUMB and images.bare_jpeg(data, files.THUMB_SIDE)
        if not small or not batch_name(batch) or not _slot(slot):
            raise Refused("작은 그림을 받지 않았습니다.")

        def work(db, now):
            record = self._batch(batch)[1].get(slot)
            if not record or "size" not in record or record["state"] != "staged" or record["kind"] != "image" or record["expires"] <= now:
                raise Refused(files.GONE)
            folder = self.root / batch
            if not self._reclaim(db, folder, record):  # the picture about to be replaced is what a placed one is compared with
                raise Refused(files.NOT_READY)
            part = folder / f"{record['stored']}.{secrets.token_hex(4)}.tmp"
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
                to.write(small)
                to.flush()
                os.fsync(to.fileno())
            os.replace(part, folder / f"{record['stored']}.thumb")

        self.c._ready()  # outside a transaction, as the upkeep does
        self.c._run(work)
        return {}

    def discard(self, batch):
        """The page gives up a submission it never saved. What was sent after all stays."""
        if not batch_name(batch):
            raise Refused(OLD_PAGE)

        def work(db, now):
            folder, held = self.root / batch, self._batch(batch)[1]
            if self._sent(db, held):
                return
            done = [self._reclaim(db, folder, r) for r in held.values() if "size" in r]
            if all(done):  # else the upkeep takes it up again
                shutil.rmtree(folder, ignore_errors=True)

        self.c._ready()
        self.c._run(work)
        return {}

    # Saving

    def submit(self, ref, action, turn, text, card, batch, slots):
        """Send a result back, or reopen it, with this submission's files: the words, the files and the turn are saved together or not at all."""
        c = self.c
        if not batch_name(batch):
            raise Refused(OLD_PAGE)
        if not isinstance(slots, list) or not slots or not all(_slot(s) for s in slots) or len(set(slots)) != len(slots):
            raise Refused(FIVE)
        if not c._ready():
            raise Refused(files.NOT_READY + " 이 말은 보내지 않았습니다.")
        text = clean("고칠 점", text)
        placed = []  # the drafts put under DATA/files for rows that have yet to be saved

        def work(db, now):
            scope = self._asked(c.s._row(db, "tasks", ref, "T")["id"], turn, action, card)
            held_scope, held = self._batch(batch)
            sent = self._sent(db, held)
            if sent:  # asked again because no answer arrived. Looked at before anything the saved request itself made stale.
                words = db.execute("SELECT text FROM messages WHERE id=?", (sent[0]["message"],)).fetchone()["text"]
                if held_scope != scope or words != text or sorted(slots) != sorted(held) or len(sent) != len(held):
                    raise Refused(USED)
                return held
            t, chat = self._review(db, scope)
            self._sweep(db, now)
            held_scope, held = self._batch(batch)
            if held_scope != scope or sorted(slots) != sorted(held) or any("size" not in r or r["state"] != "staged" for r in held.values()):
                raise Refused(LOST)
            message = c._post(db, now, chat, USER, text, t["id"])
            rv.route(db, message, chat["id"], t["id"])
            refs = [self._keep(db, now, self.root / batch, slot, held[slot], placed) for slot in sorted(held)]
            c._attach(db, now, chat, message, refs)
            if db.execute("SELECT (SELECT COALESCE(SUM(size),0) FROM files)+(SELECT COALESCE(SUM(size),0) FROM file_removals)").fetchone()[0] > files.TOTAL:
                raise Refused(FULL + " 이 말은 보내지 않았습니다.")
            if action == "return":
                c.s._done(db, now, USER, ref, turn, "returned", text)
            else:
                c.s._reopen(db, now, t, USER, turn, text)
                c._place(db, t)
            return held

        try:
            held = c._run(work)
        except BaseException:
            self._take_back(self.root / batch, placed)
            raise
        try:
            c._run(lambda db, now: self._close(db, now, batch, held))
        except (OSError, sqlite3.Error):
            pass  # saved already: the upkeep closes what is left of the drafts
        c.sync()
        return {}

    def _keep(self, db, now, folder, slot, record, placed):
        """In submit's transaction: one draft becomes a file of the owner's that waits to be sent, which _attach then sends."""
        c, stored = self.c, record["stored"]
        try:
            data = (folder / stored).read_bytes()
        except OSError:
            raise Refused(LOST) from None
        if len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise Refused(LOST)
        if not self._reclaim(db, folder, record):  # an earlier try that stopped before its rows were saved
            raise Refused(files.NOT_READY + " 이 말은 보내지 않았습니다.")
        thumb = (folder / f"{stored}.thumb").is_file()
        targets = [(folder / stored, c.object_path(stored))] + ([(folder / f"{stored}.thumb", c.thumb_path(stored))] if thumb else [])
        if any(os.path.lexists(target) for _, target in targets):
            raise Refused(LOST)  # not provably a leftover of this draft: it stays as it is
        record = record | {"placed": recovery.restore_key(db)}
        _write(folder / f"{slot}.json", record)  # said before it is done, so that a stop at any point from here leaves what can be told
        placed.append(record)
        for source, target in targets:
            c._folders(target.parent.parent, target.parent)
            _place_bytes(source, target)
            _sync_folder(target.parent)
        ident = db.execute("INSERT INTO files(chat,who,registration,name,kind,mime,size,sha256,stored,state,created_at,expires_at,thumb)"
                           " VALUES(?,?,?,?,?,?,?,?,?,'staged',?,?,?)",
                           (record["chat"], record["who"], record["registration"], record["name"], record["kind"], record["mime"], record["size"],
                            record["sha256"], stored, record["created"], record["expires"], int(thumb))).lastrowid
        c._file_log(db, now, ident, "올리기 시작")
        return f"F-{ident}"

    def _take_back(self, folder, placed):
        """A request that placed files and was not saved. In a transaction of its own, so that no retry is placing them meanwhile. What cannot be
        done now the upkeep does."""
        if not placed:
            return
        try:
            self.c.s._run(lambda db, now: [self._reclaim(db, folder, record) for record in placed])
        except (OSError, sqlite3.Error):
            pass

    def _close(self, db, now, batch, held):
        folder = self.root / batch
        for slot, record in held.items():
            if "size" in record and folder.is_dir():
                self._receipt(folder, slot, record, now)
