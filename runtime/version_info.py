"""Launch-fixed operational snapshot metadata, independent public OCI metadata, and append-only deployment history.

Never invokes git, never inspects .git, never queries remote repositories or main, and never fabricates
a release version or past deployments. Launch metadata is fixed once when the process starts; if none is
declared (such as an older launch command), the runtime fails safe with status="unknown".

History storage is streaming append-only NDJSON with bounded per-line validation and bounded paginated API
responses, without an arbitrary total-record or total-file cap that would break future appends or drop older
timestamps. Appends are serialized via an exclusive POSIX file lock under the trusted deploy process.
"""

import argparse
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

KST = timezone(timedelta(hours=9))
SCHEMA_VERSION = 1

MAX_CURRENT_BYTES = 16 * 1024
MAX_HISTORY_LINE_BYTES = 4 * 1024
DEFAULT_HISTORY_PAGE_LIMIT = 50
MAX_HISTORY_PAGE_LIMIT = 200
MAX_INCLUDED_PRS = 100

RE_BUILD_ID = re.compile(r"^[A-Za-z0-9._:@+-]{1,128}$")
RE_RECORD_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
RE_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
RE_SHORT_SHA = re.compile(r"^[0-9a-f]{7,12}$")
RE_OCI_VERSION = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
RE_OCI_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
RE_OCI_SOURCE = re.compile(r"^https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(?:/[A-Za-z0-9._-]+){1,6}$")
RE_REASON_CODE = re.compile(r"^[a-z0-9_.-]{1,64}$")

CHANNELS = frozenset({"personal", "public", "mixed"})
OUTCOMES = frozenset({"succeeded", "failed"})
LAUNCH_OUTCOMES = OUTCOMES | frozenset({"starting"})
LAUNCH_IDENTITY_FIELDS = ("schema_version", "build_id", "channel", "personal", "oci", "rollback")

CURRENT_KEYS = frozenset({"schema_version", "build_id", "channel", "personal", "oci", "deployed", "rollback"})
HISTORY_KEYS = CURRENT_KEYS | frozenset({"record_id"})
PERSONAL_KEYS = frozenset({"full_sha", "short_sha", "previous_sha", "included_prs"})
OCI_KEYS = frozenset({"version", "revision", "digest", "created_at", "source"})
DEPLOYED_KEYS = frozenset({"started_at", "succeeded_at", "ended_at", "outcome"})
ROLLBACK_KEYS = frozenset({"is_rollback", "from_build_id", "to_build_id", "reason_code"})

ENV_FIELDS = (
    "GALPI_BUILD_ID",
    "GALPI_BUILD_CHANNEL",
    "GALPI_COMMIT_SHA",
    "GALPI_COMMIT_SHORT_SHA",
    "GALPI_PREVIOUS_SHA",
    "GALPI_INCLUDED_PRS",
    "GALPI_DEPLOY_STARTED_AT",
    "GALPI_DEPLOY_SUCCEEDED_AT",
    "GALPI_DEPLOY_ENDED_AT",
    "GALPI_DEPLOY_OUTCOME",
    "GALPI_ROLLBACK",
    "GALPI_ROLLBACK_FROM_BUILD_ID",
    "GALPI_ROLLBACK_TO_BUILD_ID",
    "GALPI_ROLLBACK_REASON_CODE",
    "GALPI_OCI_VERSION",
    "GALPI_OCI_REVISION",
    "GALPI_OCI_DIGEST",
    "GALPI_OCI_CREATED",
    "GALPI_OCI_SOURCE",
)

DISCLOSURE = {
    "audience": "owner_session",
    "read_only": True,
    "runtime_git_lookup": False,
}


