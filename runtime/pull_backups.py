"""Mac-side incremental pull: fetch new encrypted objects, snapshots, journal.age, and signed head.json from a remote host over SSH.

Local pull conventions:
- Read-only remote access over existing `ssh` trust (only `ls` and `cat` are ever sent).
- Never deletes any remote or local backup (no `rsync --delete` damage propagation).
- Needs neither the age private key nor the journal key on the Mac during automated pull.
- Verifies AGE_HEADER + SHA-256 of every object, snapshot file, and journal.age before publishing.
- Maintains a monotonic local Mac head-pin outside any restore directory so remote rollback, stale head,
  or journal substitution is refused instead of silently overwriting local state.
"""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time

from backup_files import AGE_HEADER, OBJECT, SNAPSHOT, head_line


REMOTE_DIR_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
LOCK_NAME = ".pull.lock"
EX_TEMPFAIL = 75
EXIT_STALE = 3  # nothing went wrong here, but the newest backup is too old
STALE_HOURS = 30  # a daily backup, and six hours of grace
DEFAULT_OBJECT_LIMIT = 64 << 20
DEFAULT_DB_LIMIT = 512 << 20
META_LIMIT = 4 << 20


class PullError(Exception):
    pass


class Interrupted(BaseException):
    def __init__(self, signum):
        self.signum = signum


