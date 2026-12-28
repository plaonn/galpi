"""Prepare and cryptographically verify the historical 8c67a236 runtime fixture.

Used in official CI before network isolation (`docker run --network none`) to export
the exact historical `runtime/` tree of commit 8c67a236 into a read-only fixture
directory, and imported by `runtime/test_form_migration.py` to verify provenance and
content integrity both in hermetic containers (without `git`) and local git clones.
"""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile

ENV_VAR = "GALPI_LEGACY_8C67A236_RUNTIME"
LEGACY_COMMIT = "8c67a23626f6ea1903e7b84f66771cc08b232fb2"
LEGACY_COMMIT_TREE = "a8d5db2b72fdf95c3bdfc6be6ee3951972657909"
LEGACY_RUNTIME_TREE = "8ad349c57bdde4b293c8427507f5005463db9636"
LEGACY_RUNTIME_FILES = 117
LEGACY_RUNTIME_SHA256 = "a30a5ad7a1cf8e3f7d9a9fc9a02ba1d6134b3f3343009e088874f3ab9d4ca0fa"


def _git_stdout(repo_root: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"git binary not available and {ENV_VAR} is not set; "
            f"prepare the verified {LEGACY_COMMIT[:8]} fixture before running without git"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}") from exc
    return proc.stdout


def verify_runtime_dir(runtime_dir: Path) -> str:
    """Verify that `runtime_dir` is an untampered, exact copy of 8c67a236:runtime."""
    if not runtime_dir.is_dir():
        raise ValueError(f"legacy runtime fixture directory not found: {runtime_dir}")
    entries: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(runtime_dir, followlinks=False):
        root_path = Path(root)
        dirs.sort()
        files.sort()
        for name in dirs:
            dpath = root_path / name
            if dpath.is_symlink():
                raise ValueError(f"unexpected symlink directory in legacy fixture: {dpath}")
        for name in files:
            fpath = root_path / name
            if fpath.is_symlink() or not fpath.is_file():
                raise ValueError(f"unexpected non-regular entry in legacy fixture: {fpath}")
            rel = fpath.relative_to(runtime_dir).as_posix()
            entries.append((rel, fpath))
    entries.sort(key=lambda item: item[0])
    if len(entries) != LEGACY_RUNTIME_FILES:
        raise ValueError(
            f"legacy runtime fixture file count mismatch: got {len(entries)}, expected {LEGACY_RUNTIME_FILES}"
        )
    digest = hashlib.sha256()
    for rel, fpath in entries:
        data = fpath.read_bytes()
        digest.update(rel.encode("utf-8") + b"\0" + str(len(data)).encode("ascii") + b"\0" + data + b"\0")
    actual = digest.hexdigest()
    if actual != LEGACY_RUNTIME_SHA256:
        raise ValueError(
            f"legacy runtime fixture sha256 mismatch: got {actual}, expected {LEGACY_RUNTIME_SHA256}"
        )
    return actual


def export_fixture(repo_root: Path, dest_dir: Path, *, clean: bool = False) -> Path:
    """Verify git provenance of 8c67a236 and export `runtime/` into `dest_dir/runtime`."""
    repo_root = repo_root.resolve()
    dest_dir = dest_dir.resolve()
    if clean and dest_dir.exists():
        if dest_dir == repo_root or dest_dir == dest_dir.parent:
            raise ValueError(f"refusing to clean unsafe destination: {dest_dir}")
        shutil.rmtree(dest_dir)

    checks = (
        (f"{LEGACY_COMMIT}^{{commit}}", LEGACY_COMMIT, "commit"),
        (f"{LEGACY_COMMIT}^{{tree}}", LEGACY_COMMIT_TREE, "commit tree"),
        (f"{LEGACY_COMMIT}:runtime", LEGACY_RUNTIME_TREE, "runtime tree"),
    )
    for rev, expected, label in checks:
        got = _git_stdout(repo_root, "rev-parse", "--verify", rev).decode("ascii").strip()
        if got != expected:
            raise ValueError(f"legacy {label} mismatch for {rev}: got {got}, expected {expected}")

    archive = _git_stdout(repo_root, "archive", "--format=tar", LEGACY_COMMIT, "runtime")
    dest_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(dest_dir, 0o755)
    runtime_dir = dest_dir / "runtime"
    if runtime_dir.exists():
        raise ValueError(f"destination already exists (pass --clean to replace): {runtime_dir}")
    runtime_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(runtime_dir, 0o755)

    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tf:
        for member in tf.getmembers():
            posix = PurePosixPath(member.name)
            if posix.is_absolute() or ".." in posix.parts or not posix.parts or posix.parts[0] != "runtime":
                raise ValueError(f"unexpected archive member path: {member.name}")
            rel = PurePosixPath(*posix.parts[1:])
            if not rel.parts:
                continue
            target = runtime_dir.joinpath(*rel.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                os.chmod(target, 0o755)
                continue
            if not member.isfile():
                raise ValueError(f"unexpected non-regular archive member: {member.name} (type={member.type!r})")
            extracted = tf.extractfile(member)
            if extracted is None:
                raise ValueError(f"unable to read archive member: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(target.parent, 0o755)
            target.write_bytes(extracted.read())
            os.chmod(target, 0o644)

    verify_runtime_dir(runtime_dir)
    return runtime_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--verify", type=Path, help="Verify an existing exported runtime directory without git")
    args = parser.parse_args(argv)

    if args.verify is not None:
        digest = verify_runtime_dir(args.verify)
        print(json.dumps({
            "verified": True,
            "commit": LEGACY_COMMIT,
            "file_count": LEGACY_RUNTIME_FILES,
            "runtime_sha256": digest,
            "runtime_dir": str(args.verify.resolve()),
        }))
        return 0

    if args.dest is None:
        parser.error("--dest is required unless --verify is given")
    runtime_dir = export_fixture(args.repo, args.dest, clean=args.clean)
    print(json.dumps({
        "commit": LEGACY_COMMIT,
        "commit_tree": LEGACY_COMMIT_TREE,
        "runtime_tree": LEGACY_RUNTIME_TREE,
        "file_count": LEGACY_RUNTIME_FILES,
        "runtime_sha256": LEGACY_RUNTIME_SHA256,
        "runtime_dir": str(runtime_dir),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
