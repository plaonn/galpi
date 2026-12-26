"""Launch-fixed operational snapshot metadata, independent public OCI metadata, and append-only deployment history.

Never invokes git, never inspects .git, never queries remote repositories or main, and never fabricates
a release version or past deployments. Launch metadata is fixed once when the process starts; if none is
declared (such as an older launch command), the runtime fails safe with status="unknown".
"""

import argparse
from datetime import datetime, timedelta, timezone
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
MAX_HISTORY_BYTES = 256 * 1024
MAX_HISTORY_LINE_BYTES = 4 * 1024
MAX_HISTORY_RECORDS = 500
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

CURRENT_KEYS = frozenset({"schema_version", "build_id", "channel", "personal", "oci", "deployed", "rollback"})
HISTORY_KEYS = CURRENT_KEYS | frozenset({"record_id"})
PERSONAL_KEYS = frozenset({"full_sha", "short_sha", "previous_sha", "included_prs"})
OCI_KEYS = frozenset({"version", "revision", "digest", "created_at", "source"})
DEPLOYED_KEYS = frozenset({"started_at", "succeeded_at", "outcome"})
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


def _validate_deployed(raw, *, required: bool) -> tuple[dict | None, datetime | None, datetime | None]:
    if raw is None:
        if required:
            raise VersionMetadataError("missing_deployed", "deployed timing block is required")
        return None, None, None
    _check_keys(raw, DEPLOYED_KEYS, "deployed")
    started_raw = raw.get("started_at")
    succeeded_raw = raw.get("succeeded_at")
    outcome = raw.get("outcome", "succeeded")
    if outcome not in OUTCOMES:
        raise VersionMetadataError("invalid_deploy_outcome", "outcome must be succeeded or failed")
    started_dt = _parse_iso_aware(started_raw, "deploy_started_at") if started_raw is not None else None
    succeeded_dt = _parse_iso_aware(succeeded_raw, "deploy_succeeded_at") if succeeded_raw is not None else None
    if required and started_dt is None:
        raise VersionMetadataError("missing_deploy_started_at", "deployed.started_at is required")
    if outcome == "failed" and succeeded_dt is not None:
        raise VersionMetadataError("failed_deploy_has_succeeded_at", "failed deployment must not set deployed.succeeded_at")
    if outcome == "succeeded" and required and succeeded_dt is None:
        raise VersionMetadataError("missing_deploy_succeeded_at", "deployed.succeeded_at is required for succeeded deployment")
    if started_dt is not None and succeeded_dt is not None and succeeded_dt < started_dt:
        raise VersionMetadataError("invalid_deploy_interval", "deployed.succeeded_at must not precede deployed.started_at")
    if started_dt is None and succeeded_dt is None:
        raise VersionMetadataError("empty_deployed", "deployed block requires started_at or succeeded_at")
    return (
        {
            "outcome": outcome,
            "started_at": format_timestamp(started_dt),
            "succeeded_at": format_timestamp(succeeded_dt),
        },
        started_dt,
        succeeded_dt,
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


def validate_snapshot(raw, *, require_record_id: bool = False, require_deployed: bool = False) -> tuple[dict, datetime | None, datetime | None]:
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
    deployed, started_dt, succeeded_dt = _validate_deployed(raw.get("deployed"), required=require_deployed)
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
    return out, started_dt, succeeded_dt


def _read_bounded_regular(path: Path, max_bytes: int, code_prefix: str) -> bytes:
    """Read a regular file up to max_bytes without following FIFOs/devices or loading unbounded data."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError as error:
        raise VersionMetadataError(f"{code_prefix}_not_found", "metadata file does not exist") from error
    except OSError as error:
        raise VersionMetadataError(f"{code_prefix}_unreadable", type(error).__name__) from error
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise VersionMetadataError(f"{code_prefix}_not_regular", "metadata path must be a regular file")
        if st.st_size > max_bytes:
            raise VersionMetadataError(f"{code_prefix}_too_large", f"exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    except OSError as error:
        raise VersionMetadataError(f"{code_prefix}_unreadable", type(error).__name__) from error
    finally:
        if fd >= 0:
            os.close(fd)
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
    snapshot, _, _ = validate_snapshot(parsed, require_record_id=False, require_deployed=False)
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
    if any(k in present for k in ("GALPI_DEPLOY_STARTED_AT", "GALPI_DEPLOY_SUCCEEDED_AT", "GALPI_DEPLOY_OUTCOME")):
        raw["deployed"] = {
            "started_at": present.get("GALPI_DEPLOY_STARTED_AT"),
            "succeeded_at": present.get("GALPI_DEPLOY_SUCCEEDED_AT"),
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
    snapshot, _, _ = validate_snapshot(raw, require_record_id=False, require_deployed=False)
    return snapshot


def load_history_file(path: Path) -> list[dict]:
    """Read and strictly validate an append-only NDJSON deployment history file and compute active intervals."""
    data = _read_bounded_regular(path, MAX_HISTORY_BYTES, "history_file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise VersionMetadataError("history_file_encoding", "history file must be valid UTF-8") from error
    lines = text.splitlines()
    parsed_rows = []
    seen_ids = set()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > MAX_HISTORY_LINE_BYTES:
            raise VersionMetadataError("history_line_too_large", f"line {index + 1} exceeds {MAX_HISTORY_LINE_BYTES} bytes")
        if len(parsed_rows) >= MAX_HISTORY_RECORDS:
            raise VersionMetadataError("history_too_many_records", f"exceeds {MAX_HISTORY_RECORDS} records")
        obj = _parse_json_strict(line, "history_file_json")
        snap, started_dt, succeeded_dt = validate_snapshot(obj, require_record_id=True, require_deployed=True)
        if snap["record_id"] in seen_ids:
            raise VersionMetadataError("duplicate_record_id", "history contains duplicate record_id")
        seen_ids.add(snap["record_id"])
        parsed_rows.append((index, snap, started_dt, succeeded_dt))

    # Compute exact half-open active intervals [active_from, active_until) for succeeded deployments.
    succeeded_order = sorted(
        [(idx, snap, started_dt, succeeded_dt) for idx, snap, started_dt, succeeded_dt in parsed_rows if snap["deployed"]["outcome"] == "succeeded"],
        key=lambda row: (row[3], row[0]),
    )
    intervals = {}
    for pos, (idx, _snap, _started_dt, succeeded_dt) in enumerate(succeeded_order):
        until_dt = succeeded_order[pos + 1][3] if pos + 1 < len(succeeded_order) else None
        intervals[idx] = (succeeded_dt, until_dt)

    enriched = []
    for idx, snap, started_dt, succeeded_dt in parsed_rows:
        active_from, active_until = intervals.get(idx, (None, None))
        entry = dict(snap)
        entry["sequence"] = len(enriched) + 1
        entry["interval"] = {
            "active_from": format_timestamp(active_from),
            "active_until": format_timestamp(active_until),
            "is_latest_active": active_from is not None and active_until is None,
        }
        entry["_started_dt"] = started_dt
        entry["_succeeded_dt"] = succeeded_dt
        entry["_active_from_dt"] = active_from
        entry["_active_until_dt"] = active_until
        enriched.append(entry)
    return enriched


def _public_entry(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def reconstruct_at(entries: list[dict], target_dt: datetime, current_build_id: str | None = None) -> dict:
    """Reconstruct the active deployed snapshot and any overlapping rollout window at target_dt."""
    matched = None
    overlapping_rollouts = []
    for entry in entries:
        started_dt = entry["_started_dt"]
        succeeded_dt = entry["_succeeded_dt"]
        active_from = entry["_active_from_dt"]
        active_until = entry["_active_until_dt"]
        if active_from is not None and active_from <= target_dt and (active_until is None or target_dt < active_until):
            matched = entry
        if started_dt is not None:
            window_end = succeeded_dt if succeeded_dt is not None else started_dt
            if started_dt <= target_dt <= window_end:
                overlapping_rollouts.append(_public_entry(entry))

    if not entries:
        match_status = "history_empty"
    elif matched is not None:
        match_status = "matched"
    else:
        match_status = "before_history"

    matched_public = _public_entry(matched) if matched else None
    current_mismatch = bool(matched_public and current_build_id and matched_public["build_id"] != current_build_id)
    return {
        "queried_at": format_timestamp(target_dt),
        "match_status": match_status,
        "snapshot": matched_public,
        "overlapping_rollouts": overlapping_rollouts,
        "current_build_id": current_build_id,
        "current_mismatch": current_mismatch,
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

    def _read_history(self) -> tuple[str, list[dict], str | None]:
        if self._history_path is None:
            return "unavailable", [], "not_configured"
        if not self._history_path.exists():
            return "unavailable", [], "history_file_not_found"
        try:
            entries = load_history_file(self._history_path)
            return "ok", entries, None
        except VersionMetadataError as error:
            print(f"version history not used: {error.code}", file=sys.stderr)
            return "invalid", [], error.code

    def current_payload(self) -> dict:
        history_status, entries, history_reason = self._read_history()
        snap = self.snapshot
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
            "deployed": snap["deployed"] if snap else None,
            "rollback": snap["rollback"] if snap else None,
            "process_started_at": format_timestamp(self.process_started_at),
            "history": {
                "status": history_status,
                "count": len(entries),
                "reason": history_reason,
            },
            "disclosure": dict(DISCLOSURE),
        }

    def history_payload(self, *, at: str | None = None, limit: int | None = None) -> dict:
        target_dt = parse_query_timestamp(at) if at not in (None, "") else None
        if limit is not None:
            if type(limit) is not int or limit < 1 or limit > MAX_HISTORY_RECORDS:
                raise VersionMetadataError("invalid_limit", f"limit must be 1..{MAX_HISTORY_RECORDS}")
        history_status, entries, history_reason = self._read_history()
        current_build_id = self.snapshot["build_id"] if self.snapshot else None
        ordered = [_public_entry(e) for e in reversed(entries)]
        if limit is not None:
            ordered = ordered[:limit]
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": history_status,
            "reason": history_reason,
            "count": len(entries),
            "returned": len(ordered),
            "append_only": True,
            "current_build_id": current_build_id,
            "entries": ordered,
            "disclosure": dict(DISCLOSURE),
        }
        if target_dt is not None:
            if history_status == "ok":
                payload["lookup"] = reconstruct_at(entries, target_dt, current_build_id=current_build_id)
            else:
                payload["lookup"] = {
                    "queried_at": format_timestamp(target_dt),
                    "match_status": "history_unavailable" if history_status == "unavailable" else "history_invalid",
                    "snapshot": None,
                    "overlapping_rollouts": [],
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
    if deploy_started_at is not None or deploy_succeeded_at is not None:
        raw["deployed"] = {
            "started_at": deploy_started_at,
            "succeeded_at": deploy_succeeded_at,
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
    # Validate strictly, then emit canonical storage form (ISO UTC strings for timestamps).
    snap, started_dt, succeeded_dt = validate_snapshot(raw, require_record_id=record_id is not None, require_deployed=record_id is not None)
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
            }
            if snap["deployed"]
            else None
        ),
        "rollback": snap["rollback"],
    }
    if record_id is not None:
        stored["record_id"] = snap["record_id"]
    return stored


def write_current_file(path: Path, record: dict) -> bytes:
    """Validate and atomically write a current version metadata JSON file."""
    validate_snapshot(record, require_record_id=False, require_deployed=False)
    encoded = (_canonical_json(record) + "\n").encode("utf-8")
    if len(encoded) > MAX_CURRENT_BYTES:
        raise VersionMetadataError("version_file_too_large", f"exceeds {MAX_CURRENT_BYTES} byte limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".version-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return encoded


def append_history_record(path: Path, record: dict) -> bytes:
    """Validate and append one immutable record to an append-only NDJSON history file (never rewrites prior lines)."""
    snap, _, _ = validate_snapshot(record, require_record_id=True, require_deployed=True)
    line = (_canonical_json(record) + "\n").encode("utf-8")
    if len(line) > MAX_HISTORY_LINE_BYTES:
        raise VersionMetadataError("history_line_too_large", f"exceeds {MAX_HISTORY_LINE_BYTES} bytes")
    existing_size = 0
    existing_entries = []
    if path.exists():
        existing_bytes = _read_bounded_regular(path, MAX_HISTORY_BYTES, "history_file")
        existing_size = len(existing_bytes)
        existing_entries = load_history_file(path)
        if existing_bytes and not existing_bytes.endswith(b"\n"):
            raise VersionMetadataError("history_missing_newline", "existing history file must end with newline")
        if any(e["record_id"] == snap["record_id"] for e in existing_entries):
            raise VersionMetadataError("duplicate_record_id", f"record_id {snap['record_id']} already exists")
    if len(existing_entries) + 1 > MAX_HISTORY_RECORDS:
        raise VersionMetadataError("history_too_many_records", f"exceeds {MAX_HISTORY_RECORDS} records")
    if existing_size + len(line) > MAX_HISTORY_BYTES:
        raise VersionMetadataError("history_file_too_large", f"exceeds {MAX_HISTORY_BYTES} byte limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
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

    history_entries = []
    if history_file is not None:
        raw_history = _read_bounded_regular(history_file, MAX_HISTORY_BYTES, "history_file")
        if prior_history_bytes is not None and not raw_history.startswith(prior_history_bytes):
            raise VersionMetadataError("history_prefix_mutated", "append-only history prefix was modified")
        if prior_history_bytes is not None:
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
        p.add_argument("--deploy-outcome", choices=sorted(OUTCOMES), default="succeeded")
        p.add_argument("--rollback", action="store_true")
        p.add_argument("--rollback-from-build-id")
        p.add_argument("--rollback-to-build-id")
        p.add_argument("--rollback-reason-code")

    gen = sub.add_parser("generate", help="Write validated launch metadata JSON atomically")
    gen.add_argument("--out", type=Path, required=True)
    add_record_args(gen, with_record_id=False)

    app = sub.add_parser("append-history", help="Append one validated record to append-only history JSONL")
    app.add_argument("--history", type=Path, required=True)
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
                deploy_outcome=args.deploy_outcome,
                is_rollback=args.rollback,
                rollback_from_build_id=args.rollback_from_build_id,
                rollback_to_build_id=args.rollback_to_build_id,
                rollback_reason_code=args.rollback_reason_code,
            )
            append_history_record(args.history, record)
            print(json.dumps({"ok": True, "record_id": record["record_id"], "build_id": record["build_id"]}, ensure_ascii=False))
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
