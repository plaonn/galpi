"""Unified encrypted, incremental backup and restore for Galpi records and attached files.

  python backup_files.py backup   --data DATA --repo REPO (--recipient age1... | --recipient-file FILE) [--journal DIR] [--checkpoint FILE] [--age-bin AGE]
  python backup_files.py restore  --repo REPO --identity KEY_OR_DASH --into NEW_DATA --journal DIR --checkpoint FILE TRUST [--exercise-journal NEW_DIR | --real-recovery]
  python backup_files.py restore  --repo REPO --identity KEY_OR_DASH --into NEW_DATA --journal-copy --quarantine-files --journal-key KEY_OR_DASH (TRUST | --without-head-pin) [--real-recovery]
  python backup_files.py verify-journal --data DATA --journal DIR --checkpoint FILE TRUST [--repo REPO --identity KEY_OR_DASH]    (only says what would happen)
      ... --exercise-journal NEW_DIR           (does it with a copy of the journal; the one in use is only read)
      ... --real-recovery --plan PLAN          (does it with the journal in use, exactly as the plan said)
  python backup_files.py recover-checkpoint --data DATA --journal DIR --checkpoint FILE TRUST [--apply]
  python backup_files.py confirm  --data DATA [--keep-webhooks]
  python backup_files.py status   --data DATA
  python backup_files.py head     --journal DIR [--checkpoint FILE]
  python backup_files.py prune    --repo REPO --journal DIR [--checkpoint FILE] [--keep-days 30] [--apply]

TRUST is --head-pin FILE (the signed head the Mac kept at its last pull) or --expect-head SNAPSHOT:INDEX_SHA256:N:MAC (as a backup or a pull
printed it, kept elsewhere). Without it a server disk put back whole, journal and checkpoint included, would look current. It proves nothing
about what happened after that pull: a deletion made later and lost with the server is not known to anyone.

A restore is an exercise unless --real-recovery is given: it cannot be confirmed and never writes to a journal in use.

REPO holds each attached original once, encrypted by itself, and for every run a small snapshot: the database (compressed and age-encrypted),
a signed encrypted manifest, and a signed plaintext index with SHA-256 hashes for pull verification. A signed head.json and encrypted journal.age
are updated last. Nothing in DATA is modified during backup (staging happens in a private 0700 directory inside REPO).

Both the files' journal and its independent signed head/checkpoint live outside DATA and outside any restored directory. Ordinary restore fails
closed if the live journal or independent checkpoint is missing, tampered, foreign, stale, or rolled back. Using --journal-copy alone fails
closed because post-backup deletions or revocations are unknown; --journal-copy --quarantine-files restores the database while keeping all
attached files quarantined (no original/preview/download/share/assistant reads) until a trusted current journal and checkpoint are verified via
verify-journal. Releasing quarantined files without a trusted current journal is an explicit disaster-recovery exception requiring separate
informed user permission and is not automated.

Every restored database starts quarantined (confirmed=0): hooks webhooks, new-work counters, and background watch settlement are held until
explicit `confirm`. Assistants are also not told how others look until the owner has said on the screen, after that restore,
who stays hidden (README, "After records are restored"). Tokens, web-password, oauth.json, oauth.sqlite3, brands.json, looks.sqlite3, and the journal key are never backed up.
"""

import argparse
from contextlib import closing, contextmanager
import fcntl
import getpass
import gzip
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from files import ONE, SCHEMA, STORED, TOTAL, note, open_file, remove_file, replay
from journal import Broken, Journal, parse_key_hex
import recovery

DB = "handoff.sqlite3"
KEEP_DAYS = 30
DB_LIMIT = 4 * 1024 * 1024 * 1024
MIN_AGE_VERSION = (1, 3)
AGE_HEADER = b"age-encryption.org/v1\n"
AGE_BIN_ENVS = ("GALPI_AGE_BIN",)
STAGE_PREFIX = ".galpi-backup-stage-"
HEAD = re.compile(r"(\d{8}-\d{8}T\d{6}Z):([0-9a-f]{64}):(\d{1,12}):([0-9a-f]{64})")  # what head_line() writes
NO_TRUST = ("needs what was kept outside the server: --head-pin (the Mac's) or --expect-head SNAPSHOT:INDEX_SHA256:N:MAC; "
            "a whole old disk cannot be told from the current one without it")
SNAPSHOT = re.compile(r"\d{8}-\d{8}T\d{6}Z")  # monotonic sequence number, then UTC timestamp
OBJECT = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{64}\.age")
SECRET_KEY_RE = re.compile(r"AGE-SECRET-KEY[^\s\"']*", re.IGNORECASE)
VERSION_RE = re.compile(r"v?(\d+)\.(\d+)")
UNHELPFUL_REPORT_LINE = "report unexpected or unhelpful errors"


class Failed(Exception):
    """Nothing was made. The message says why, without any secret, file name, or content."""


class InterruptedBackup(Failed):
    """Raised on SIGINT/SIGTERM so private staging directories are cleaned up before exit."""

    def __init__(self, signum):
        self.signum = signum
        super().__init__(f"interrupted by signal {signum}")


class _Deleted(Exception):
    """The user deleted a file the snapshot names before it was copied."""


def redact_secrets(text):
    return SECRET_KEY_RE.sub("<redacted-key>", str(text or ""))


def _sanitize_age_error(stderr, returncode):
    lines = []
    for raw in (stderr or "").splitlines():
        line = raw.strip()
        if not line or UNHELPFUL_REPORT_LINE in line.lower():
            continue
        lines.append(redact_secrets(line))
    detail = lines[0] if lines else f"exit code {returncode}"
    return detail[:200]


def resolve_age_bin(age_bin=None, *, check_version=True):
    """Resolve an existing executable age binary (>= 1.3) without installing anything."""
    candidate = age_bin
    if not candidate:
        for env_name in AGE_BIN_ENVS:
            if os.environ.get(env_name):
                candidate = os.environ[env_name]
                break
    if candidate:
        path = Path(candidate)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise Failed("configured age binary is not an executable file")
    else:
        found = shutil.which("age")
        if not found:
            raise Failed("age executable not found; pass --age-bin or configure an existing age >= 1.3 binary")
        path = Path(found)
    if check_version:
        try:
            run = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            raise Failed("could not check age version") from None
        ver_text = (run.stdout or run.stderr or "").strip()
        match = VERSION_RE.search(ver_text)
        if run.returncode != 0 or not match:
            raise Failed("could not determine age version (requires age >= 1.3)")
        ver = (int(match.group(1)), int(match.group(2)))
        if ver < MIN_AGE_VERSION:
            raise Failed(f"age {ver[0]}.{ver[1]} is too old; requires age >= {MIN_AGE_VERSION[0]}.{MIN_AGE_VERSION[1]} for post-quantum keys")
    return path


def load_recipients(*, recipient=None, recipient_file=None):
    """Validate public age recipients and reject any private key material."""
    if bool(recipient) == bool(recipient_file):
        raise Failed("specify exactly one of --recipient or --recipient-file")
    if recipient is not None:
        raw_text = "\n".join(recipient) if isinstance(recipient, (list, tuple)) else str(recipient)
    else:
        path = Path(recipient_file)
        if not path.is_file():
            raise Failed("recipient file does not exist")
        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise Failed("recipient file could not be read as UTF-8") from None
    if SECRET_KEY_RE.search(raw_text):
        raise Failed("private key material is not allowed as a recipient")
    recipients = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.startswith("age1") or any(ch.isspace() for ch in line):
            raise Failed("invalid public age recipient format")
        recipients.append(line)
    if not recipients:
        raise Failed("no public age recipients found")
    return recipients