class VersionMetadataError(ValueError):
    """Validation failure with a safe machine-readable code (never echoes raw secrets or host paths)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _parse_iso_aware(value, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise VersionMetadataError(f"invalid_{field}", "expected aware ISO-8601 string")
    raw = value.strip()
    if not raw or ("T" not in raw and "t" not in raw):
        raise VersionMetadataError(f"invalid_{field}", "expected ISO-8601 date-time with timezone")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as error:
        raise VersionMetadataError(f"invalid_{field}", "unparseable ISO-8601 timestamp") from error
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise VersionMetadataError(f"invalid_{field}", "timezone offset is required")
    return dt.astimezone(timezone.utc)


def format_timestamp(dt: datetime | None) -> dict | None:
    """Return exact UTC, KST (+09:00), and epoch representation for a timezone-aware datetime."""
    if dt is None:
        return None
    utc_dt = dt.astimezone(timezone.utc)
    kst_dt = utc_dt.astimezone(KST)
    timespec = "microseconds" if utc_dt.microsecond else "seconds"
    utc_str = utc_dt.isoformat(timespec=timespec).replace("+00:00", "Z")
    kst_str = kst_dt.isoformat(timespec=timespec)
    epoch = utc_dt.timestamp()
    return {
        "utc": utc_str,
        "kst": kst_str,
        "epoch": int(epoch) if not utc_dt.microsecond else round(epoch, 6),
    }


def parse_query_timestamp(raw: str) -> datetime:
    """Parse an explicit user/API timestamp query (ISO-8601 with timezone, or 'YYYY-MM-DD HH:MM[:SS]' as KST)."""
    if not isinstance(raw, str):
        raise VersionMetadataError("invalid_query_timestamp", "timestamp must be a string")
    text = raw.strip()
    if not text or len(text) > 64:
        raise VersionMetadataError("invalid_query_timestamp", "timestamp is empty or too long")
    kst_match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)", text)
    if kst_match:
        date_part, time_part = kst_match.groups()
        if len(time_part) == 5:
            time_part += ":00"
        return _parse_iso_aware(f"{date_part}T{time_part}+09:00", "query_timestamp")
    return _parse_iso_aware(text, "query_timestamp")


def _check_keys(obj, allowed: frozenset[str], scope: str):
    if not isinstance(obj, dict):
        raise VersionMetadataError(f"invalid_{scope}", f"{scope} must be an object")
    extra = sorted(set(obj) - allowed)
    if extra:
        raise VersionMetadataError(f"unknown_{scope}_fields", f"unexpected fields in {scope}: {', '.join(extra[:5])}")


def _check_regex(value, pattern: re.Pattern, code: str, *, allow_none: bool = False) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise VersionMetadataError(code, "required value missing")
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise VersionMetadataError(code, "value does not match allowed format")
    return value


def _validate_personal(raw) -> dict | None:
    if raw is None:
        return None
    _check_keys(raw, PERSONAL_KEYS, "personal")
    full_sha = _check_regex(raw.get("full_sha"), RE_FULL_SHA, "invalid_full_sha")
    short_raw = raw.get("short_sha")
    if short_raw is None:
        short_sha = full_sha[:7]
    else:
        short_sha = _check_regex(short_raw, RE_SHORT_SHA, "invalid_short_sha")
        if not full_sha.startswith(short_sha):
            raise VersionMetadataError("mismatched_short_sha", "short_sha must be a prefix of full_sha")
    previous_sha = _check_regex(raw.get("previous_sha"), RE_FULL_SHA, "invalid_previous_sha", allow_none=True)
    prs_raw = raw.get("included_prs", [])
    if prs_raw is None:
        prs_raw = []
    if not isinstance(prs_raw, list) or len(prs_raw) > MAX_INCLUDED_PRS:
        raise VersionMetadataError("invalid_included_prs", f"included_prs must be a list of at most {MAX_INCLUDED_PRS} PR numbers")
    seen = set()
    included_prs = []
    for item in prs_raw:
        if type(item) is not int or item < 1 or item > 10_000_000:
            raise VersionMetadataError("invalid_included_prs", "each PR number must be a positive integer")
        if item in seen:
            raise VersionMetadataError("duplicate_included_prs", "included_prs must not contain duplicates")
        seen.add(item)
        included_prs.append(item)
    return {
        "full_sha": full_sha,
        "short_sha": short_sha,
        "previous_sha": previous_sha,
        "previous_short_sha": previous_sha[:7] if previous_sha else None,
        "included_prs": included_prs,
    }


def _validate_oci(raw) -> dict | None:
    if raw is None:
        return None
    _check_keys(raw, OCI_KEYS, "oci")
    version = _check_regex(raw.get("version"), RE_OCI_VERSION, "invalid_oci_version", allow_none=True)
    revision = _check_regex(raw.get("revision"), RE_FULL_SHA, "invalid_oci_revision", allow_none=True)
    digest = _check_regex(raw.get("digest"), RE_OCI_DIGEST, "invalid_oci_digest", allow_none=True)
    created_raw = raw.get("created_at")
    created_dt = _parse_iso_aware(created_raw, "oci_created_at") if created_raw is not None else None
    source = _check_regex(raw.get("source"), RE_OCI_SOURCE, "invalid_oci_source", allow_none=True)
    if version is None and revision is None and digest is None:
        raise VersionMetadataError("empty_oci_metadata", "oci object requires at least one of version, revision, or digest")
    return {
        "version": version,
        "revision": revision,
        "revision_short": revision[:7] if revision else None,
        "digest": digest,
        "created_at": format_timestamp(created_dt),
        "source": source,
    }


def _validate_deployed(
    raw,
    *,
    required: bool,
    allow_starting: bool = False,
) -> tuple[dict | None, datetime | None, datetime | None, datetime | None]:
    if raw is None:
        if required:
            raise VersionMetadataError("missing_deployed", "deployed timing block is required")
        return None, None, None, None
    _check_keys(raw, DEPLOYED_KEYS, "deployed")
    started_raw = raw.get("started_at")
    succeeded_raw = raw.get("succeeded_at")
    ended_raw = raw.get("ended_at")
    outcome = raw.get("outcome", "succeeded")
    allowed_outcomes = LAUNCH_OUTCOMES if allow_starting else OUTCOMES
    if outcome not in allowed_outcomes:
        raise VersionMetadataError(
            "invalid_deploy_outcome",
            "outcome must be succeeded, failed, or starting" if allow_starting else "outcome must be succeeded or failed",
        )
    started_dt = _parse_iso_aware(started_raw, "deploy_started_at") if started_raw is not None else None
    succeeded_dt = _parse_iso_aware(succeeded_raw, "deploy_succeeded_at") if succeeded_raw is not None else None
    ended_dt = _parse_iso_aware(ended_raw, "deploy_ended_at") if ended_raw is not None else None
    if outcome == "starting":
        if started_dt is None:
            raise VersionMetadataError("missing_deploy_started_at", "deployed.started_at is required for starting deployment")
        if succeeded_dt is not None:
            raise VersionMetadataError("starting_deploy_has_succeeded_at", "starting deployment must not set deployed.succeeded_at")
        if ended_dt is not None:
            raise VersionMetadataError("starting_deploy_has_ended_at", "starting deployment must not set deployed.ended_at")
        return (
            {
                "outcome": "starting",
                "started_at": format_timestamp(started_dt),
                "succeeded_at": None,
                "ended_at": None,
            },
            started_dt,
            None,
            None,
        )
    if required and started_dt is None:
        raise VersionMetadataError("missing_deploy_started_at", "deployed.started_at is required")
    if outcome == "failed":
        if succeeded_dt is not None:
            raise VersionMetadataError("failed_deploy_has_succeeded_at", "failed deployment must not set deployed.succeeded_at")
        if started_dt is not None and ended_dt is not None and ended_dt < started_dt:
            raise VersionMetadataError("invalid_deploy_interval", "deployed.ended_at must not precede deployed.started_at")
    else:
        if required and succeeded_dt is None:
            raise VersionMetadataError("missing_deploy_succeeded_at", "deployed.succeeded_at is required for succeeded deployment")
        if started_dt is not None and succeeded_dt is not None and succeeded_dt < started_dt:
            raise VersionMetadataError("invalid_deploy_interval", "deployed.succeeded_at must not precede deployed.started_at")
        if ended_dt is not None and succeeded_dt is not None and ended_dt != succeeded_dt:
            raise VersionMetadataError("inconsistent_deploy_ended_at", "deployed.ended_at must match deployed.succeeded_at when outcome=succeeded")
        if started_dt is not None and ended_dt is not None and ended_dt < started_dt:
            raise VersionMetadataError("invalid_deploy_interval", "deployed.ended_at must not precede deployed.started_at")
    if started_dt is None and succeeded_dt is None and ended_dt is None:
        raise VersionMetadataError("empty_deployed", "deployed block requires a timestamp")
    return (
        {
            "outcome": outcome,
            "started_at": format_timestamp(started_dt),
            "succeeded_at": format_timestamp(succeeded_dt),
            "ended_at": format_timestamp(ended_dt if outcome == "failed" else (ended_dt or succeeded_dt)),
        },
        started_dt,
        succeeded_dt,
        ended_dt if outcome == "failed" else (ended_dt or succeeded_dt),
    )


def _validate_rollback(raw) -> dict:
    if raw is None:
        return {"is_rollback": False, "from_build_id": None, "to_build_id": None, "reason_code": None}
    _check_keys(raw, ROLLBACK_KEYS, "rollback")
    flag = raw.get("is_rollback", False)
    if type(flag) is not bool:
        raise VersionMetadataError("invalid_rollback_flag", "rollback.is_rollback must be boolean")
    from_id = _check_regex(raw.get("from_build_id"), RE_BUILD_ID, "invalid_rollback_from", allow_none=True)
    to_id = _check_regex(raw.get("to_build_id"), RE_BUILD_ID, "invalid_rollback_to", allow_none=True)
    reason = _check_regex(raw.get("reason_code"), RE_REASON_CODE, "invalid_rollback_reason", allow_none=True)
    if not flag and any(x is not None for x in (from_id, to_id, reason)):
        raise VersionMetadataError("inconsistent_rollback", "rollback details require is_rollback=true")
    return {
        "is_rollback": flag,
        "from_build_id": from_id,
        "to_build_id": to_id,
        "reason_code": reason,
    }


def validate_snapshot(raw, *, require_record_id: bool = False, require_deployed: bool = False) -> tuple[dict, datetime | None, datetime | None, datetime | None]:
    """Validate a current snapshot or history entry strictly (fail closed)."""
    allowed = HISTORY_KEYS if require_record_id else CURRENT_KEYS
    _check_keys(raw, allowed, "history_record" if require_record_id else "version_metadata")
    schema_version = raw.get("schema_version")
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise VersionMetadataError("unsupported_schema_version", f"expected schema_version={SCHEMA_VERSION}")
    build_id = _check_regex(raw.get("build_id"), RE_BUILD_ID, "invalid_build_id")
    personal = _validate_personal(raw.get("personal"))
    oci = _validate_oci(raw.get("oci"))
    if personal is None and oci is None:
        raise VersionMetadataError("missing_build_identity", "at least one of personal or oci metadata is required")
    inferred_channel = "mixed" if (personal and oci) else ("personal" if personal else "public")
    channel = raw.get("channel")
    if channel is None:
        channel = inferred_channel
    elif channel not in CHANNELS:
        raise VersionMetadataError("invalid_channel", "channel must be personal, public, or mixed")
    elif channel == "personal" and personal is None:
        raise VersionMetadataError("inconsistent_channel", "channel=personal requires personal metadata")
    elif channel == "public" and oci is None:
        raise VersionMetadataError("inconsistent_channel", "channel=public requires oci metadata")
    elif channel == "mixed" and (personal is None or oci is None):
        raise VersionMetadataError("inconsistent_channel", "channel=mixed requires both personal and oci metadata")
    deployed, started_dt, succeeded_dt, ended_dt = _validate_deployed(
        raw.get("deployed"),
        required=require_deployed,
        allow_starting=not require_record_id,
    )
    rollback = _validate_rollback(raw.get("rollback"))
    out = {
        "schema_version": SCHEMA_VERSION,
        "build_id": build_id,
        "channel": channel,
        "personal": personal,
        "oci": oci,
        "deployed": deployed,
        "rollback": rollback,
    }
    if require_record_id:
        out["record_id"] = _check_regex(raw.get("record_id"), RE_RECORD_ID, "invalid_record_id")
    return out, started_dt, succeeded_dt, ended_dt


def _open_regular_readonly(path: Path, code_prefix: str):
    """Open a regular file safely without blocking on FIFOs and without following a final symlink."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as error:
        raise VersionMetadataError(f"{code_prefix}_not_found", "metadata file does not exist") from error
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise VersionMetadataError(f"{code_prefix}_symlink_refused", "metadata path must not be a symlink") from error
        if error.errno == errno.ENXIO:
            raise VersionMetadataError(f"{code_prefix}_not_regular", "metadata path must be a regular file") from error
        raise VersionMetadataError(f"{code_prefix}_unreadable", type(error).__name__) from error
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise VersionMetadataError(f"{code_prefix}_not_regular", "metadata path must be a regular file")
        return os.fdopen(fd, "rb"), st
    except Exception:
        os.close(fd)
        raise


