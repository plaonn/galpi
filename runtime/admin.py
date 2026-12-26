"""Register assistants and set the web page password. Standard library only, so it starts at once on the small host."""

import argparse
from contextlib import contextmanager
import fcntl
from getpass import getpass
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import time

from settings import CLIENT
from grants import Denied, Grants, load_settings


class Tokens:
    """`name:sha256(token)` per line in a 0600 file, re-read on every use so a change needs no restart."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if self.path.stat().st_mode & 0o077:
            raise RuntimeError("token file must be mode 0600")
        pairs = [line.strip().rsplit(":", 1) for line in self.path.read_text().splitlines() if line.strip()]
        if any(len(p) != 2 or not p[0] or not re.fullmatch(r"[0-9a-f]{64}", p[1]) for p in pairs):
            raise RuntimeError("token file has a malformed line")
        names = dict(pairs)
        if len(names) != len(pairs) or len(set(names.values())) != len(pairs):
            raise RuntimeError("token file has a duplicate name or token")
        return names

    def names(self):
        return set(self.load())

    def who(self, token):
        digest, found = hashlib.sha256(token).hexdigest(), None
        for name, expected in self.load().items():
            if hmac.compare_digest(digest, expected):
                found = name
        return found

    @contextmanager
    def locked(self):
        """One command at a time changes the file, from reading it to putting it back. The lock is on the folder, so no file is added.
        Taken before any lock of oauth.sqlite3, never after."""
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def issue(self, name):
        if not re.fullmatch(r"[\w .-]{1,40}", name) or name in ("system", "user"):
            raise SystemExit("name: 1-40 letters, digits, space, period or hyphen")
        with self.locked():
            if name in connected(self.path.parent):
                raise SystemExit("this assistant is connected with Google sign-in: revoke it first")
            names = self.load() if self.path.exists() else {}
            token = secrets.token_urlsafe(32)
            names[name] = hashlib.sha256(token.encode()).hexdigest()
            write_private(self.path, "".join(f"{n}:{d}\n" for n, d in names.items()))
        return token


def connected(data):
    """Assistants connected through OAuth (grants.py)."""
    path = data / "oauth.sqlite3"
    return set(Grants(path).connections()) if path.exists() else set()


def write_private(path, text):
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".new", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def mobile_target(data, name):
    """Exact (client_id, aud) for the currently configured preissued Mobile assistant, or Denied."""
    try:
        settings = load_settings(data)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        raise Denied("oauth.json is missing or invalid")
    if not settings:
        raise Denied("oauth.json is missing")
    entry = settings.get("preissued", {}).get(CLIENT)
    if not entry or entry["assistant"] != name:
        raise Denied("this assistant is not the currently configured preissued Mobile assistant")
    return entry["client_id"], settings["base"] + "/mcp"


def _plain_token_state(tokens, name):
    """Value-free check of whether `name` is currently present in the tokens file: 'kept', 'removed', or 'unclear'."""
    try:
        return "kept" if name in tokens.names() else "removed"
    except (OSError, RuntimeError, ValueError):
        return "unclear"


def refuse_restored(data):
    """A restore put records back and the server has not yet given the connections new marks: what was proven before does not count."""
    try:
        os.lstat(data / "restored")
    except FileNotFoundError:
        return
    except OSError:
        raise Denied("cannot tell whether the data was just restored: the plain token is kept")
    raise Denied("the data was just restored: the plain token is kept until the server has started with oauth.json and Mobile has proven itself anew")


def drop_token(data, name, clock=time.time):
    """Remove only the plain token of `name` after proving a live rotated Mobile OAuth connection for the exact current preissued client."""
    tokens = Tokens(data / "tokens")
    try:
        with tokens.locked():
            refuse_restored(data)
            mobile_target(data, name)
            names = tokens.load()
            if name not in names:
                raise Denied("this assistant does not have a plain token")
            db_path = data / "oauth.sqlite3"
            if not db_path.exists():
                raise Denied("oauth.sqlite3 is missing")

            def commit_drop():
                refuse_restored(data)
                current = tokens.load()
                if not current.pop(name, None):
                    raise Denied("this assistant does not have a plain token")
                write_private(tokens.path, "".join(f"{n}:{d}\n" for n, d in current.items()))

            Grants(db_path, clock).guard_drop(name, lambda: mobile_target(data, name), commit_drop)
    except Denied as e:
        raise SystemExit(str(e))
    except (OSError, RuntimeError, sqlite3.Error) as e:
        state = _plain_token_state(tokens, name)
        if state == "kept":
            detail = "drop-token aborted (plain token kept)"
        elif state == "removed":
            detail = "drop-token failed (plain token already removed)"
        else:
            detail = "drop-token failed (plain token state unclear)"
        raise SystemExit(f"{detail}: {type(e).__name__}")


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ":" + hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def ask_password():
    print("숫자 4자리나 다른 곳에서 쓰는 비밀번호는 피하세요.")
    while True:
        first = getpass("새 비밀번호 (입력해도 화면에 보이지 않음): ")
        if not first:
            print("비밀번호를 입력하세요.")
        elif first != getpass("한 번 더: "):
            print("두 입력이 다릅니다. 다시 입력하세요.")
        else:
            return first


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True,
                        help="directory with the database, tokens and web-password")
    sub = parser.add_subparsers(dest="command", required=True)
    issue = sub.add_parser("issue", help="register an assistant or replace its token; shows the token once")
    issue.add_argument("name")
    revoke = sub.add_parser("revoke", help="unregister an assistant")
    revoke.add_argument("name")
    drop = sub.add_parser("drop-token", help="end only the plain token of an assistant that is connected with Google sign-in")
    drop.add_argument("name")
    sub.add_parser("password", help="set the web page password")
    args = parser.parse_args()
    if not args.data.is_dir():
        raise SystemExit(f"no such directory: {args.data}")
    tokens = Tokens(args.data / "tokens")
    if args.command == "issue":
        if not sys.stdout.isatty():
            raise SystemExit("run this in your own terminal: the token is shown once and must not be captured")
        print(tokens.issue(args.name))
    elif args.command == "revoke":
        with tokens.locked():
            names = tokens.load()
            linked = args.name in connected(args.data)
            if linked:
                Grants(args.data / "oauth.sqlite3").disconnect(args.name)
            if not names.pop(args.name, None) and not linked:
                raise SystemExit("no such assistant")
            write_private(tokens.path, "".join(f"{n}:{d}\n" for n, d in names.items()))
    elif args.command == "drop-token":
        drop_token(args.data, args.name)
    else:
        write_private(args.data / "web-password", hash_password(ask_password()))
        print("저장했습니다. 이제 웹에서 로그인할 수 있습니다.")


if __name__ == "__main__":
    main()