class Remote:
    """Read-only access to the remote incremental backup repo via existing ssh trust. Only ls and cat are sent."""

    def __init__(self, ssh, host, remote_dir):
        if not REMOTE_DIR_RE.match(remote_dir) or ".." in remote_dir.split("/"):
            raise PullError("remote directory contains unsupported characters")
        self.base = [str(ssh), "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host]
        self.dir = remote_dir.rstrip("/")

    def _spawn(self, command):
        return subprocess.Popen(
            [*self.base, command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def _subpath(self, rel):
        rel = rel.lstrip("/")
        if rel and (not REMOTE_DIR_RE.match(rel) or ".." in rel.split("/")):
            raise PullError("remote relative path contains unsupported characters")
        return f"{self.dir}/{rel}" if rel else self.dir

    def listing(self, rel=""):
        proc = self._spawn(f"ls -1A -- {shlex.quote(self._subpath(rel))}")
        out, _err = proc.communicate()
        if proc.returncode != 0:
            raise PullError(f"could not list remote path (exit {proc.returncode})")
        return set(out.decode("utf-8", "replace").split("\n")) - {""}

    def stream(self, rel, sink, limit):
        """Feed a remote file to sink(chunk). Raises PullError on truncation, error, or oversize."""
        proc = self._spawn(f"cat -- {shlex.quote(self._subpath(rel))}")
        total = 0
        try:
            for chunk in iter(lambda: proc.stdout.read(65536), b""):
                total += len(chunk)
                if total > limit:
                    raise PullError("remote file exceeds the size limit")
                sink(chunk)
            proc.stdout.close()
            proc.stderr.read()
            if proc.wait() != 0:
                raise PullError(f"transfer ended early (exit {proc.returncode})")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        return total

    def read_bytes(self, rel, limit=META_LIMIT):
        buf = bytearray()
        self.stream(rel, buf.extend, limit)
        return bytes(buf)


def check_private_dir(path, label="destination"):
    try:
        info = os.lstat(path)
    except OSError:
        raise PullError(f"{label} directory does not exist") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PullError(f"{label} is not a directory owned by the current user")
    if info.st_mode & 0o077:
        raise PullError(f"{label} must not be accessible to group or others (use mode 0700)")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_private(path, data):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _replace_private(path, data):
    part = path.parent / f".{path.name}.{secrets.token_hex(6)}.part"
    try:
        _write_private(part, data)
        os.replace(part, path)
        _sync(path.parent)
    finally:
        part.unlink(missing_ok=True)


def _parse_signed_envelope(raw, label):
    try:
        outer = json.loads(raw)
        body_text = outer["body"]
        mac = outer["mac"]
        if not isinstance(body_text, str) or not isinstance(mac, str) or not HEX64_RE.fullmatch(mac):
            raise ValueError("bad envelope")
        body = json.loads(body_text)
        if not isinstance(body, dict):
            raise ValueError("bad body")
        return body
    except (ValueError, KeyError, TypeError):
        raise PullError(f"remote {label} is malformed") from None


def _validate_head(raw):
    body = _parse_signed_envelope(raw, "head.json")
    snap = body.get("snapshot", "")
    head = body.get("head")
    if (
        body.get("v") != 1
        or not isinstance(snap, str)
        or not SNAPSHOT.fullmatch(snap)
        or not isinstance(head, dict)
        or not isinstance(head.get("ident"), str)
        or not head["ident"]
        or type(head.get("n")) is not int
        or head["n"] < 0
        or not isinstance(head.get("mac"), str)
        or not HEX64_RE.fullmatch(head["mac"])
        or not HEX64_RE.fullmatch(str(body.get("index_sha256", "")))
        or not HEX64_RE.fullmatch(str(body.get("journal_age_sha256", "")))
    ):
        raise PullError("remote head.json is malformed")
    return body


def _validate_index(raw, snap_name):
    body = _parse_signed_envelope(raw, f"snapshots/{snap_name}/index")
    head = body.get("head")
    objects = body.get("objects")
    files_sha = body.get("files_sha256")
    if (
        body.get("name") != snap_name
        or not isinstance(head, dict)
        or not isinstance(head.get("ident"), str)
        or type(head.get("n")) is not int
        or not isinstance(objects, list)
        or not all(isinstance(o, str) and OBJECT.fullmatch(o) for o in objects)
        or not isinstance(files_sha, dict)
        or not HEX64_RE.fullmatch(str(files_sha.get("db.age", "")))
        or not HEX64_RE.fullmatch(str(files_sha.get("manifest.age", "")))
    ):
        raise PullError(f"remote index for {snap_name} is malformed or missing file hashes")
    return body


def _check_monotonic_head(pin_path, remote_body):
    if not (pin_path.exists() or pin_path.is_symlink()):
        return
    if pin_path.is_symlink():
        raise PullError("local head pin must not be a symlink")
    pinned = _validate_head(pin_path.read_bytes())
    r_head, p_head = remote_body["head"], pinned["head"]
    if r_head["ident"] != p_head["ident"]:
        raise PullError("remote journal identity changed (refusing foreign/reset history)")
    r_seq, p_seq = int(remote_body["snapshot"][:8]), int(pinned["snapshot"][:8])
    if r_seq < p_seq:
        raise PullError("remote snapshot sequence rolled back")
    if r_head["n"] < p_head["n"]:
        raise PullError("remote journal head rolled back")
    if r_head["n"] == p_head["n"] and r_head["mac"] != p_head["mac"]:
        raise PullError("remote journal head diverged at the same sequence number")


def _receive_age(remote, rel, dest_part, expected_sha, limit):
    dest_part.unlink(missing_ok=True)
    digest = hashlib.sha256()
    first = bytearray()
    fd = os.open(dest_part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            def sink(chunk):
                if len(first) < len(AGE_HEADER):
                    first.extend(chunk[: len(AGE_HEADER) - len(first)])
                digest.update(chunk)
                handle.write(chunk)

            remote.stream(rel, sink, limit)
            handle.flush()
            os.fsync(handle.fileno())
        if bytes(first) != AGE_HEADER:
            raise PullError(f"{rel} is not an age file")
        if digest.hexdigest() != expected_sha:
            raise PullError(f"checksum mismatch after transfer of {rel}")
    except BaseException:
        dest_part.unlink(missing_ok=True)
        raise


def _publish_new_file(part, final):
    try:
        os.link(part, final)
    except FileExistsError:
        raise PullError(f"destination file already appeared: {final.name}") from None
    finally:
        part.unlink(missing_ok=True)


def _ensure_object(remote, dest_objects, obj_name, limit):
    expected = obj_name.split(".")[1]
    final = dest_objects / obj_name
    if final.exists() or final.is_symlink():
        if final.is_symlink() or not final.is_file() or sha256_file(final) != expected:
            raise PullError(f"local object {obj_name} is corrupted or invalid; left untouched")
        return False
    part = dest_objects / f".{obj_name}.{secrets.token_hex(4)}.part"
    _receive_age(remote, f"objects/{obj_name}", part, expected, limit)
    _publish_new_file(part, final)
    _sync(dest_objects)
    return True


def default_head_pin(dest):
    resolved = Path(dest).resolve(strict=False)
    return resolved.parent / f".{resolved.name}-head-pin.json"


def age_hours(head_body, now=None):
    """Hours since the backup a head names was made, or None when it does not say. A time in the future counts as unknown, not as fresh."""
    made = head_body.get("made_at")
    hours = ((time.time() if now is None else now) - made) / 3600 if type(made) is int else None
    return None if hours is None or hours < -1 else round(max(hours, 0), 1)


def freshness(head_body, limit=STALE_HOURS, now=None):
    hours = age_hours(head_body, now)
    return {"head": head_body["snapshot"], "backup_age_hours": hours, "stale": hours is None or hours > limit}


def check(pin_path, limit=STALE_HOURS, now=None):
    """Without the server: how old the newest backup this Mac ever received is. Catches a dead server and a dead pull alike."""
    pin_path = Path(pin_path)
    if pin_path.is_symlink() or not pin_path.is_file():
        raise PullError("there is no local head pin: nothing was ever received")
    return freshness(_validate_head(pin_path.read_bytes()), limit, now)


def pull(
    remote,
    dest,
    *,
    head_pin=None,
    object_limit=DEFAULT_OBJECT_LIMIT,
    db_limit=DEFAULT_DB_LIMIT,
):
    os.umask(0o077)
    dest = Path(dest)
    check_private_dir(dest, "destination")
    pin_path = Path(head_pin) if head_pin else default_head_pin(dest)
    if pin_path.parent.exists():
        check_private_dir(pin_path.parent, "head-pin parent")
    else:
        pin_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for sub in ("objects", "snapshots"):
        (dest / sub).mkdir(mode=0o700, exist_ok=True)

    lock = os.open(dest / LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("another pull is active") from None

        head_raw = remote.read_bytes("head.json", META_LIMIT)
        head_body = _validate_head(head_raw)
        _check_monotonic_head(pin_path, head_body)

        remote_snaps = sorted(n for n in remote.listing("snapshots") if SNAPSHOT.fullmatch(n))
        if head_body["snapshot"] not in remote_snaps:
            raise PullError("remote head.json names a snapshot missing from remote snapshots/")

        result = {"snapshots_fetched": [], "snapshots_present": [], "objects_fetched": 0, "head": head_body["snapshot"], "errors": [],
                  "expect_head": head_line(head_body)}
        for snap in remote_snaps:
            local_snap = dest / "snapshots" / snap
            try:
                index_raw = remote.read_bytes(f"snapshots/{snap}/index", META_LIMIT)
                index_body = _validate_index(index_raw, snap)
                if index_body["head"]["ident"] != head_body["head"]["ident"]:
                    raise PullError("snapshot journal identity does not match remote head")
                if local_snap.exists() or local_snap.is_symlink():
                    if local_snap.is_symlink() or not local_snap.is_dir():
                        raise PullError("local snapshot path is not a directory")
                    local_idx = local_snap / "index"
                    if not local_idx.is_file() or hashlib.sha256(local_idx.read_bytes()).hexdigest() != hashlib.sha256(index_raw).hexdigest():
                        raise PullError("existing local snapshot index differs from remote; left untouched")
                    for obj in index_body["objects"]:
                        if _ensure_object(remote, dest / "objects", obj, object_limit):
                            result["objects_fetched"] += 1
                    result["snapshots_present"].append(snap)
                    continue

                for obj in index_body["objects"]:
                    if _ensure_object(remote, dest / "objects", obj, object_limit):
                        result["objects_fetched"] += 1

                stage = dest / "snapshots" / f".{snap}.{secrets.token_hex(4)}.part"
                stage.mkdir(mode=0o700)
                try:
                    _receive_age(remote, f"snapshots/{snap}/db.age", stage / "db.age", index_body["files_sha256"]["db.age"], db_limit)
                    _receive_age(remote, f"snapshots/{snap}/manifest.age", stage / "manifest.age", index_body["files_sha256"]["manifest.age"], META_LIMIT)
                    _write_private(stage / "index", index_raw)
                    _sync(stage)
                    os.rename(stage, local_snap)
                    _sync(dest / "snapshots")
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
                result["snapshots_fetched"].append(snap)
            except PullError as exc:
                result["errors"].append(f"{snap}: {exc}")

        # Only advance local journal.age, head.json, and head pin if head snapshot is completely verified locally.
        head_snap_index = dest / "snapshots" / head_body["snapshot"] / "index"
        if not head_snap_index.is_file() or sha256_file(head_snap_index) != head_body["index_sha256"]:
            raise PullError("latest snapshot index verification failed; local head pin not advanced")

        j_part = dest / f".journal.age.{secrets.token_hex(4)}.part"
        try:
            _receive_age(remote, "journal.age", j_part, head_body["journal_age_sha256"], db_limit)
            os.replace(j_part, dest / "journal.age")
            _sync(dest)
        finally:
            j_part.unlink(missing_ok=True)

        _replace_private(dest / "head.json", head_raw)
        _replace_private(pin_path, head_raw)
        return result
    finally:
        os.close(lock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--host", default=os.getenv("GALPI_BACKUP_HOST"), help="existing SSH alias")
    parser.add_argument("--remote-dir", help="incremental repo path relative to remote home")
    parser.add_argument("--dest", type=Path, required=True, help="existing 0700 mirror directory on this Mac")
    parser.add_argument("--head-pin", type=Path, help="independent local monotonic head pin file")
    parser.add_argument("--ssh", type=Path, default=Path("/usr/bin/ssh"))
    parser.add_argument("--max-age-hours", type=float, default=STALE_HOURS, help=f"exit {EXIT_STALE} when the newest backup is older (default: {STALE_HOURS})")
    parser.add_argument("--check-only", action="store_true", help="only look at the local head pin's age; no connection")
    args = parser.parse_args(argv)
    if not args.check_only and (not args.host or args.host.startswith("-")):
        parser.error("--host or GALPI_BACKUP_HOST is required")
    if not args.check_only and not args.remote_dir:
        parser.error("--remote-dir is required")

    def handler(signum, _frame):
        raise Interrupted(signum)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, handler)
    try:
        if args.check_only:
            result = {"errors": []} | check(args.head_pin or default_head_pin(args.dest), args.max_age_hours)
        else:
            result = pull(Remote(args.ssh, args.host, args.remote_dir), args.dest, head_pin=args.head_pin)
            result |= check(args.head_pin or default_head_pin(args.dest), args.max_age_hours)
    except Interrupted as exc:
        print(f"pull_backups: interrupted by signal {exc.signum}", file=sys.stderr)
        return 128 + exc.signum
    except BlockingIOError as exc:
        print(f"pull_backups: {exc}", file=sys.stderr)
        return EX_TEMPFAIL
    except (PullError, OSError) as exc:
        print(f"pull_backups: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    if result["stale"]:
        print(f"pull_backups: STALE: the newest backup is {result['backup_age_hours']} hours old (limit {args.max_age_hours:g})", file=sys.stderr)
    return 1 if result["errors"] else EXIT_STALE if result["stale"] else 0


if __name__ == "__main__":
    sys.exit(main())