def _read_bounded_regular(path: Path, max_bytes: int, code_prefix: str) -> bytes:
    """Read a regular file up to max_bytes safely (non-blocking, no final symlink, bounded read)."""
    handle, st = _open_regular_readonly(path, code_prefix)
    try:
        if st.st_size > max_bytes:
            raise VersionMetadataError(f"{code_prefix}_too_large", f"exceeds {max_bytes} byte limit")
        data = handle.read(max_bytes + 1)
    except VersionMetadataError:
        raise
    except OSError as error:
        raise VersionMetadataError(f"{code_prefix}_unreadable", type(error).__name__) from error
    finally:
        handle.close()
    if len(data) > max_bytes:
        raise VersionMetadataError(f"{code_prefix}_too_large", f"exceeds {max_bytes} byte limit")
    return data


def _parse_json_strict(text: str, code: str):
    def reject_constant(token):
        raise VersionMetadataError(code, f"non-standard JSON constant {token}")

    try:
        return json.loads(text, parse_constant=reject_constant)
    except VersionMetadataError:
        raise
    except ValueError as error:
        raise VersionMetadataError(code, "invalid JSON syntax") from error


def load_current_file(path: Path) -> dict:
    """Read and strictly validate a launch metadata JSON file."""
    data = _read_bounded_regular(path, MAX_CURRENT_BYTES, "version_file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise VersionMetadataError("version_file_encoding", "file must be valid UTF-8") from error
    parsed = _parse_json_strict(text, "version_file_json")
    snapshot, _, _, _ = validate_snapshot(parsed, require_record_id=False, require_deployed=False)
    return snapshot


def load_current_env(environ) -> dict | None:
    """Build and strictly validate launch metadata from explicit GALPI_* environment variables, or None if unset."""
    present = {key: environ[key] for key in ENV_FIELDS if environ.get(key) not in (None, "")}
    if not present:
        return None
    raw = {"schema_version": SCHEMA_VERSION, "build_id": present.get("GALPI_BUILD_ID")}
    if "GALPI_BUILD_CHANNEL" in present:
        raw["channel"] = present["GALPI_BUILD_CHANNEL"]
    if any(k in present for k in ("GALPI_COMMIT_SHA", "GALPI_COMMIT_SHORT_SHA", "GALPI_PREVIOUS_SHA", "GALPI_INCLUDED_PRS")):
        prs = []
        if "GALPI_INCLUDED_PRS" in present:
            for piece in present["GALPI_INCLUDED_PRS"].split(","):
                token = piece.strip()
                if not token:
                    continue
                if not re.fullmatch(r"\d{1,8}", token):
                    raise VersionMetadataError("invalid_included_prs", "GALPI_INCLUDED_PRS must be comma-separated positive integers")
                prs.append(int(token))
        raw["personal"] = {
            "full_sha": present.get("GALPI_COMMIT_SHA"),
            "short_sha": present.get("GALPI_COMMIT_SHORT_SHA"),
            "previous_sha": present.get("GALPI_PREVIOUS_SHA"),
            "included_prs": prs,
        }
    if any(k in present for k in ("GALPI_OCI_VERSION", "GALPI_OCI_REVISION", "GALPI_OCI_DIGEST", "GALPI_OCI_CREATED", "GALPI_OCI_SOURCE")):
        raw["oci"] = {
            "version": present.get("GALPI_OCI_VERSION"),
            "revision": present.get("GALPI_OCI_REVISION"),
            "digest": present.get("GALPI_OCI_DIGEST"),
            "created_at": present.get("GALPI_OCI_CREATED"),
            "source": present.get("GALPI_OCI_SOURCE"),
        }
    if any(k in present for k in ("GALPI_DEPLOY_STARTED_AT", "GALPI_DEPLOY_SUCCEEDED_AT", "GALPI_DEPLOY_ENDED_AT", "GALPI_DEPLOY_OUTCOME")):
        raw["deployed"] = {
            "started_at": present.get("GALPI_DEPLOY_STARTED_AT"),
            "succeeded_at": present.get("GALPI_DEPLOY_SUCCEEDED_AT"),
            "ended_at": present.get("GALPI_DEPLOY_ENDED_AT"),
            "outcome": present.get("GALPI_DEPLOY_OUTCOME", "succeeded"),
        }
    if any(k in present for k in ("GALPI_ROLLBACK", "GALPI_ROLLBACK_FROM_BUILD_ID", "GALPI_ROLLBACK_TO_BUILD_ID", "GALPI_ROLLBACK_REASON_CODE")):
        raw_flag = present.get("GALPI_ROLLBACK", "false").strip().lower()
        if raw_flag not in ("true", "false"):
            raise VersionMetadataError("invalid_rollback_flag", "GALPI_ROLLBACK must be true or false")
        raw["rollback"] = {
            "is_rollback": raw_flag == "true",
            "from_build_id": present.get("GALPI_ROLLBACK_FROM_BUILD_ID"),
            "to_build_id": present.get("GALPI_ROLLBACK_TO_BUILD_ID"),
            "reason_code": present.get("GALPI_ROLLBACK_REASON_CODE"),
        }
    snapshot, _, _, _ = validate_snapshot(raw, require_record_id=False, require_deployed=False)
    return snapshot


def _iter_history_lines(path: Path):
    """Stream lines from an append-only NDJSON history file with strict per-line byte bounds and no arbitrary total cap."""
    handle, _st = _open_regular_readonly(path, "history_file")
    try:
        line_no = 0
        while True:
            raw_line = handle.readline(MAX_HISTORY_LINE_BYTES + 2)
            if not raw_line:
                break
            line_no += 1
            stripped = raw_line.rstrip(b"\r\n")
            if len(stripped) > MAX_HISTORY_LINE_BYTES:
                raise VersionMetadataError("history_line_too_large", f"line {line_no} exceeds {MAX_HISTORY_LINE_BYTES} bytes")
            if not stripped.strip():
                continue
            try:
                text = stripped.decode("utf-8")
            except UnicodeDecodeError as error:
                raise VersionMetadataError("history_file_encoding", "history file must be valid UTF-8") from error
            yield line_no, text
    except VersionMetadataError:
        raise
    except OSError as error:
        raise VersionMetadataError("history_file_unreadable", type(error).__name__) from error
    finally:
        handle.close()


def load_history_file(path: Path) -> list[dict]:
    """Stream-read and strictly validate an append-only NDJSON deployment history file and compute active intervals.

    Has no fixed total-record or total-file cap so long-lived histories remain appendable and queryable.
    """
    parsed_rows = []
    seen_ids = set()
    for _line_no, text in _iter_history_lines(path):
        obj = _parse_json_strict(text, "history_file_json")
        snap, started_dt, succeeded_dt, ended_dt = validate_snapshot(obj, require_record_id=True, require_deployed=True)
        if snap["record_id"] in seen_ids:
            raise VersionMetadataError("duplicate_record_id", "history contains duplicate record_id")
        seen_ids.add(snap["record_id"])
        parsed_rows.append((len(parsed_rows), snap, started_dt, succeeded_dt, ended_dt))

    succeeded_order = sorted(
        [(idx, snap, started_dt, succeeded_dt) for idx, snap, started_dt, succeeded_dt, _ended_dt in parsed_rows if snap["deployed"]["outcome"] == "succeeded"],
        key=lambda row: (row[3], row[0]),
    )
    intervals = {}
    for pos, (idx, _snap, _started_dt, succeeded_dt) in enumerate(succeeded_order):
        until_dt = succeeded_order[pos + 1][3] if pos + 1 < len(succeeded_order) else None
        intervals[idx] = (succeeded_dt, until_dt)

    enriched = []
    for idx, snap, started_dt, succeeded_dt, ended_dt in parsed_rows:
        active_from, active_until = intervals.get(idx, (None, None))
        entry = dict(snap)
        entry["sequence"] = idx + 1
        entry["interval"] = {
            "active_from": format_timestamp(active_from),
            "active_until": format_timestamp(active_until),
            "is_latest_active": active_from is not None and active_until is None,
        }
        entry["_started_dt"] = started_dt
        entry["_succeeded_dt"] = succeeded_dt
        entry["_ended_dt"] = ended_dt
        entry["_active_from_dt"] = active_from
        entry["_active_until_dt"] = active_until
        enriched.append(entry)
    return enriched


def _matches_launch_identity(launch_snap: dict, history_entry: dict) -> bool:
    """Return True iff history_entry matches every immutable launch identity field of a starting launch snapshot."""
    launch_deployed = launch_snap.get("deployed")
    entry_deployed = history_entry.get("deployed")
    if not launch_deployed or not entry_deployed:
        return False
    if launch_deployed.get("started_at") is None or entry_deployed.get("started_at") is None:
        return False
    for field in LAUNCH_IDENTITY_FIELDS:
        if history_entry.get(field) != launch_snap.get(field):
            return False
    return entry_deployed["started_at"] == launch_deployed["started_at"]


def _public_entry(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def reconstruct_at(
    entries: list[dict],
    target_dt: datetime,
    *,
    current_build_id: str | None = None,
    current_boundary_dt: datetime | None = None,
) -> dict:
    """Reconstruct deployment state at target_dt honestly, distinguishing verified active, transition uncertainty, and gaps."""
    prior_or_active = None
    latest_succeeded = None
    overlapping_rollouts = []

    succeeded_entries = [e for e in entries if e["deployed"]["outcome"] == "succeeded"]
    if succeeded_entries:
        latest_succeeded = max(succeeded_entries, key=lambda e: (e["_succeeded_dt"], e["sequence"]))

    for entry in entries:
        started_dt = entry["_started_dt"]
        succeeded_dt = entry["_succeeded_dt"]
        ended_dt = entry["_ended_dt"]
        active_from = entry["_active_from_dt"]
        active_until = entry["_active_until_dt"]
        outcome = entry["deployed"]["outcome"]

        if active_from is not None and active_from <= target_dt and (active_until is None or target_dt < active_until):
            prior_or_active = entry

        if started_dt is not None:
            if outcome == "succeeded":
                # Strict half-open [started_at, succeeded_at): during transition before verified cutover, version is uncertain.
                if succeeded_dt is not None and started_dt <= target_dt < succeeded_dt:
                    overlapping_rollouts.append(_public_entry(entry) | {"transition_end_unknown": False})
            else:
                # Failed attempt: [started_at, ended_at] when terminal time recorded; otherwise end is unknown until a later succeeded deploy.
                if ended_dt is not None:
                    if started_dt <= target_dt <= ended_dt:
                        overlapping_rollouts.append(_public_entry(entry) | {"transition_end_unknown": False})
                else:
                    next_succeeded_after = min(
                        (e["_succeeded_dt"] for e in succeeded_entries if e["_succeeded_dt"] >= started_dt),
                        default=None,
                    )
                    if started_dt <= target_dt and (next_succeeded_after is None or target_dt < next_succeeded_after):
                        overlapping_rollouts.append(_public_entry(entry) | {"transition_end_unknown": True})

    # Detect unrecorded history gap when the running process has a declared build not present as the latest succeeded history record.
    has_unrecorded_current_gap = False
    if (
        current_build_id
        and current_boundary_dt is not None
        and target_dt >= current_boundary_dt
        and (latest_succeeded is None or latest_succeeded["build_id"] != current_build_id)
    ):
        has_unrecorded_current_gap = True

    prior_public = _public_entry(prior_or_active) if prior_or_active else None

    if not entries:
        return {
            "queried_at": format_timestamp(target_dt),
            "match_status": "history_gap" if has_unrecorded_current_gap else "history_empty",
            "certainty": "unknown",
            "snapshot": None,
            "prior_active_snapshot": None,
            "overlapping_rollouts": [],
            "gap_reason": "current_launch_unrecorded_in_history" if has_unrecorded_current_gap else None,
            "current_build_id": current_build_id,
            "current_mismatch": False,
        }

    if has_unrecorded_current_gap:
        return {
            "queried_at": format_timestamp(target_dt),
            "match_status": "history_gap",
            "certainty": "unknown",
            "snapshot": None,
            "prior_active_snapshot": prior_public,
            "overlapping_rollouts": overlapping_rollouts,
            "gap_reason": "current_launch_unrecorded_in_history",
            "current_build_id": current_build_id,
            "current_mismatch": False,
        }

    if overlapping_rollouts:
        return {
            "queried_at": format_timestamp(target_dt),
            "match_status": "transition_uncertain",
            "certainty": "uncertain",
            "snapshot": None,
            "prior_active_snapshot": prior_public,
            "overlapping_rollouts": overlapping_rollouts,
            "gap_reason": None,
            "current_build_id": current_build_id,
            "current_mismatch": False,
        }

    if prior_public is not None:
        return {
            "queried_at": format_timestamp(target_dt),
            "match_status": "verified_active",
            "certainty": "verified",
            "snapshot": prior_public,
            "prior_active_snapshot": None,
            "overlapping_rollouts": [],
            "gap_reason": None,
            "current_build_id": current_build_id,
            "current_mismatch": bool(current_build_id and prior_public["build_id"] != current_build_id),
        }

    return {
        "queried_at": format_timestamp(target_dt),
        "match_status": "before_history",
        "certainty": "unknown",
        "snapshot": None,
        "prior_active_snapshot": None,
        "overlapping_rollouts": [],
        "gap_reason": None,
        "current_build_id": current_build_id,
        "current_mismatch": False,
    }


class VersionRegistry:
    """Launch-fixed operational version snapshot plus read-only external history access."""

    def __init__(
        self,
        *,
        status: str,
        snapshot: dict | None,
        reason: str | None,
        source: str,
        process_started_at: datetime,
        history_path: Path | None = None,
    ):
        self.status = status  # "ok" | "unknown" | "invalid"
        self.snapshot = snapshot
        self.reason = reason
        self.source = source  # "file" | "env" | "none"
        self.process_started_at = process_started_at.astimezone(timezone.utc)
        self._history_path = history_path

    @classmethod
    def from_launch(
        cls,
        *,
        version_file: Path | None = None,
        history_file: Path | None = None,
        environ=None,
        clock=None,
    ) -> "VersionRegistry":
        """Read and freeze operational snapshot metadata once at process startup. Never touches git."""
        env = os.environ if environ is None else environ
        now_epoch = clock() if clock else datetime.now(timezone.utc).timestamp()
        started_at = datetime.fromtimestamp(now_epoch, timezone.utc)

        if version_file is None and env.get("GALPI_VERSION_FILE"):
            version_file = Path(env["GALPI_VERSION_FILE"])
        if history_file is None and env.get("GALPI_VERSION_HISTORY_FILE"):
            history_file = Path(env["GALPI_VERSION_HISTORY_FILE"])

        if version_file is not None:
            try:
                snap = load_current_file(version_file)
                return cls(status="ok", snapshot=snap, reason=None, source="file", process_started_at=started_at, history_path=history_file)
            except VersionMetadataError as error:
                print(f"version metadata not used: {error.code}", file=sys.stderr)
                return cls(status="invalid", snapshot=None, reason=error.code, source="file", process_started_at=started_at, history_path=history_file)

        try:
            snap = load_current_env(env)
        except VersionMetadataError as error:
            print(f"version metadata env not used: {error.code}", file=sys.stderr)
            return cls(status="invalid", snapshot=None, reason=error.code, source="env", process_started_at=started_at, history_path=history_file)

        if snap is None:
            return cls(status="unknown", snapshot=None, reason="undeclared", source="none", process_started_at=started_at, history_path=history_file)
        return cls(status="ok", snapshot=snap, reason=None, source="env", process_started_at=started_at, history_path=history_file)

    def _current_boundary_dt(self) -> datetime:
        if self.snapshot and self.snapshot.get("deployed"):
            for key in ("started_at", "succeeded_at"):
                ts = self.snapshot["deployed"].get(key)
                if ts and ts.get("utc"):
                    return _parse_iso_aware(ts["utc"], key)
        return self.process_started_at

    def _read_history(self) -> tuple[str, list[dict], str | None]:
        if self._history_path is None:
            return "unavailable", [], "not_configured"
        try:
            entries = load_history_file(self._history_path)
            return "ok", entries, None
        except VersionMetadataError as error:
            if error.code == "history_file_not_found":
                return "unavailable", [], "history_file_not_found"
            print(f"version history not used: {error.code}", file=sys.stderr)
            return "invalid", [], error.code

    def _summarize_history_for_current(self) -> tuple[str, int, str | None, dict | None]:
        """Stream-validate history for current_payload and project a unique terminal match for starting launches."""
        if self._history_path is None:
            return "unavailable", 0, "not_configured", None
        is_starting = bool(
            self.snapshot is not None
            and self.snapshot.get("deployed") is not None
            and self.snapshot["deployed"].get("outcome") == "starting"
        )
        seen_ids = set()
        count = 0
        match_count = 0
        matched_deployed = None
        try:
            for _line_no, text in _iter_history_lines(self._history_path):
                obj = _parse_json_strict(text, "history_file_json")
                snap, _, _, _ = validate_snapshot(obj, require_record_id=True, require_deployed=True)
                if snap["record_id"] in seen_ids:
                    raise VersionMetadataError("duplicate_record_id", "history contains duplicate record_id")
                seen_ids.add(snap["record_id"])
                count += 1
                if is_starting and snap["deployed"]["outcome"] in OUTCOMES and _matches_launch_identity(self.snapshot, snap):
                    match_count += 1
                    matched_deployed = snap["deployed"] if match_count == 1 else None
            projected = dict(matched_deployed) if (match_count == 1 and matched_deployed is not None) else None
            return "ok", count, None, projected
        except VersionMetadataError as error:
            if error.code == "history_file_not_found":
                return "unavailable", 0, "history_file_not_found", None
            print(f"version history not used: {error.code}", file=sys.stderr)
            return "invalid", 0, error.code, None

    def current_payload(self) -> dict:
        history_status, history_count, history_reason, projected_deployed = self._summarize_history_for_current()
        snap = self.snapshot
        effective_deployed = projected_deployed if projected_deployed is not None else (snap["deployed"] if snap else None)
        return {
            "schema_version": SCHEMA_VERSION,
            "status": self.status,
            "declared": self.status == "ok",
            "source": self.source,
            "reason": self.reason,
            "build_id": snap["build_id"] if snap else None,
            "channel": snap["channel"] if snap else None,
            "personal": snap["personal"] if snap else None,
            "oci": snap["oci"] if snap else None,
            "deployed": effective_deployed,
            "rollback": snap["rollback"] if snap else None,
            "process_started_at": format_timestamp(self.process_started_at),
            "history": {
                "status": history_status,
                "count": history_count,
                "reason": history_reason,
            },
            "disclosure": dict(DISCLOSURE),
        }

    def history_payload(self, *, at: str | None = None, limit: int | None = None, offset: int = 0) -> dict:
        target_dt = parse_query_timestamp(at) if at not in (None, "") else None
        effective_limit = DEFAULT_HISTORY_PAGE_LIMIT if limit is None else limit
        if type(effective_limit) is not int or effective_limit < 1 or effective_limit > MAX_HISTORY_PAGE_LIMIT:
            raise VersionMetadataError("invalid_limit", f"limit must be 1..{MAX_HISTORY_PAGE_LIMIT}")
        if type(offset) is not int or offset < 0:
            raise VersionMetadataError("invalid_offset", "offset must be >= 0")

        history_status, entries, history_reason = self._read_history()
        current_build_id = self.snapshot["build_id"] if self.snapshot else None
        total = len(entries)
        # Slice newest-first without copying the entire history list into response dicts.
        end_index = max(0, total - offset)
        start_index = max(0, end_index - effective_limit)
        page_entries = [_public_entry(entries[i]) for i in range(end_index - 1, start_index - 1, -1)]
        has_more = start_index > 0

        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": history_status,
            "reason": history_reason,
            "count": total,
            "returned": len(page_entries),
            "limit": effective_limit,
            "offset": offset,
            "has_more": has_more,
            "next_offset": offset + len(page_entries) if has_more else None,
            "append_only": True,
            "current_build_id": current_build_id,
            "entries": page_entries,
            "disclosure": dict(DISCLOSURE),
        }
        if target_dt is not None:
            if history_status == "ok":
                payload["lookup"] = reconstruct_at(
                    entries,
                    target_dt,
                    current_build_id=current_build_id,
                    current_boundary_dt=self._current_boundary_dt(),
                )
            else:
                payload["lookup"] = {
                    "queried_at": format_timestamp(target_dt),
                    "match_status": "history_unavailable" if history_status == "unavailable" else "history_invalid",
                    "certainty": "unknown",
                    "snapshot": None,
                    "prior_active_snapshot": None,
                    "overlapping_rollouts": [],
                    "gap_reason": None,
                    "current_build_id": current_build_id,
                    "current_mismatch": False,
                }
        return payload


# ---------- Trusted deploy/build generation & synthetic handoff validation ----------

def _canonical_json(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def build_record(
    *,
    build_id: str,
    full_sha: str | None = None,
    short_sha: str | None = None,
    previous_sha: str | None = None,
    included_prs: list[int] | None = None,
    oci_version: str | None = None,
    oci_revision: str | None = None,
    oci_digest: str | None = None,
    oci_created_at: str | None = None,
    oci_source: str | None = None,
    deploy_started_at: str | None = None,
    deploy_succeeded_at: str | None = None,
    deploy_ended_at: str | None = None,
    deploy_outcome: str = "succeeded",
    is_rollback: bool = False,
    rollback_from_build_id: str | None = None,
    rollback_to_build_id: str | None = None,
    rollback_reason_code: str | None = None,
    record_id: str | None = None,
    channel: str | None = None,
) -> dict:
    """Build and strictly validate a schema-v1 current metadata or append-only history record."""
    raw = {"schema_version": SCHEMA_VERSION, "build_id": build_id}
    if channel is not None:
        raw["channel"] = channel
    if full_sha is not None:
        raw["personal"] = {
            "full_sha": full_sha,
            "short_sha": short_sha if short_sha is not None else full_sha[:7],
            "previous_sha": previous_sha,
            "included_prs": list(included_prs or []),
        }
    if any(x is not None for x in (oci_version, oci_revision, oci_digest, oci_created_at, oci_source)):
        raw["oci"] = {
            "version": oci_version,
            "revision": oci_revision,
            "digest": oci_digest,
            "created_at": oci_created_at,
            "source": oci_source,
        }
    if deploy_outcome != "succeeded" or deploy_started_at is not None or deploy_succeeded_at is not None or deploy_ended_at is not None:
        raw["deployed"] = {
            "started_at": deploy_started_at,
            "succeeded_at": deploy_succeeded_at,
            "ended_at": deploy_ended_at,
            "outcome": deploy_outcome,
        }
    raw["rollback"] = {
        "is_rollback": is_rollback,
        "from_build_id": rollback_from_build_id,
        "to_build_id": rollback_to_build_id,
        "reason_code": rollback_reason_code,
    }
    if record_id is not None:
        raw["record_id"] = record_id
    snap, started_dt, succeeded_dt, ended_dt = validate_snapshot(raw, require_record_id=record_id is not None, require_deployed=record_id is not None)
    stored = {
        "schema_version": SCHEMA_VERSION,
        "build_id": snap["build_id"],
        "channel": snap["channel"],
        "personal": (
            {
                "full_sha": snap["personal"]["full_sha"],
                "short_sha": snap["personal"]["short_sha"],
                "previous_sha": snap["personal"]["previous_sha"],
                "included_prs": snap["personal"]["included_prs"],
            }
            if snap["personal"]
            else None
        ),
        "oci": (
            {
                "version": snap["oci"]["version"],
                "revision": snap["oci"]["revision"],
                "digest": snap["oci"]["digest"],
                "created_at": snap["oci"]["created_at"]["utc"] if snap["oci"]["created_at"] else None,
                "source": snap["oci"]["source"],
            }
            if snap["oci"]
            else None
        ),
        "deployed": (
            {
                "outcome": snap["deployed"]["outcome"],
                "started_at": format_timestamp(started_dt)["utc"] if started_dt else None,
                "succeeded_at": format_timestamp(succeeded_dt)["utc"] if succeeded_dt else None,
                "ended_at": format_timestamp(ended_dt)["utc"] if ended_dt else None,
            }
            if snap["deployed"]
            else None
        ),
        "rollback": snap["rollback"],
    }
    if record_id is not None:
        stored["record_id"] = snap["record_id"]
    return stored


def write_current_file(path: Path, record: dict, *, mode: int = 0o600) -> bytes:
    """Validate and atomically replace a launch metadata JSON file (owner-only 0600 by default)."""
    if path.is_symlink():
        raise VersionMetadataError("version_file_symlink_refused", "target version file must not be a symlink")
    validate_snapshot(record, require_record_id=False, require_deployed=False)
    encoded = (_canonical_json(record) + "\n").encode("utf-8")
    if len(encoded) > MAX_CURRENT_BYTES:
        raise VersionMetadataError("version_file_too_large", f"exceeds {MAX_CURRENT_BYTES} byte limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".version-", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return encoded


def _open_lock_file(lock_path: Path, mode: int = 0o600) -> int:
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(lock_path, flags, mode)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise VersionMetadataError("history_lock_symlink_refused", "lock path must not be a symlink") from error
        raise VersionMetadataError("history_lock_unusable", type(error).__name__) from error
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise VersionMetadataError("history_lock_not_regular", "lock path must be a regular file")
        os.fchmod(fd, mode)
        return fd
    except Exception:
        os.close(fd)
        raise


def _append_history_record(
    path: Path,
    record: dict,
    *,
    lock_path: Path | None = None,
    mode: int = 0o600,
    idempotent: bool = False,
) -> tuple[bytes, bool]:
    """Validate and append one immutable record to append-only NDJSON history under an exclusive deploy lock.

    When idempotent=True, an intentional retry with the exact same record_id and identical normalized full content
    succeeds without modifying the file; any conflicting payload with the same record_id fails closed.
    Streams existing lines with O(1) memory per line.
    """
    snap, _, _, _ = validate_snapshot(record, require_record_id=True, require_deployed=True)
    line = (_canonical_json(record) + "\n").encode("utf-8")
    if len(line) > MAX_HISTORY_LINE_BYTES:
        raise VersionMetadataError("history_line_too_large", f"exceeds {MAX_HISTORY_LINE_BYTES} bytes")
    if path.is_symlink():
        raise VersionMetadataError("history_file_symlink_refused", "history file must not be a symlink")

    path.parent.mkdir(parents=True, exist_ok=True)
    resolved_lock = lock_path or (path.parent / f".{path.name}.lock")
    lock_fd = _open_lock_file(resolved_lock, mode=0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if path.exists():
            # Verify existing file is regular, ends with newline, has valid records, and check record_id uniqueness/idempotency.
            handle, st = _open_regular_readonly(path, "history_file")
            try:
                if st.st_size > 0:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        raise VersionMetadataError("history_missing_newline", "existing history file must end with newline")
            finally:
                handle.close()
            matched_line = None
            for _line_no, text in _iter_history_lines(path):
                obj = _parse_json_strict(text, "history_file_json")
                existing_snap, _, _, _ = validate_snapshot(obj, require_record_id=True, require_deployed=True)
                if existing_snap["record_id"] == snap["record_id"]:
                    if not idempotent:
                        raise VersionMetadataError("duplicate_record_id", f"record_id {snap['record_id']} already exists")
                    if existing_snap != snap:
                        raise VersionMetadataError(
                            "conflicting_duplicate_record_id",
                            f"record_id {snap['record_id']} already exists with different content",
                        )
                    if matched_line is not None:
                        raise VersionMetadataError("duplicate_record_id", f"history contains duplicate record_id {snap['record_id']}")
                    matched_line = (text + "\n").encode("utf-8")
            if matched_line is not None:
                return matched_line, True

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(path, flags, mode)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise VersionMetadataError("history_file_symlink_refused", "history file must not be a symlink") from error
            if error.errno == errno.ENXIO:
                raise VersionMetadataError("history_file_not_regular", "history file must be a regular file") from error
            raise VersionMetadataError("history_file_unwritable", type(error).__name__) from error
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise VersionMetadataError("history_file_not_regular", "history file must be a regular file")
            if st.st_size == 0:
                os.fchmod(fd, mode)
            written = 0
            while written < len(line):
                n = os.write(fd, line[written:])
                if n <= 0:
                    raise VersionMetadataError("history_file_short_write", "failed to write full history line")
                written += n
            os.fsync(fd)
        finally:
            os.close(fd)
        return line, False
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def append_history_record(
    path: Path,
    record: dict,
    *,
    lock_path: Path | None = None,
    mode: int = 0o600,
    idempotent: bool = False,
) -> bytes:
    """Validate and append one immutable record to append-only NDJSON history under an exclusive deploy lock.

    Serialization guarantee: acquires an exclusive POSIX flock on the sibling lockfile (or explicit lock_path)
    before validating existing records and appending. This guarantees single-host serialization among writers
    sharing that trusted deploy lock; it does not claim lockless multi-host atomicity across network filesystems.
    """
    line, _already_present = _append_history_record(path, record, lock_path=lock_path, mode=mode, idempotent=idempotent)
    return line


def verify_handoff(
    *,
    version_file: Path,
    history_file: Path | None = None,
    prior_history_bytes: bytes | None = None,
    receipt_payload: dict | None = None,
) -> dict:
    """Validate generated metadata, append-only history integrity, and optional live/synthetic /api/version receipt."""
    checks = []
    current = load_current_file(version_file)
    checks.append("current_metadata_valid")
    is_starting = bool(current.get("deployed") and current["deployed"].get("outcome") == "starting")

    history_entries = []
    expected_deployed = current["deployed"]
    if is_starting:
        if history_file is None:
            raise VersionMetadataError("starting_handoff_requires_history", "starting launch metadata requires terminal history verification")
        if prior_history_bytes is not None:
            handle, _st = _open_regular_readonly(history_file, "history_file")
            try:
                prefix = handle.read(len(prior_history_bytes))
            finally:
                handle.close()
            if prefix != prior_history_bytes:
                raise VersionMetadataError("history_prefix_mutated", "append-only history prefix was modified")
            checks.append("history_append_only_prefix_preserved")
        history_entries = load_history_file(history_file)
        checks.append("history_file_valid")
        succeeded = [e for e in history_entries if e["deployed"]["outcome"] == "succeeded"]
        if not succeeded:
            raise VersionMetadataError("history_missing_succeeded", "history has no succeeded deployment record")
        latest = sorted(succeeded, key=lambda e: (e["_succeeded_dt"], e["sequence"]))[-1]
        for field in ("build_id", "channel", "personal", "oci", "rollback"):
            if latest[field] != current[field]:
                raise VersionMetadataError(f"handoff_mismatch_{field}", f"latest history {field} does not match current metadata")
        if latest["deployed"]["started_at"] != current["deployed"]["started_at"]:
            raise VersionMetadataError("handoff_mismatch_deployed", "latest history deployed.started_at does not match current starting metadata")
        matching = [e for e in history_entries if _matches_launch_identity(current, e)]
        if len(matching) != 1:
            raise VersionMetadataError("handoff_ambiguous_history", "starting launch identity must match exactly one terminal history record")
        if (
            latest["_started_dt"] is None
            or latest["_succeeded_dt"] is None
            or latest["_succeeded_dt"] < latest["_started_dt"]
            or latest["_ended_dt"] != latest["_succeeded_dt"]
        ):
            raise VersionMetadataError("invalid_deploy_interval", "terminal history timing ordering is invalid")
        expected_deployed = latest["deployed"]
        checks.append("history_matches_current")
        checks.append("starting_launch_terminal_history_verified")
    elif history_file is not None:
        if prior_history_bytes is not None:
            handle, _st = _open_regular_readonly(history_file, "history_file")
            try:
                prefix = handle.read(len(prior_history_bytes))
            finally:
                handle.close()
            if prefix != prior_history_bytes:
                raise VersionMetadataError("history_prefix_mutated", "append-only history prefix was modified")
            checks.append("history_append_only_prefix_preserved")
        history_entries = load_history_file(history_file)
        checks.append("history_file_valid")
        succeeded = [e for e in history_entries if e["deployed"]["outcome"] == "succeeded"]
        if not succeeded:
            raise VersionMetadataError("history_missing_succeeded", "history has no succeeded deployment record")
        latest = sorted(succeeded, key=lambda e: (e["_succeeded_dt"], e["sequence"]))[-1]
        for field in ("build_id", "channel", "personal", "oci", "deployed", "rollback"):
            if latest[field] != current[field]:
                raise VersionMetadataError(f"handoff_mismatch_{field}", f"latest history {field} does not match current metadata")
        checks.append("history_matches_current")

    if receipt_payload is not None:
        if not isinstance(receipt_payload, dict):
            raise VersionMetadataError("invalid_receipt", "receipt payload must be an object")
        if receipt_payload.get("status") != "ok" or receipt_payload.get("declared") is not True:
            raise VersionMetadataError("receipt_not_ok", "running server did not report status=ok declared=true")
        if receipt_payload.get("disclosure") != DISCLOSURE:
            raise VersionMetadataError("receipt_disclosure_mismatch", "unexpected disclosure boundary")
        if is_starting:
            receipt_history = receipt_payload.get("history")
            if not isinstance(receipt_history, dict) or receipt_history.get("status") != "ok":
                raise VersionMetadataError("receipt_history_not_ok", "running server receipt did not report healthy history")
            for field in ("build_id", "channel", "personal", "oci", "rollback"):
                if receipt_payload.get(field) != current[field]:
                    raise VersionMetadataError(f"receipt_mismatch_{field}", f"running server {field} does not match declared launch metadata")
            receipt_deployed = receipt_payload.get("deployed")
            if not isinstance(receipt_deployed, dict):
                raise VersionMetadataError("receipt_mismatch_deployed", "running server deployed block is missing")
            if receipt_deployed.get("outcome") != "succeeded":
                raise VersionMetadataError("receipt_not_terminal_success", "running server receipt must report terminal succeeded outcome for starting launch")
            if receipt_deployed != expected_deployed:
                raise VersionMetadataError("receipt_mismatch_deployed", "running server deployed timing does not match terminal history")
            checks.append("receipt_matches_declared_launch")
            checks.append("receipt_matches_terminal_success")
        else:
            for field in ("build_id", "channel", "personal", "oci", "deployed", "rollback"):
                if receipt_payload.get(field) != current[field]:
                    raise VersionMetadataError(f"receipt_mismatch_{field}", f"running server {field} does not match declared launch metadata")
            checks.append("receipt_matches_declared_launch")

    return {
        "ok": True,
        "build_id": current["build_id"],
        "channel": current["channel"],
        "history_count": len(history_entries),
        "checks": checks,
    }


def _parse_prs_arg(value: str | None) -> list[int]:
    if not value:
        return []
    out = []
    for piece in value.split(","):
        token = piece.strip()
        if not token:
            continue
        if not re.fullmatch(r"\d{1,8}", token):
            raise VersionMetadataError("invalid_included_prs", "PR numbers must be comma-separated positive integers")
        out.append(int(token))
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate, append, and validate Galpi launch version metadata (never calls git).")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_record_args(p, *, with_record_id: bool):
        if with_record_id:
            p.add_argument("--record-id", required=True)
        p.add_argument("--build-id", required=True)
        p.add_argument("--channel", choices=sorted(CHANNELS))
        p.add_argument("--full-sha")
        p.add_argument("--short-sha")
        p.add_argument("--previous-sha")
        p.add_argument("--included-prs", help="comma-separated positive PR numbers")
        p.add_argument("--oci-version")
        p.add_argument("--oci-revision")
        p.add_argument("--oci-digest")
        p.add_argument("--oci-created-at")
        p.add_argument("--oci-source")
        p.add_argument("--deploy-started-at", required=with_record_id)
        p.add_argument("--deploy-succeeded-at")
        p.add_argument("--deploy-ended-at", help="terminal time for a failed deployment attempt (aware ISO-8601)")
        p.add_argument("--deploy-outcome", choices=sorted(OUTCOMES if with_record_id else LAUNCH_OUTCOMES), default="succeeded")
        p.add_argument("--rollback", action="store_true")
        p.add_argument("--rollback-from-build-id")
        p.add_argument("--rollback-to-build-id")
        p.add_argument("--rollback-reason-code")

    gen = sub.add_parser("generate", help="Write validated launch metadata JSON atomically (owner-only 0600)")
    gen.add_argument("--out", type=Path, required=True)
    add_record_args(gen, with_record_id=False)

    app = sub.add_parser("append-history", help="Append one validated record to append-only history JSONL under exclusive deploy lock")
    app.add_argument("--history", type=Path, required=True)
    app.add_argument("--lock-file", type=Path, help="explicit exclusive lockfile path (default: sibling .<history>.lock)")
    app.add_argument("--idempotent", action="store_true", help="succeed without appending if record_id already exists with identical normalized full content")
    add_record_args(app, with_record_id=True)

    ver = sub.add_parser("verify-handoff", help="Validate launch metadata, history consistency, and optional /api/version receipt JSON")
    ver.add_argument("--version-file", type=Path, required=True)
    ver.add_argument("--history-file", type=Path)
    ver.add_argument("--receipt-file", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            record = build_record(
                build_id=args.build_id,
                channel=args.channel,
                full_sha=args.full_sha,
                short_sha=args.short_sha,
                previous_sha=args.previous_sha,
                included_prs=_parse_prs_arg(args.included_prs),
                oci_version=args.oci_version,
                oci_revision=args.oci_revision,
                oci_digest=args.oci_digest,
                oci_created_at=args.oci_created_at,
                oci_source=args.oci_source,
                deploy_started_at=args.deploy_started_at,
                deploy_succeeded_at=args.deploy_succeeded_at,
                deploy_ended_at=args.deploy_ended_at,
                deploy_outcome=args.deploy_outcome,
                is_rollback=args.rollback,
                rollback_from_build_id=args.rollback_from_build_id,
                rollback_to_build_id=args.rollback_to_build_id,
                rollback_reason_code=args.rollback_reason_code,
            )
            write_current_file(args.out, record)
            print(json.dumps({"ok": True, "build_id": record["build_id"]}, ensure_ascii=False))
            return 0
        if args.command == "append-history":
            record = build_record(
                record_id=args.record_id,
                build_id=args.build_id,
                channel=args.channel,
                full_sha=args.full_sha,
                short_sha=args.short_sha,
                previous_sha=args.previous_sha,
                included_prs=_parse_prs_arg(args.included_prs),
                oci_version=args.oci_version,
                oci_revision=args.oci_revision,
                oci_digest=args.oci_digest,
                oci_created_at=args.oci_created_at,
                oci_source=args.oci_source,
                deploy_started_at=args.deploy_started_at,
                deploy_succeeded_at=args.deploy_succeeded_at,
                deploy_ended_at=args.deploy_ended_at,
                deploy_outcome=args.deploy_outcome,
                is_rollback=args.rollback,
                rollback_from_build_id=args.rollback_from_build_id,
                rollback_to_build_id=args.rollback_to_build_id,
                rollback_reason_code=args.rollback_reason_code,
            )
            _line, already_present = _append_history_record(
                args.history,
                record,
                lock_path=args.lock_file,
                idempotent=args.idempotent,
            )
            out = {"ok": True, "record_id": record["record_id"], "build_id": record["build_id"]}
            if args.idempotent:
                out["already_present"] = already_present
            print(json.dumps(out, ensure_ascii=False))
            return 0
        receipt = None
        if args.receipt_file is not None:
            raw_bytes = _read_bounded_regular(args.receipt_file, MAX_CURRENT_BYTES, "receipt_file")
            try:
                raw_receipt = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as error:
                raise VersionMetadataError("receipt_file_encoding", "receipt file must be valid UTF-8") from error
            receipt = _parse_json_strict(raw_receipt, "receipt_file_json")
        result = verify_handoff(version_file=args.version_file, history_file=args.history_file, receipt_payload=receipt)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except VersionMetadataError as error:
        print(json.dumps({"ok": False, "code": error.code, "detail": error.detail}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