def read_identity_from_stdin():
    """Read one age private key from a hidden prompt or stdin pipe; never touches disk or argv."""
    text = getpass.getpass("age private key (hidden): ") if sys.stdin.isatty() else sys.stdin.read()
    keys = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if len(keys) != 1 or not SECRET_KEY_RE.fullmatch(keys[0]):
        raise Failed("standard input must hold exactly one age private key")
    return keys[0]


def read_journal_key_from_stdin():
    """Read the hex journal key from a hidden prompt or stdin pipe; never touches disk or argv."""
    text = getpass.getpass("journal key (hidden): ") if sys.stdin.isatty() else sys.stdin.read()
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if len(lines) != 1:
        raise Failed("standard input must hold exactly one journal key")
    try:
        return parse_key_hex(lines[0])
    except Broken as e:
        raise Failed(str(e)) from None


@contextmanager
def _trap_signals():
    """Convert SIGINT/SIGTERM into InterruptedBackup so finally blocks clean up staging dirs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum, _frame):
        raise InterruptedBackup(signum)

    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, handler)
    try:
        yield
    finally:
        for sig, prev in previous.items():
            signal.signal(sig, prev)


def _remove_tree_safe(path):
    """Remove a private staging directory while deferring SIGINT/SIGTERM."""
    is_main = threading.current_thread() is threading.main_thread()
    previous = {}
    if is_main:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, signal.SIG_IGN)
    try:
        if path and path.exists():
            shutil.rmtree(path)
    finally:
        for sig, prev in previous.items():
            signal.signal(sig, prev)


@contextmanager
def _private_stage(parent, prefix):
    path = Path(tempfile.mkdtemp(dir=parent, prefix=prefix))
    os.chmod(path, 0o700)
    try:
        yield path
    finally:
        _remove_tree_safe(path)


def _is_within(path, container):
    try:
        p = Path(path).resolve(strict=False)
        c = Path(container).resolve(strict=False)
        return p == c or c in p.parents
    except OSError:
        return True


def _must_be_outside(path, container, label, container_label):
    if path is not None and _is_within(path, container):
        raise Failed(f"{label} must be outside {container_label}")


def default_journal(data):
    resolved = Path(data).resolve(strict=False)
    name = "file-journal" if resolved.name == "data" else f"{resolved.name}-file-journal"
    return resolved.parent / name


def default_checkpoint(data):
    resolved = Path(data).resolve(strict=False)
    name = "file-checkpoint" if resolved.name == "data" else f"{resolved.name}-file-checkpoint"
    return resolved.parent / name


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _live(data):
    return closing(sqlite3.connect((data / DB).resolve().as_uri() + "?mode=ro", uri=True, timeout=30))


def _attached(db):
    """(stored, size, sha256) of every attached file the database names."""
    if not _has(db, "files"):
        return []
    return db.execute("SELECT stored,size,sha256 FROM files WHERE state='attached' ORDER BY id").fetchall()


def _level(db):
    """How far into the journal these records reach, or None when they never had anything to write there."""
    row = _has(db, "file_journal") and db.execute("SELECT ident,n,mac FROM file_journal").fetchone()
    return {"ident": row[0], "n": row[1], "mac": row[2]} if row else None


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write(path, data):
    """A new file, only the owner's, on disk when this returns."""
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
        to.write(data)
        to.flush()
        os.fsync(to.fileno())


def _replace_private(path, data):
    part = path.parent / f".{path.name}.{os.getpid()}.tmp"
    part.unlink(missing_ok=True)
    try:
        _write(part, data)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def _seal(data, to, recipients, age_path):
    cmd = [str(age_path)]
    for rec in recipients:
        cmd.extend(["-r", rec])
    with open(os.open(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as sealed:
        run = subprocess.run(cmd, input=data, stdout=sealed, stderr=subprocess.PIPE)
        if run.returncode:
            raise Failed("encryption failed: " + _sanitize_age_error(run.stderr.decode(errors="replace"), run.returncode))
        os.fsync(sealed.fileno())


def _open(path, identity, age_path, *, identity_text=None):
    if identity_text is not None:
        cmd = [str(age_path), "-d", "-i", "-", str(path)]
        run = subprocess.run(cmd, input=(identity_text + "\n").encode("utf-8"), capture_output=True)
    else:
        cmd = [str(age_path), "-d", "-i", str(identity), str(path)]
        run = subprocess.run(cmd, capture_output=True)
    if run.returncode:
        raise Failed("a part of the copy cannot be decrypted whole: wrong key, or changed, cut or missing")
    return run.stdout


def _signed(journal, what, body):
    """body with a mark under the journal's key: anyone can encrypt to a public key, only the key's holder can write this."""
    text = json.dumps(body, separators=(",", ":"), sort_keys=True)
    return json.dumps({"body": text, "mac": hmac.new(journal._key(), f"{what}\n{text}".encode(), "sha256").hexdigest()}).encode()


def _checked(journal, what, data):
    try:
        outer = json.loads(data)
        if not hmac.compare_digest(outer["mac"], hmac.new(journal._key(), f"{what}\n{outer['body']}".encode(), "sha256").hexdigest()):
            raise Failed(f"the {what} of a snapshot was changed, or the journal key is another")
        return json.loads(outer["body"])
    except (ValueError, KeyError, TypeError):
        raise Failed(f"the {what} of a snapshot cannot be read") from None


def _index(journal, snapshot):
    """The signed plain list of one snapshot, which has to be that snapshot's own: a renamed one would pass for a later one."""
    index = _checked(journal, "index", (snapshot / "index").read_bytes())
    if index["name"] != snapshot.name:
        raise Failed("a snapshot is not under the name it was made with")
    return index


def head_line(body):
    """One line to keep elsewhere that says as much as a head pin."""
    return f"{body['snapshot']}:{body['index_sha256']}:{body['head']['n']}:{body['head']['mac']}"


def _trust(kept, head_pin, expected):
    """The point the caller brings from outside: a signed head pin, or the same written as one line. None when neither was given."""
    if head_pin and expected:
        raise Failed("give one of --head-pin and --expect-head")
    if head_pin:
        try:
            pin = _checked(kept, "head", Path(head_pin).read_bytes())
        except OSError:
            raise Failed("the independent head pin cannot be read") from None
        return {"snapshot": pin["snapshot"], "index_sha256": pin["index_sha256"], "n": pin["head"]["n"], "mac": pin["head"]["mac"], "ident": pin["head"]["ident"]}
    if expected:
        found = HEAD.fullmatch(str(expected).strip())
        if not found:
            raise Failed("--expect-head is SNAPSHOT:INDEX_SHA256:N:MAC")
        return {"snapshot": found[1], "index_sha256": found[2], "n": int(found[3]), "mac": found[4], "ident": None}
    return None


def _reaches_trust(read, trust):
    """The journal goes at least as far as the outside point, by the same history."""
    if trust["ident"] not in (None, read.ident) or not read.holds(trust["n"], trust["mac"]):
        raise Failed("the journal is older than the independent head, or another's")


def _repo_head(kept, repo, read):
    """The repository's own signed head, or None when it is not there."""
    if not (repo / "head.json").exists():
        return None
    own = _checked(kept, "head", (repo / "head.json").read_bytes())
    if own["head"]["ident"] != read.ident or not read.holds(own["head"]["n"], own["head"]["mac"]):
        raise Failed("the journal is older than the repository head, or another's")
    return own


def _choose(found, wanted, own, trust):
    """(snapshot directory, its note). The newest one, only when the repository's head and the outside point agree that it is; any other only by name."""
    names = {p.name: p for p in found}
    known = [("head.json", own)] * bool(own) + [("the independent head", trust)] * bool(trust)
    for who, said in known:
        if said["snapshot"] in names and _sha256_file(names[said["snapshot"]] / "index") != said["index_sha256"]:
            raise Failed(f"the snapshot {who} names was altered")
    newest = max([*names, *(said["snapshot"] for _, said in known)])
    if wanted:
        if wanted not in names:
            raise Failed("there is no such snapshot in the repository")
        note = "the newest known" if wanted == newest else f"OLDER than the newest known snapshot {newest}, chosen by name"
        if own and wanted > own["snapshot"]:
            note += "; head.json does not name it: its backup was interrupted at the end"
        return names[wanted], note
    choose = "; to restore an older one knowingly, name it with --snapshot"
    if not own:
        raise Failed("the repository has no head.json, so a missing newest snapshot would not be seen" + choose)
    for who, said in known:
        if said["snapshot"] not in names:
            raise Failed(f"the snapshot {who} names is missing from the repository" + choose)
    if newest != own["snapshot"]:
        raise Failed(f"head.json names {own['snapshot']} but {newest} is there too: a backup was interrupted at the end, or head.json is an old one. "
                     f"Run the backup again if the server is there, or name one with --snapshot")
    return names[newest], "the newest known"


@contextmanager
def _locked(repo):
    """One backup or prune at a time: pruning must not take what a backup has written and not yet listed."""
    fd = os.open(repo / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _snapshots(repo):
    return sorted(p for p in (repo / "snapshots").glob("*") if SNAPSHOT.fullmatch(p.name))


def _snapshot(data, to):
    with _live(data) as source, closing(sqlite3.connect(to)) as copy:
        source.backup(copy)
        if recovery.files_quarantined(copy):
            raise Failed("cannot back up a database with quarantined files; verify the live journal first")
        if recovery.exercise_mark(copy) is not None:
            raise Failed("cannot back up a restore exercise")
        has_history = False
        if _has(copy, "files"):
            has_history = bool(copy.execute("SELECT 1 FROM files WHERE state IN ('attached','deleted') LIMIT 1").fetchone())
            copy.execute("DELETE FROM files WHERE state IN ('uploading','staged')")  # their bytes are not in the copy
            copy.execute("UPDATE files SET thumb=0")  # nor are the small pictures, which are only a convenience
        if _has(copy, "file_events"):
            has_history = has_history or bool(copy.execute("SELECT 1 FROM file_events LIMIT 1").fetchone())
        if _has(copy, "file_removals"):
            copy.execute("DELETE FROM file_removals")
        copy.commit()
        copy.execute("VACUUM")  # and nothing that was removed lies in the free space of what is sealed
        copy.execute("PRAGMA journal_mode=DELETE")  # all of it in the one file (macOS system Python safe)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Failed("the database does not pass its integrity check")
        return _attached(copy), _level(copy), has_history


def _journal_instance(folder, journal_key=None, checkpoint=None, journal_key_text=None):
    key_bytes = None
    if journal_key_text is not None:
        key_bytes = parse_key_hex(journal_key_text) if isinstance(journal_key_text, str) else bytes(journal_key_text)
        journal_key = None
    return Journal(folder, journal_key, checkpoint=checkpoint, key_bytes=key_bytes)


def _in_use(kept):
    try:
        if kept.exercise_id() is not None:
            raise Failed("that journal is the copy of a restore exercise, not one in use")
    except Broken as e:
        raise Failed(str(e)) from None


def backup(
    data,
    repo,
    recipient=None,
    *,
    recipient_file=None,
    journal=None,
    journal_key=None,
    checkpoint=None,
    age=None,
):
    os.umask(0o077)
    data, repo = Path(data), Path(repo)
    if not (data / DB).is_file():
        raise Failed("no database in the data directory")
    recipients = load_recipients(recipient=recipient, recipient_file=recipient_file)
    age_path = resolve_age_bin(age)
    journal_dir = Path(journal) if journal else default_journal(data)
    checkpoint_path = Path(checkpoint) if checkpoint else default_checkpoint(data)
    _must_be_outside(checkpoint_path, data, "checkpoint", "data directory")
    _must_be_outside(checkpoint_path, repo, "checkpoint", "backup repository")
    _must_be_outside(repo, data, "backup repository", "data directory")
    kept = _journal_instance(journal_dir, journal_key, checkpoint=checkpoint_path)
    _in_use(kept)
    try:
        for folder in (repo, repo / "objects", repo / "snapshots"):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _trap_signals(), _locked(repo):
            for _ in range(3):
                try:
                    return _backup(data, repo, recipients, kept, age_path)
                except _Deleted:
                    pass
        raise Failed("files were deleted while the copy was being made; run it again")
    except InterruptedBackup:
        raise
    except Broken as e:
        raise Failed(f"{e}; no copy was made") from None
    except Failed:
        raise
    except (OSError, sqlite3.Error) as e:
        raise Failed(f"the copy could not be made ({type(e).__name__})") from None


def _backup(data, repo, recipients, journal, age_path):
    made = int(time.time())
    number = max((int(p.name[:8]) for p in _snapshots(repo)), default=0) + 1  # the order is not left to the clock
    name = f"{number:08d}-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(made))
    pending = repo / "snapshots" / f".{name}"
    added = []
    # Stage plaintext snapshot ONLY inside REPO (0700), keeping DATA free of temp files.
    with _private_stage(repo, STAGE_PREFIX) as work:
        snap = work / DB
        rows, level, has_history = _snapshot(data, snap)
        whole = snap.read_bytes()
    existing_snaps = _snapshots(repo)
    cp_exists = bool(journal.checkpoint_at and (journal.checkpoint_at.exists() or journal.checkpoint_at.is_symlink()))
    if not journal.exists():
        if rows or level or has_history or cp_exists or existing_snaps:
            raise Failed("the journal of the attached files is missing; no copy was made")
        journal.create()
    else:
        if journal.checkpoint_at and not cp_exists:
            if rows or level or has_history or existing_snaps or journal.read().events:
                raise Failed("the independent journal checkpoint is missing; refusing to re-sign (recover-checkpoint does, with outside evidence)")
            with journal.locked():
                journal.begin_checkpoint(journal.read())  # a first start that stopped halfway
    with journal.locked():
        events = journal.raw()
        read = journal.read(events)  # taken after the database, so it reaches at least as far
        if level and (level["ident"] != read.ident or not read.holds(level["n"], level["mac"])):
            raise Failed("the journal does not go with these records; no copy was made")
        if journal.checkpoint_at:
            journal.verify_checkpoint(read)
    level = level or {"ident": read.ident, "n": 0, "mac": read.first}
    head_info = {"ident": read.ident, "n": read.head[0], "mac": read.head[1]}
    # Only what a snapshot for these very recipients names is used again: an original sealed for a key since replaced is sealed anew.
    readers = hashlib.sha256("\n".join(sorted(set(recipients))).encode()).hexdigest()
    usable = set()
    for p in existing_snaps:
        try:
            index = _index(journal, p)
        except (Failed, OSError):
            continue  # a spoiled list vouches for nothing
        if index.get("recipients_sha256") == readers:
            usable.update(index["objects"])
    have = {}
    for p in (repo / "objects").iterdir():
        if OBJECT.fullmatch(p.name) and p.name in usable:
            have.setdefault(p.name.partition(".")[0], []).append(p)
    files = []
    try:
        for stored, size, sha in rows:
            kept = next((p for p in have.get(stored, ()) if _sha256_file(p) == p.name.split(".")[1]), None)
            if not kept:
                try:
                    with open_file(data / "files", stored) as source:
                        original = source.read()
                except OSError:
                    with _live(data) as db:
                        if db.execute("SELECT 1 FROM files WHERE stored=? AND state='deleted'", (stored,)).fetchone():
                            raise _Deleted from None
                    raise Failed("an attached original is missing; no copy was made") from None
                if len(original) != size or hashlib.sha256(original).hexdigest() != sha:
                    raise Failed("an attached original is not what was uploaded; no copy was made")
                part = repo / "objects" / f".{stored}"
                part.unlink(missing_ok=True)
                _seal(original, part, recipients, age_path)
                kept = repo / "objects" / f"{stored}.{_sha256_file(part)}.age"
                os.rename(part, kept)
                added.append(kept)
            files.append({"stored": stored, "size": size, "sha256": sha, "object": kept.name})
        _sync(repo / "objects")
        pending.mkdir(mode=0o700)
        _seal(gzip.compress(whole, 6, mtime=0), pending / "db.age", recipients, age_path)
        manifest = {
            "v": 1,
            "name": name,
            "made_at": made,
            "level": level,
            "db": {"size": len(whole), "sha256": hashlib.sha256(whole).hexdigest()},
            "files": files,
        }
        _seal(_signed(journal, "manifest", manifest), pending / "manifest.age", recipients, age_path)
        files_sha = {"db.age": _sha256_file(pending / "db.age"), "manifest.age": _sha256_file(pending / "manifest.age")}
        index_bytes = _signed(
            journal,
            "index",
            {"v": 2, "name": name, "made_at": made, "head": head_info, "objects": [f["object"] for f in files], "files_sha256": files_sha,
             "recipients_sha256": readers},
        )
        _write(pending / "index", index_bytes)
        _sync(pending)
        replaced = repo / ".journal.age"
        replaced.unlink(missing_ok=True)
        _seal(events, replaced, recipients, age_path)
        journal_age_sha = _sha256_file(replaced)
        os.replace(replaced, repo / "journal.age")
        os.rename(pending, repo / "snapshots" / name)
        _sync(repo / "snapshots")
        head_doc = {
            "v": 1,
            "snapshot": name,
            "made_at": made,
            "head": head_info,
            "index_sha256": hashlib.sha256(index_bytes).hexdigest(),
            "journal_age_sha256": journal_age_sha,
        }
        _replace_private(repo / "head.json", _signed(journal, "head", head_doc))
        _sync(repo)
        if journal.checkpoint_at:
            with journal.locked():
                live_read = journal.read()
                journal.verify_checkpoint(live_read)
                journal.write_checkpoint(live_read)
    finally:
        if pending.exists():
            _remove_tree_safe(pending)
    sizes = [p.stat().st_size for p in (repo / "snapshots" / name).iterdir()]
    new = sum(p.stat().st_size for p in added)
    return {
        "snapshot": name,
        "files": len(files),
        "new_files": len(added),
        "new_bytes": new,
        "bytes_to_send": new + sum(sizes) + (repo / "journal.age").stat().st_size + (repo / "head.json").stat().st_size,
        "head": f"{head_info['n']}:{head_info['mac']}",
        "expect_head": head_line(head_doc),
    }


def head(journal, journal_key=None, checkpoint=None, journal_key_text=None):
    try:
        kept = _journal_instance(journal, journal_key, checkpoint=checkpoint, journal_key_text=journal_key_text)
        read = kept.read()
        out = {"journal": read.ident, "events": read.head[0], "expect": f"{read.head[0]}:{read.head[1]}"}
        if checkpoint:
            cp = kept.verify_checkpoint(read)
            out["checkpoint"] = f"{cp['n']}:{cp['mac']}"
        return out
    except Broken as e:
        raise Failed(str(e)) from None


def _prove(into, *, expect_files=True):
    """The database is sound, and when expect_files is True every attached file it names is here as uploaded, with nothing besides."""
    with closing(sqlite3.connect(into / DB)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Failed("the restored database does not pass its integrity check")
        rows = _attached(db)
    if not expect_files:
        files_root = into / "files"
        if files_root.exists() and any(p.is_file() for p in files_root.rglob("*")):
            raise Failed("quarantined restore must not unpack suspect originals")
        return {"files": len(rows), "bytes": 0, "unpacked": 0}
    named = set()
    for stored, size, sha in rows:
        path = into / "files" / "objects" / stored[:2] / stored
        if not path.is_file() or path.stat().st_size != size or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise Failed("the database names a file the copy does not hold as uploaded")
        named.add(path)
    if {p for p in (into / "files").rglob("*") if p.is_file()} != named:
        raise Failed("the copy holds a file the database does not name")
    return {"files": len(rows), "bytes": sum(n for _, n, _ in rows), "unpacked": len(rows)}


def _bring_up(into, read, level, forget_shares, *, remove_disk=True):
    """Play journal events after the snapshot. Returns (events_played, shares_taken_back)."""
    with closing(sqlite3.connect(into / DB)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.executescript(SCHEMA)  # the copy may be from before there were attachments
        # What the copy had not yet written down stays to be written, unless the journal has it: dropped, an older copy could bring it back.
        db.executemany("DELETE FROM file_events WHERE uid=?", [(e["uid"],) for e in read.events])
        db.commit()
        after = read.events[level["n"]:]
        replay(db, after)
        replay(db, db.execute("SELECT * FROM file_events ORDER BY id").fetchall())  # it comes after them in the journal
        forgotten = 0
        if forget_shares:
            now = int(time.time())
            for r in db.execute("SELECT DISTINCT f.id,f.stored,g.who FROM file_grants g JOIN files f ON f.id=g.file WHERE g.revoked_at IS NULL").fetchall():
                db.execute("UPDATE file_grants SET revoked_at=? WHERE file=? AND who=?", (now, r["id"], r["who"]))
                note(db, now, "revoke", r["stored"], r["who"])
                forgotten += 1
        for r in db.execute("SELECT stored,file FROM file_removals").fetchall():
            if remove_disk and (into / "files").exists():
                remove_file(into / "files", r["stored"])
            db.execute("DELETE FROM file_removals WHERE stored=?", (r["stored"],))
            db.execute("INSERT INTO file_log(at,file,action,who) VALUES(?,?,'원본 삭제','user')", (int(time.time()), r["file"]))
        db.execute(
            "INSERT INTO file_journal(one,ident,n,mac) VALUES(1,?,?,?) ON CONFLICT(one) DO UPDATE SET ident=excluded.ident,n=excluded.n,"
            "mac=excluded.mac",
            (read.ident, *read.head),
        )
        db.commit()
        db.execute("VACUUM")
        db.execute("PRAGMA journal_mode=DELETE")
    return len(after), forgotten


def restore(
    repo,
    into,
    identity=None,
    *,
    identity_text=None,
    journal=None,
    journal_key=None,
    journal_key_text=None,
    checkpoint=None,
    head_pin=None,
    expect_head=None,
    without_head_pin=False,
    journal_copy=False,
    quarantine_files=False,
    real_recovery=False,
    exercise_journal=None,
    snapshot=None,
    expect=None,
    age=None,
    now=None,
):
    """Restore into a new directory atomically. Restored DB always starts awaiting explicit confirmation.

    The journal given is only read. An exercise (the default) may later write to the copy made at exercise_journal and to nothing else.
    """
    os.umask(0o077)
    repo, into = Path(repo), Path(into)
    if bool(identity) == bool(identity_text):
        raise Failed("specify exactly one of identity path or stdin identity")
    if bool(journal) == bool(journal_copy):
        raise Failed("say where the journal comes from: --journal DIR, or --journal-copy --quarantine-files when only REPO's copy is left")
    if journal_copy and not quarantine_files:
        raise Failed(
            "--journal-copy cannot verify deletions or revocations made after the backup and may revive deleted files; "
            "ordinary restore fails closed. Pass --quarantine-files to restore records while quarantining all attached files "
            "until a trusted current journal/checkpoint is verified; releasing unverified files requires separate explicit "
            "user disaster-recovery permission and is not automated"
        )
    if journal_copy and not (journal_key or journal_key_text):
        raise Failed("--journal-copy needs --journal-key: the key is not in the repository")
    if not journal_copy and not (checkpoint or expect):
        raise Failed("ordinary restore requires an independent signed checkpoint (--checkpoint) or explicit expected head (--expect N:MAC)")
    if without_head_pin and not (journal_copy and quarantine_files):
        raise Failed("--without-head-pin is only for --journal-copy --quarantine-files")
    if exercise_journal and (real_recovery or journal_copy):
        raise Failed("--exercise-journal goes with an ordinary restore that is an exercise; after --journal-copy give it to verify-journal")
    if into.exists() or into.is_symlink():
        raise Failed("the target exists already; a restore only makes a new directory")
    if not (head_pin or expect_head or without_head_pin):
        raise Failed("a restore " + NO_TRUST)
    if exercise_journal:
        exercise_journal = _new_exercise(exercise_journal, into, journal, checkpoint, repo)
    if journal:
        _must_be_outside(journal, into, "journal", "restore directory")
    if checkpoint:
        _must_be_outside(checkpoint, into, "checkpoint", "restore directory")
        _must_be_outside(checkpoint, repo, "checkpoint", "backup repository")
    if head_pin:
        _must_be_outside(head_pin, into, "head pin", "restore directory")
    age_path = resolve_age_bin(age)
    kept = _journal_instance(journal or repo, journal_key, checkpoint=checkpoint, journal_key_text=journal_key_text)
    if not journal_copy:
        _in_use(kept)
    part = copied = None
    try:
        with _trap_signals():
            found = _snapshots(repo)
            if not found:
                raise Failed("there is no snapshot in the repository")
            events = _open(repo / "journal.age", identity, age_path, identity_text=identity_text) if journal_copy else kept.raw()
            read = kept.read(events)
            if checkpoint:
                kept.verify_checkpoint(read, checkpoint)
            for other in found:  # the newest point any snapshot saw has to be reached
                index = _index(kept, other)
                if index["head"]["ident"] != read.ident or not read.holds(index["head"]["n"], index["head"]["mac"]):
                    raise Failed("the journal is older than a snapshot in the repository, or another's")
            trust = _trust(kept, head_pin, expect_head)
            if trust:
                _reaches_trust(read, trust)
            chosen, said = _choose(found, snapshot, _repo_head(kept, repo, read), trust)
            mark = secrets.token_hex(16) if exercise_journal else ""
            if expect:
                n, _, mac = str(expect).partition(":")
                if not n.isdigit() or not read.holds(int(n), mac):
                    raise Failed("the journal does not reach the expected point")
            manifest = _checked(kept, "manifest", _open(chosen / "manifest.age", identity, age_path, identity_text=identity_text))
            level, size = manifest["level"], manifest["db"]["size"]
            if manifest["v"] != 1 or manifest["name"] != chosen.name or level["ident"] != read.ident or not read.holds(level["n"], level["mac"]):
                raise Failed("the journal does not go with that snapshot")
            if type(size) is not int or not 0 < size <= DB_LIMIT:
                raise Failed("the snapshot names an impossible database")
            part = Path(tempfile.mkdtemp(dir=into.parent, prefix=f".{into.name}.partial-"))
            os.chmod(part, 0o700)
            whole = gzip.decompress(_open(chosen / "db.age", identity, age_path, identity_text=identity_text))
            if len(whole) != size or hashlib.sha256(whole).hexdigest() != manifest["db"]["sha256"]:
                raise Failed("the database in the snapshot is not what its manifest says")
            _write(part / DB, whole)
            (part / "files").mkdir(mode=0o700)
            if not quarantine_files:
                total = 0
                for f in manifest["files"]:
                    stored, fsize, name = f["stored"], f["size"], f["object"]
                    total += fsize if type(fsize) is int else TOTAL + 1
                    if not STORED.fullmatch(stored) or not OBJECT.fullmatch(name) or not name.startswith(stored + ".") or not 0 < fsize <= ONE or total > TOTAL:
                        raise Failed("the snapshot names an impossible file")
                    original = _open(repo / "objects" / name, identity, age_path, identity_text=identity_text)
                    if len(original) != fsize or hashlib.sha256(original).hexdigest() != f["sha256"]:
                        raise Failed("a file in the repository is not what the snapshot says")
                    folder = part / "files" / "objects" / stored[:2]
                    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                    _write(folder / stored, original)
                _prove(part, expect_files=True)
            played, forgotten = _bring_up(part, read, level, forget_shares=quarantine_files, remove_disk=not quarantine_files)
            recovery.prepare_restore(
                part / DB,
                snapshot=chosen.name,
                journal_ident=read.ident,
                journal_n=read.head[0],
                journal_mac=read.head[1],
                files_quarantined=quarantine_files,
                quarantine_reason=("unverified_journal_copy" + ("" if trust else ", unverified_head")) if quarantine_files else "",
                real_recovery=real_recovery,
                exercise_id=mark,
                now=now,
            )
            with closing(sqlite3.connect(part / DB)) as db:
                db.execute("PRAGMA journal_mode=DELETE")
            out = _prove(part, expect_files=not quarantine_files) | {
                "snapshot": chosen.name,
                "snapshot_note": said,
                "explicit_old_snapshot": said.startswith("OLDER"),
                "purpose": "recovery" if real_recovery else "exercise",
                "known_until": f"the backup {trust['snapshot']} as kept outside; what the server alone knew after it is not proved" if trust else "not checked against anything outside",
                "events_played": played,
                "shares_taken_back": forgotten,
                "files_quarantined": bool(quarantine_files),
                "confirmation": "awaiting confirmation",
            }
            # Journal and checkpoint stay OUTSIDE the restored directory; only the OAuth generation renewal marker lives in `into`.
            _write(part / "restored", b"")
            for folder in sorted((p for p in part.rglob("*") if p.is_dir()), reverse=True):
                _sync(folder)
            _sync(part)
            if mark:
                copied = exercise_journal
                out["exercise_journal"] = _copied_paths(kept.copy_for_exercise(read, events, exercise_journal, mark))
            os.rename(part, into)
            copied = None
            _sync(into.parent)
            return out
    except InterruptedBackup:
        raise
    except Broken as e:
        raise Failed(f"{e}; nothing was restored") from None
    except Failed:
        raise
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, EOFError) as e:
        raise Failed(f"the copy cannot be restored: changed, cut or missing ({type(e).__name__})") from None
    finally:
        if part and part.exists():
            _remove_tree_safe(part)
        if copied and copied.exists():
            _remove_tree_safe(copied)


def _new_exercise(folder, data, journal, checkpoint, repo):
    """Where an exercise's own journal goes: a new folder apart from the restored records, the backups and everything in use."""
    folder = Path(folder)
    if folder.exists() or folder.is_symlink():
        raise Failed("the exercise journal folder exists already; an exercise only makes a new one")
    _must_be_outside(folder, data, "exercise journal", "restore directory")
    _must_be_outside(folder, journal, "exercise journal", "journal in use")
    if checkpoint:
        _must_be_outside(folder, checkpoint, "exercise journal", "checkpoint in use")
    if repo:
        _must_be_outside(folder, repo, "exercise journal", "backup repository")
    return folder


def _copied_paths(copy):
    return {"file-journal": str(copy.folder), "file-checkpoint": str(copy.checkpoint_at)}


def _tally(events):
    """({(file, reader, registration)} that may read, {file} deleted) after these events."""
    may, gone = set(), set()
    for e in events:
        if e["kind"] == "grant":
            may.add((e["stored"], e["who"], e["registration"]))
        else:
            may = {g for g in may if g[0] != e["stored"] or e["kind"] == "revoke" and g[1] != e["who"]}
            if e["kind"] == "delete":
                gone.add(e["stored"])
    return may, gone


def _level_records(db, read):
    """In db (a copy in memory, or the records inside the caller's transaction): play what the journal has and the records lack.
    Returns (played, noted here, of those not in the journal yet, attached files left)."""
    level = _level(db)
    if level and (level["ident"] != read.ident or not read.holds(level["n"], level["mac"])):
        raise Failed("the journal is older than this database, or another's")
    pending = [dict(r) for r in db.execute("SELECT * FROM file_events ORDER BY id")]
    for p in pending:
        if p["kind"] not in ("grant", "revoke", "delete") or not STORED.fullmatch(p["stored"]):
            raise Failed("pending file event is malformed")
    mine, known = {p["uid"] for p in pending}, {e["uid"] for e in read.events}
    foreign = [e for e in read.events[level["n"] if level else 0:] if e["uid"] not in mine]
    replay(db, foreign)
    replay(db, pending)  # after them in the journal, and so here
    return foreign, pending, [p for p in pending if p["uid"] not in known], _attached(db)


def _plan(state, read, foreign, fresh, left):
    """What verifying would do, counted, and a mark that stands for exactly this."""
    may, gone = _tally(read.events)
    may_then, gone_then = _tally([*read.events, *fresh])
    exact = [state["restored_at"], state["epoch"], state["snapshot"], read.ident, *read.head,
             [e["uid"] for e in foreign], [p["uid"] for p in fresh], sorted(r[0] for r in left)]
    return {
        "plan": hashlib.sha256(json.dumps(exact).encode()).hexdigest(),
        "journal_events": read.head[0],
        "events_to_play_here": len(foreign),
        "events_to_write_to_journal": len(fresh),
        "journal_shares_to_end": len(may - may_then),
        "journal_files_to_delete": len(gone_then - gone),
        "files_left": len(left),
    }


def _seen(path):
    """What changes when a file does, without reading it."""
    s = os.stat(path, follow_symlinks=False)
    return s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _as_uploaded(path, size, sha):
    return path.is_file() and not path.is_symlink() and path.stat().st_size == size and _sha256_file(path) == sha


def verify_journal(
    data,
    journal,
    checkpoint,
    *,
    journal_key=None,
    journal_key_text=None,
    head_pin=None,
    expect_head=None,
    repo=None,
    identity=None,
    identity_text=None,
    expect=None,
    exercise_journal=None,
    real_recovery=False,
    plan=None,
    age=None,
):
    """Lift file quarantine after checking a current journal, its checkpoint and a point kept outside the server.

    By itself it writes nothing and says what would happen. With exercise_journal it does it with a new copy of the journal; the one given is
    only read. Only with real_recovery, records restored for that, and the plan it said before, does it write to the journal given: what was
    deleted or taken back here (the quarantine takes back every share) then holds for whoever uses that journal.

    Lock order is journal, then SQLite, in place on DATA's database, so concurrent confirm/writes are serialized and never lost; what is noted
    here reaches the journal and checkpoint before the note goes.
    """
    os.umask(0o077)
    data = Path(data)
    if real_recovery and exercise_journal:
        raise Failed("a real recovery and an exercise are not the same: give one")
    if plan and not real_recovery:
        raise Failed("--plan goes with --real-recovery")
    if not (data / DB).is_file():
        raise Failed("restored database does not exist")
    _must_be_outside(journal, data, "journal", "data directory")
    _must_be_outside(checkpoint, data, "checkpoint", "data directory")
    if repo:
        _must_be_outside(checkpoint, repo, "checkpoint", "backup repository")
    if not (head_pin or expect_head):
        raise Failed("verify-journal " + NO_TRUST)
    if exercise_journal:
        exercise_journal = _new_exercise(exercise_journal, data, journal, checkpoint, repo)
    kept = _journal_instance(journal, journal_key, checkpoint=checkpoint, journal_key_text=journal_key_text)
    _in_use(kept)
    if not kept.exists():
        raise Failed("there is no journal; keep files quarantined until the journal is recovered")

    def sound(read):
        _reaches_trust(read, trust)
        if expect:
            n, _, mac = str(expect).partition(":")
            if not n.isdigit() or not read.holds(int(n), mac):
                raise Failed("the journal does not reach the expected point")

    copied = None
    try:
        with _trap_signals():
            # First without any lock, and without writing anywhere: everything that can be refused, and what would be done.
            trust = _trust(kept, head_pin, expect_head)
            reached = kept.read_checkpoint()  # before the journal: that only grows
            events = kept.raw()
            read = kept.read(events)
            if reached["ident"] != read.ident or not read.holds(reached["n"], reached["mac"]):
                raise Failed("the journal is older than its independent checkpoint, or another's")
            sound(read)
            if repo:
                found = _snapshots(Path(repo))
                for other in found:
                    index = _index(kept, other)
                    if index["head"]["ident"] != read.ident or not read.holds(index["head"]["n"], index["head"]["mac"]):
                        raise Failed("the journal is older than a snapshot in the repository, or another's")
                _repo_head(kept, Path(repo), read)
            with closing(sqlite3.connect(":memory:")) as copy:
                with _live(data) as source:
                    source.backup(copy)
                copy.row_factory = sqlite3.Row
                recovery.ensure_schema(copy)
                state = copy.execute("SELECT * FROM recovery_state WHERE id=1").fetchone()
                if not state:
                    raise Failed("no restoration recorded")
                foreign, _, fresh, left = _level_records(copy, read)
                left = [tuple(r) for r in left]
                state = dict(state)
            said = _plan(state, read, foreign, fresh, left)
            where = lambda stored: data / "files" / "objects" / stored[:2] / stored
            if not real_recovery and not exercise_journal:
                said["files_to_unpack"] = sum(not where(r[0]).is_file() for r in left)
                nxt = "--real-recovery --plan PLAN" if state["purpose"] == "recovery" else "--exercise-journal NEW_DIR"
                return said | {"applied": False, "purpose": state["purpose"], "files_quarantined": bool(state["files_quarantined"]),
                               "next": f"nothing was written; to do it: {nxt}"}
            if real_recovery:
                if state["purpose"] != "recovery":
                    raise Failed("these records were restored as an exercise and never write to a journal in use; restore with --real-recovery for a real recovery")
                if not plan:
                    raise Failed("run once without --real-recovery, read what it says, and give its plan with --plan")
                if plan != said["plan"]:
                    raise Failed("something changed since that plan; nothing was written. Run again without --real-recovery and read the new one")
            elif state["purpose"] == "recovery":
                raise Failed("these records were restored for a real recovery; make an exercise with a restore of its own")

            with _private_stage(data.parent, f".{data.name}.verify-") as stage:
                # Reading and decrypting originals takes long, so it is done before anything is locked.
                whole, staged, total, manifest = {}, {}, 0, None
                for stored, size, sha in left:
                    if where(stored).exists() or where(stored).is_symlink():
                        before = _seen(where(stored))
                        if not _as_uploaded(where(stored), size, sha):
                            raise Failed("an existing file on disk does not match the database")
                        whole[stored] = before
                        continue
                    if manifest is None:
                        if not repo or not (identity or identity_text):
                            raise Failed("surviving attached files need --repo and --identity to unpack after journal verification")
                        age_path = resolve_age_bin(age)
                        chosen = Path(repo) / "snapshots" / state["snapshot"]
                        if not SNAPSHOT.fullmatch(state["snapshot"]) or not chosen.is_dir():
                            raise Failed("original snapshot is missing from repository")
                        manifest = {f["stored"]: f for f in _checked(
                            kept, "manifest", _open(chosen / "manifest.age", identity, age_path, identity_text=identity_text))["files"]}
                    total += size if type(size) is int else TOTAL + 1
                    entry = manifest.get(stored)
                    if not entry or not STORED.fullmatch(stored) or not OBJECT.fullmatch(entry["object"]) or not entry["object"].startswith(stored + "."):
                        raise Failed("snapshot manifest does not match surviving file")
                    if entry["size"] != size or entry["sha256"] != sha or not 0 < size <= ONE or total > TOTAL:
                        raise Failed("snapshot manifest size or hash mismatch")
                    original = _open(Path(repo) / "objects" / entry["object"], identity, age_path, identity_text=identity_text)
                    if len(original) != size or hashlib.sha256(original).hexdigest() != sha:
                        raise Failed("a file in the repository is not what the snapshot says")
                    _write(stage / stored, original)
                    staged[stored] = (size, sha)

                target = kept
                if exercise_journal:
                    mark, copied = secrets.token_hex(16), exercise_journal
                    target = kept.copy_for_exercise(read, events, exercise_journal, mark)
                with target.locked():
                    read = target.read()
                    target.verify_checkpoint(read)
                    sound(read)
                    with closing(sqlite3.connect(data / DB, timeout=30, isolation_level=None)) as db:
                        db.row_factory = sqlite3.Row
                        db.execute("PRAGMA foreign_keys=ON")
                        db.execute("PRAGMA secure_delete=ON")
                        recovery.ensure_schema(db)
                        db.execute("BEGIN IMMEDIATE")
                        try:
                            foreign, pending, fresh, left = _level_records(db, read)
                            state = db.execute("SELECT * FROM recovery_state WHERE id=1").fetchone()
                            if _plan(state, read, foreign, fresh, left)["plan"] != said["plan"]:
                                raise Failed("something changed meanwhile; nothing was written to the journal. Run it again")
                            folders = set()
                            for stored, size, sha in left:
                                path = where(stored)
                                if path.exists() or path.is_symlink():
                                    if whole.get(stored) != _seen(path) and not _as_uploaded(path, size, sha):
                                        raise Failed("an existing file on disk does not match the database")
                                    continue
                                if staged.get(stored) != (size, sha):
                                    raise Failed("a surviving attached file is missing and was not staged from repository")
                                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                                os.replace(stage / stored, path)
                                folders.add(path.parent)
                            for folder in folders:
                                _sync(folder)
                            for r in db.execute("SELECT stored,file FROM file_removals").fetchall():
                                if (data / "files").exists():
                                    remove_file(data / "files", r["stored"])
                                db.execute("DELETE FROM file_removals WHERE stored=?", (r["stored"],))
                                db.execute("INSERT INTO file_log(at,file,action,who) VALUES(?,?,'원본 삭제','user')", (int(time.time()), r["file"]))
                            # In the journal and its checkpoint before the note of it goes here.
                            if fresh:
                                target.append(read, fresh)
                            else:
                                target.write_checkpoint(read)
                            if pending:
                                db.execute("DELETE FROM file_events WHERE id<=?", (pending[-1]["id"],))
                            db.execute(
                                "INSERT INTO file_journal(one,ident,n,mac) VALUES(1,?,?,?) ON CONFLICT(one) DO UPDATE SET ident=excluded.ident,"
                                "n=excluded.n,mac=excluded.mac",
                                (read.ident, *read.head),
                            )
                            if exercise_journal:
                                recovery.bind_exercise(db, mark)
                            recovery.clear_file_quarantine(db, journal_ident=read.ident, journal_n=read.head[0], journal_mac=read.head[1])
                            db.execute("COMMIT")
                        except BaseException:
                            if db.in_transaction:
                                db.execute("ROLLBACK")
                            raise
                copied = None
            # Every file was checked before the change held. Nothing is checked after it: the records are in use again and may have moved on.
            return said | {
                "applied": True,
                "purpose": "exercise" if exercise_journal else "recovery",
                "files": len(left),
                "bytes": sum(r[1] for r in left),
                "events_played": len(foreign),
                "events_persisted": len(fresh),
                "files_quarantined": False,
                "head": f"{read.head[0]}:{read.head[1]}",
            } | ({"exercise_journal": _copied_paths(target)} if exercise_journal else {})
    except InterruptedBackup:
        raise
    except Broken as e:
        raise Failed(str(e)) from None
    except Failed:
        raise
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as e:
        raise Failed(f"journal verification failed ({type(e).__name__})") from None
    finally:
        if copied and copied.exists():
            _remove_tree_safe(copied)


def recover_checkpoint(data, journal, checkpoint, *, journal_key=None, journal_key_text=None, head_pin=None, expect_head=None, apply=False):
    """Sign a checkpoint again for a journal that lost it, only where these records and a point kept outside the server both find it whole.
    Without apply only says. What the journal may have lost after both points cannot be seen, and is said so."""
    os.umask(0o077)
    data = Path(data)
    if not (data / DB).is_file():
        raise Failed("no database in the data directory")
    _must_be_outside(journal, data, "journal", "data directory")
    _must_be_outside(checkpoint, data, "checkpoint", "data directory")
    if not (head_pin or expect_head):
        raise Failed("recover-checkpoint " + NO_TRUST)
    kept = _journal_instance(journal, journal_key, checkpoint=checkpoint, journal_key_text=journal_key_text)
    _in_use(kept)
    if not kept.exists():
        raise Failed("there is no journal; a checkpoint cannot stand for a lost one")

    def look():
        if kept.checkpoint_at.exists() or kept.checkpoint_at.is_symlink():
            raise Failed("there is a checkpoint; one that does not go with the journal is a finding, not something to replace")
        read = kept.read()
        _reaches_trust(read, trust)
        with _live(data) as db:
            if recovery.exercise_mark(db) is not None:
                raise Failed("these records are a restore exercise")
            level = _level(db)
        if level and (level["ident"] != read.ident or not read.holds(level["n"], level["mac"])):
            raise Failed("the journal is older than this database, or another's")
        return read, level["n"] if level else 0

    try:
        trust = _trust(kept, head_pin, expect_head)
        if apply:
            with kept.locked():
                read, level = look()
                kept.write_checkpoint(read)
        else:
            read, level = look()
        return {"applied": bool(apply), "journal_events": read.head[0], "proved_by_outside": trust["n"], "proved_by_records": level,
                "not_proved": "whether the journal held more after the later of the two"}
    except Broken as e:
        raise Failed(str(e)) from None
    except (OSError, sqlite3.Error) as e:
        raise Failed(f"the checkpoint could not be recovered ({type(e).__name__})") from None


def prune(repo, journal, journal_key=None, checkpoint=None, keep_days=KEEP_DAYS, apply=False, now=None, journal_key_text=None):
    """Drop snapshots older than keep_days, never the newest, and then the originals no snapshot that stays names. Without apply only says."""
    repo = Path(repo)
    kept = _journal_instance(journal, journal_key, checkpoint=checkpoint, journal_key_text=journal_key_text)
    if type(keep_days) is not int or keep_days < 1:
        raise Failed("keep at least a day")
    cut = (int(time.time()) if now is None else now) - keep_days * 86400
    try:
        with _locked(repo):
            if checkpoint:
                kept.verify_checkpoint(kept.read(), checkpoint)
            listed = [(p, _index(kept, p)) for p in _snapshots(repo)]
            if not listed:
                raise Failed("there is no snapshot; nothing is removed")
            stay = [(p, i) for p, i in listed if i["made_at"] >= cut or p == listed[-1][0]]
            used = {name for _, i in stay for name in i["objects"]}
            old = [p for p, i in listed if (p, i) not in stay]
            loose = [p for p in (repo / "objects").iterdir() if p.name not in used]
            out = {
                "snapshots_kept": len(stay),
                "snapshots_removed": len(old),
                "originals_removed": len(loose),
                "bytes": sum(p.stat().st_size for p in loose),
                "applied": bool(apply),
            }
            if apply:
                for p in old:
                    shutil.rmtree(p)
                _sync(repo / "snapshots")  # the lists go first: an original is never gone while a list names it
                for p in loose:
                    p.unlink()
                for p in (repo / "snapshots").glob(".*"):
                    shutil.rmtree(p)
            return out
    except Broken as e:
        raise Failed(f"{e}; nothing is removed") from None
    except OSError as e:
        raise Failed(f"pruning stopped ({type(e).__name__})") from None


def confirm(data, *, now=None, keep_webhooks=False):
    try:
        return recovery.confirm_restore(Path(data) / DB, now=now, keep_webhooks=keep_webhooks)
    except (OSError, sqlite3.Error, ValueError) as e:
        raise Failed(str(e)) from None


def status(data):
    try:
        return recovery.restore_status(Path(data) / DB)
    except (OSError, sqlite3.Error, ValueError) as e:
        raise Failed(str(e)) from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="what", required=True)

    def trust_args(p):
        p.add_argument("--head-pin", help="the signed head the Mac kept at its last pull")
        p.add_argument("--expect-head", help="SNAPSHOT:INDEX_SHA256:N:MAC as a backup or pull printed it")

    p_backup = sub.add_parser("backup")
    p_backup.add_argument("--data", required=True)
    p_backup.add_argument("--repo", required=True)
    rec = p_backup.add_mutually_exclusive_group(required=True)
    rec.add_argument("--recipient")
    rec.add_argument("--recipient-file")
    p_backup.add_argument("--journal")
    p_backup.add_argument("--journal-key")
    p_backup.add_argument("--checkpoint")
    p_backup.add_argument("--age-bin", dest="age")

    p_restore = sub.add_parser("restore")
    p_restore.add_argument("--repo", required=True)
    p_restore.add_argument("--identity", required=True, help="age private key path, or - for hidden stdin")
    p_restore.add_argument("--into", required=True)
    p_restore.add_argument("--journal")
    p_restore.add_argument("--journal-key", help="journal key path, or - for hidden stdin")
    p_restore.add_argument("--checkpoint", help="independent current signed head/checkpoint file outside restore dir")
    trust_args(p_restore)
    p_restore.add_argument("--without-head-pin", action="store_true", help="only with --journal-copy --quarantine-files, when nothing outside is left")
    p_restore.add_argument("--real-recovery", action="store_true", help="these records are to be used from now on (default: an exercise)")
    p_restore.add_argument("--exercise-journal", help="new folder for the exercise's own copy of the journal and checkpoint")
    p_restore.add_argument("--journal-copy", action="store_true")
    p_restore.add_argument("--quarantine-files", action="store_true")
    p_restore.add_argument("--snapshot")
    p_restore.add_argument("--expect")
    p_restore.add_argument("--age-bin", dest="age")

    p_verify = sub.add_parser("verify-journal")
    p_verify.add_argument("--data", required=True)
    p_verify.add_argument("--journal", required=True)
    p_verify.add_argument("--checkpoint", required=True)
    p_verify.add_argument("--journal-key")
    trust_args(p_verify)
    p_verify.add_argument("--exercise-journal", help="new folder for a copy of the journal and checkpoint; the one in use is only read")
    p_verify.add_argument("--real-recovery", action="store_true", help="write to the journal in use, as --plan says")
    p_verify.add_argument("--plan", help="the plan printed by a run without --real-recovery")
    p_verify.add_argument("--repo")
    p_verify.add_argument("--identity")
    p_verify.add_argument("--expect")
    p_verify.add_argument("--age-bin", dest="age")

    p_cp = sub.add_parser("recover-checkpoint")
    p_cp.add_argument("--data", required=True)
    p_cp.add_argument("--journal", required=True)
    p_cp.add_argument("--checkpoint", required=True)
    p_cp.add_argument("--journal-key")
    trust_args(p_cp)
    p_cp.add_argument("--apply", action="store_true")

    p_head = sub.add_parser("head")
    p_head.add_argument("--journal", required=True)
    p_head.add_argument("--journal-key")
    p_head.add_argument("--checkpoint")

    p_prune = sub.add_parser("prune")
    p_prune.add_argument("--repo", required=True)
    p_prune.add_argument("--journal", required=True)
    p_prune.add_argument("--journal-key")
    p_prune.add_argument("--checkpoint")
    p_prune.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    p_prune.add_argument("--apply", action="store_true")

    p_confirm = sub.add_parser("confirm")
    p_confirm.add_argument("--data", required=True)
    p_confirm.add_argument("--keep-webhooks", action="store_true", help="go on with the subscriptions in the copy, even ones ended since")

    p_status = sub.add_parser("status")
    p_status.add_argument("--data", required=True)

    args = vars(parser.parse_args(argv))
    what = args.pop("what")
    try:
        if what == "restore":
            if args["identity"] == "-":
                args["identity"] = None
                args["identity_text"] = read_identity_from_stdin()
            if args.get("journal_key") == "-":
                args["journal_key"] = None
                args["journal_key_text"] = read_journal_key_from_stdin()
            out = restore(**args)
        elif what == "verify-journal":
            if args.get("identity") == "-":
                args["identity"] = None
                args["identity_text"] = read_identity_from_stdin()
            if args.get("journal_key") == "-":
                args["journal_key"] = None
                args["journal_key_text"] = read_journal_key_from_stdin()
            out = verify_journal(**args)
        else:
            out = {"backup": backup, "head": head, "prune": prune, "confirm": confirm, "status": status, "recover-checkpoint": recover_checkpoint}[what](**args)
        print(json.dumps(out, ensure_ascii=False))
    except InterruptedBackup as e:
        print(f"{what} failed: {redact_secrets(e)}", file=sys.stderr)
        return 128 + e.signum
    except Failed as e:
        print(f"{what} failed: {redact_secrets(e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
