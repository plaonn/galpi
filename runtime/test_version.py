"""Synthetic tests for launch-fixed version metadata, independent public OCI info, streaming append-only history,
honest transition/gap reconstruction, FIFO/symlink/0600/lock safety, authenticated read-only /api/version endpoints,
actual server.py subprocess entry point, and handoff CLI.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

from admin import hash_password, write_private
import version_info as vi

HERE = Path(__file__).parent
PASSWORD = "synthetic version test password"
SHA1 = "1111111111111111111111111111111111111111"
SHA2 = "2222222222222222222222222222222222222222"
SHA3 = "3333333333333333333333333333333333333333"
DIGEST1 = "sha256:" + "a" * 64


def register_tokens(folder: Path):
    write_private(folder / "tokens", f"elm:{hashlib.sha256(b'elm-synthetic-token').hexdigest()}\n")


class MetadataValidation(unittest.TestCase):
    def test_undeclared_launch_is_unknown_and_never_calls_git(self):
        with patch.object(subprocess, "run", side_effect=AssertionError("git must never run")), \
             patch.object(subprocess, "Popen", side_effect=AssertionError("git must never run")), \
             patch.object(subprocess, "check_output", side_effect=AssertionError("git must never run")):
            reg = vi.VersionRegistry.from_launch(environ={}, clock=lambda: 1798283112.0)
        payload = reg.current_payload()
        self.assertEqual(payload["status"], "unknown")
        self.assertFalse(payload["declared"])
        self.assertEqual(payload["source"], "none")
        self.assertIsNone(payload["build_id"])
        self.assertIsNone(payload["personal"])
        self.assertIsNone(payload["oci"])
        self.assertIsNone(payload["deployed"])
        self.assertEqual(payload["disclosure"], {"audience": "owner_session", "read_only": True, "runtime_git_lookup": False})
        self.assertEqual(payload["process_started_at"]["utc"], "2026-12-26T11:05:12Z")
        self.assertEqual(payload["process_started_at"]["kst"], "2026-12-26T20:05:12+09:00")
        self.assertEqual(payload["history"]["status"], "unavailable")
        history = reg.history_payload()
        self.assertEqual(history["status"], "unavailable")
        self.assertEqual(history["entries"], [])
        self.assertFalse(history["has_more"])

    def test_personal_and_oci_are_independent_and_not_fabricated(self):
        personal_only = vi.build_record(
            build_id="personal-20261226T110500Z-1111111",
            full_sha=SHA1,
            included_prs=[5, 6],
            deploy_started_at="2026-12-26T11:04:00Z",
            deploy_succeeded_at="2026-12-26T11:05:00Z",
        )
        self.assertEqual(personal_only["channel"], "personal")
        self.assertIsNone(personal_only["oci"])
        self.assertEqual(personal_only["personal"]["short_sha"], "1111111")

        oci_only = vi.build_record(
            build_id="oci-0.1.0-2222222",
            oci_version="0.1.0",
            oci_revision=SHA2,
            oci_digest=DIGEST1,
            oci_created_at="2026-12-26T10:00:00Z",
            oci_source="https://code.example/org/galpi",
        )
        self.assertEqual(oci_only["channel"], "public")
        self.assertIsNone(oci_only["personal"])
        self.assertEqual(oci_only["oci"]["version"], "0.1.0")
        self.assertEqual(oci_only["oci"]["digest"], DIGEST1)

        mixed = vi.build_record(
            build_id="mixed-20261226T111000Z-2222222",
            full_sha=SHA2,
            previous_sha=SHA1,
            included_prs=[7],
            oci_version="0.1.0",
            oci_revision=SHA1,
            oci_digest=DIGEST1,
        )
        self.assertEqual(mixed["channel"], "mixed")
        self.assertEqual(mixed["personal"]["full_sha"], SHA2)
        self.assertEqual(mixed["oci"]["revision"], SHA1)

    def test_utc_kst_conversion_across_midnight_boundary(self):
        dt = datetime(2026, 12, 26, 16, 30, 5, tzinfo=timezone.utc)
        ts = vi.format_timestamp(dt)
        self.assertEqual(ts["utc"], "2026-12-26T16:30:05Z")
        self.assertEqual(ts["kst"], "2026-12-27T01:30:05+09:00")
        parsed_kst = vi.parse_query_timestamp("2026-12-27 01:30:05")
        self.assertEqual(parsed_kst, dt)
        parsed_iso = vi.parse_query_timestamp("2026-12-27T01:30:05+09:00")
        self.assertEqual(parsed_iso, dt)

    def test_env_injection_and_fixed_launch_immutability(self):
        env = {
            "GALPI_BUILD_ID": "personal-env-1111111",
            "GALPI_COMMIT_SHA": SHA1,
            "GALPI_PREVIOUS_SHA": SHA2,
            "GALPI_INCLUDED_PRS": "5, 6, 7",
            "GALPI_DEPLOY_STARTED_AT": "2026-12-26T11:00:00Z",
            "GALPI_DEPLOY_SUCCEEDED_AT": "2026-12-26T11:01:00Z",
            "GALPI_OCI_VERSION": "0.2.0",
            "GALPI_OCI_DIGEST": DIGEST1,
        }
        reg = vi.VersionRegistry.from_launch(environ=env, clock=lambda: 1798283112.0)
        p = reg.current_payload()
        self.assertEqual(p["status"], "ok")
        self.assertEqual(p["source"], "env")
        self.assertEqual(p["channel"], "mixed")
        self.assertEqual(p["personal"]["included_prs"], [5, 6, 7])
        self.assertEqual(p["oci"]["version"], "0.2.0")

        with tempfile.TemporaryDirectory() as tmp:
            vfile = Path(tmp) / "version.json"
            vi.write_current_file(vfile, vi.build_record(build_id="build-a", full_sha=SHA1))
            reg_file = vi.VersionRegistry.from_launch(version_file=vfile, environ={}, clock=lambda: 1798283112.0)
            # Overwriting the file after startup must NOT change the running process's declared build.
            vi.write_current_file(vfile, vi.build_record(build_id="build-b", full_sha=SHA2))
            self.assertEqual(reg_file.current_payload()["build_id"], "build-a")
            self.assertEqual(reg_file.current_payload()["personal"]["full_sha"], SHA1)

    def test_bad_metadata_rejected_strictly_and_runtime_fails_safe(self):
        base = vi.build_record(build_id="build-1", full_sha=SHA1, deploy_started_at="2026-12-26T11:00:00Z", deploy_succeeded_at="2026-12-26T11:01:00Z")
        bad_cases = [
            base | {"extra_field": "secret"},
            base | {"schema_version": 2},
            base | {"build_id": "bad id with spaces"},
            base | {"personal": {"full_sha": "not-a-sha"}},
            base | {"personal": {"full_sha": SHA1, "short_sha": "2222222"}},
            base | {"personal": {"full_sha": SHA1, "included_prs": [True]}},
            base | {"personal": {"full_sha": SHA1, "included_prs": [5, 5]}},
            base | {"personal": {"full_sha": SHA1, "included_prs": [0]}},
            base | {"personal": {"full_sha": SHA1, "included_prs": list(range(1, 102))}},
            base | {"personal": None, "oci": None},
            base | {"oci": {"version": "0.1.0", "source": "https://user:pass@code.example/org/galpi"}},
            base | {"oci": {"version": "0.1.0", "source": "https://127.0.0.1/org/galpi"}},
            base | {"oci": {"digest": "md5:deadbeef"}},
            base | {"deployed": {"started_at": "2026-12-26T11:05:00Z", "succeeded_at": "2026-12-26T11:04:00Z"}},
            base | {"deployed": {"started_at": "2026-12-26T11:05:00", "succeeded_at": "2026-12-26T11:06:00Z"}},
            base | {"deployed": {"started_at": "2026-12-26T11:05:00Z", "succeeded_at": "2026-12-26T11:06:00Z", "outcome": "failed"}},
            base | {"deployed": {"started_at": "2026-12-26T11:05:00Z", "ended_at": "2026-12-26T11:04:00Z", "outcome": "failed"}},
            base | {"deployed": {"started_at": "2026-12-26T11:05:00Z", "succeeded_at": "2026-12-26T11:06:00Z", "ended_at": "2026-12-26T11:07:00Z", "outcome": "succeeded"}},
            base | {"rollback": {"is_rollback": False, "from_build_id": "build-0"}},
            base | {"rollback": {"is_rollback": "yes"}},
        ]
        for idx, case in enumerate(bad_cases):
            with self.subTest(case=idx), self.assertRaises(vi.VersionMetadataError):
                vi.validate_snapshot(case)

        with tempfile.TemporaryDirectory() as tmp:
            secret_dir = Path(tmp) / "private-host-path-secret"
            secret_dir.mkdir()
            oversized = secret_dir / "huge.json"
            oversized.write_text(" " * (vi.MAX_CURRENT_BYTES + 10), encoding="utf-8")
            with self.assertRaises(vi.VersionMetadataError) as ctx:
                vi.load_current_file(oversized)
            self.assertEqual(ctx.exception.code, "version_file_too_large")
            reg = vi.VersionRegistry.from_launch(version_file=oversized, environ={})
            payload = reg.current_payload()
            self.assertEqual(payload["status"], "invalid")
            self.assertFalse(payload["declared"])
            self.assertEqual(payload["reason"], "version_file_too_large")
            self.assertNotIn("private-host-path-secret", json.dumps(payload))

            nan_file = secret_dir / "nan.json"
            nan_file.write_text('{"schema_version": 1, "build_id": NaN}', encoding="utf-8")
            with self.assertRaises(vi.VersionMetadataError):
                vi.load_current_file(nan_file)

    def test_fifo_nonblocking_symlink_refusal_owner_only_mode_and_lock_serialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. FIFO with no writer must fail immediately without blocking.
            fifo = root / "pipe.json"
            os.mkfifo(fifo)
            t0 = time.monotonic()
            with self.assertRaises(vi.VersionMetadataError) as ctx_v:
                vi.load_current_file(fifo)
            self.assertEqual(ctx_v.exception.code, "version_file_not_regular")
            with self.assertRaises(vi.VersionMetadataError) as ctx_h:
                vi.load_history_file(fifo)
            self.assertEqual(ctx_h.exception.code, "history_file_not_regular")
            rec = vi.build_record(
                record_id="dep-fifo", build_id="b1", full_sha=SHA1,
                deploy_started_at="2026-12-26T10:00:00Z", deploy_succeeded_at="2026-12-26T10:01:00Z",
            )
            with self.assertRaises(vi.VersionMetadataError) as ctx_a:
                vi.append_history_record(fifo, rec)
            self.assertEqual(ctx_a.exception.code, "history_file_not_regular")
            self.assertLess(time.monotonic() - t0, 2.0)

            # 2. Owner-only 0600 permissions by default for current, history, and lock files.
            vfile = root / "version.json"
            hfile = root / "history.jsonl"
            vi.write_current_file(vfile, {k: v for k, v in rec.items() if k != "record_id"})
            vi.append_history_record(hfile, rec)
            self.assertEqual(stat.S_IMODE(vfile.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(hfile.stat().st_mode), 0o600)
            lockfile = root / ".history.jsonl.lock"
            self.assertTrue(lockfile.exists())
            self.assertEqual(stat.S_IMODE(lockfile.stat().st_mode), 0o600)

            # 3. Symlinks are refused on read and write.
            vlink = root / "vlink.json"
            hlink = root / "hlink.jsonl"
            vlink.symlink_to(vfile)
            hlink.symlink_to(hfile)
            with self.assertRaises(vi.VersionMetadataError) as ctx_sv:
                vi.load_current_file(vlink)
            self.assertEqual(ctx_sv.exception.code, "version_file_symlink_refused")
            with self.assertRaises(vi.VersionMetadataError) as ctx_sh:
                vi.load_history_file(hlink)
            self.assertEqual(ctx_sh.exception.code, "history_file_symlink_refused")
            with self.assertRaises(vi.VersionMetadataError) as ctx_sw:
                vi.write_current_file(vlink, {k: v for k, v in rec.items() if k != "record_id"})
            self.assertEqual(ctx_sw.exception.code, "version_file_symlink_refused")
            with self.assertRaises(vi.VersionMetadataError) as ctx_sa:
                vi.append_history_record(hlink, rec)
            self.assertEqual(ctx_sa.exception.code, "history_file_symlink_refused")

            # 4. Concurrent appends serialize cleanly under the exclusive lock without corruption.
            conc_hist = root / "concurrent.jsonl"
            base_time = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)

            def writer(i):
                st_at = (base_time + timedelta(minutes=i * 2)).isoformat().replace("+00:00", "Z")
                ok_at = (base_time + timedelta(minutes=i * 2 + 1)).isoformat().replace("+00:00", "Z")
                r = vi.build_record(
                    record_id=f"conc-{i:03d}", build_id=f"personal-c{i:03d}", full_sha=SHA1,
                    deploy_started_at=st_at, deploy_succeeded_at=ok_at,
                )
                vi.append_history_record(conc_hist, r)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(writer, range(16)))
            loaded = vi.load_history_file(conc_hist)
            self.assertEqual(len(loaded), 16)
            self.assertEqual({e["record_id"] for e in loaded}, {f"conc-{i:03d}" for i in range(16)})

    def test_unbounded_streaming_history_pagination_and_old_timestamp_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            hfile = Path(tmp) / "long-history.jsonl"
            vfile = Path(tmp) / "version.json"
            base = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            # Write 650 valid append-only records (> 500 records and > 256 KiB total) cleanly.
            lines = []
            last_rec = None
            for i in range(650):
                started = (base + timedelta(hours=i)).isoformat().replace("+00:00", "Z")
                succeeded = (base + timedelta(hours=i, minutes=1)).isoformat().replace("+00:00", "Z")
                rec = vi.build_record(
                    record_id=f"dep-{i + 1:04d}",
                    build_id=f"personal-b{i + 1:04d}",
                    full_sha=SHA1 if i % 2 == 0 else SHA2,
                    previous_sha=SHA2 if i % 2 == 0 else SHA1,
                    included_prs=[i + 1],
                    deploy_started_at=started,
                    deploy_succeeded_at=succeeded,
                )
                lines.append(vi._canonical_json(rec) + "\n")
                last_rec = rec
            hfile.write_text("".join(lines), encoding="utf-8")
            os.chmod(hfile, 0o600)
            self.assertGreater(hfile.stat().st_size, 256 * 1024)

            # Appending record #651 must succeed without hitting any fixed cap.
            started_651 = (base + timedelta(hours=650)).isoformat().replace("+00:00", "Z")
            succeeded_651 = (base + timedelta(hours=650, minutes=1)).isoformat().replace("+00:00", "Z")
            rec_651 = vi.build_record(
                record_id="dep-0651", build_id="personal-b0651", full_sha=SHA3, previous_sha=last_rec["personal"]["full_sha"],
                included_prs=[651], deploy_started_at=started_651, deploy_succeeded_at=succeeded_651,
            )
            vi.append_history_record(hfile, rec_651)
            vi.write_current_file(vfile, {k: v for k, v in rec_651.items() if k != "record_id"})

            reg = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={})
            # Default response is bounded (50 items), paginated newest-first.
            page1 = reg.history_payload()
            self.assertEqual(page1["status"], "ok")
            self.assertEqual(page1["count"], 651)
            self.assertEqual(page1["returned"], 50)
            self.assertTrue(page1["has_more"])
            self.assertEqual(page1["next_offset"], 50)
            self.assertEqual(page1["entries"][0]["record_id"], "dep-0651")
            self.assertEqual(page1["entries"][-1]["record_id"], "dep-0602")

            page2 = reg.history_payload(limit=100, offset=50)
            self.assertEqual(page2["returned"], 100)
            self.assertEqual(page2["entries"][0]["record_id"], "dep-0601")
            self.assertEqual(page2["next_offset"], 150)

            tail = reg.history_payload(limit=200, offset=600)
            self.assertEqual(tail["returned"], 51)
            self.assertFalse(tail["has_more"])
            self.assertIsNone(tail["next_offset"])
            self.assertEqual(tail["entries"][-1]["record_id"], "dep-0001")

            # Querying the very oldest timestamp (record #1, 650 deploys ago) reconstructs accurately.
            old_lookup = reg.history_payload(at="2025-01-01T00:15:00Z")["lookup"]
            self.assertEqual(old_lookup["match_status"], "verified_active")
            self.assertEqual(old_lookup["certainty"], "verified")
            self.assertEqual(old_lookup["snapshot"]["record_id"], "dep-0001")
            self.assertTrue(old_lookup["current_mismatch"])

            # Exceeding page limit fails closed.
            with self.assertRaises(vi.VersionMetadataError):
                reg.history_payload(limit=vi.MAX_HISTORY_PAGE_LIMIT + 1)

    def test_transitions_failed_ended_at_unknown_end_rollbacks_and_history_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            hfile = Path(tmp) / "history.jsonl"
            r1 = vi.build_record(
                record_id="dep-1", build_id="personal-v1", full_sha=SHA1, included_prs=[5],
                deploy_started_at="2026-12-26T10:00:00Z", deploy_succeeded_at="2026-12-26T10:01:00Z",
            )
            r2 = vi.build_record(
                record_id="dep-2", build_id="personal-v2", full_sha=SHA2, previous_sha=SHA1, included_prs=[6, 7],
                deploy_started_at="2026-12-26T11:00:00Z", deploy_succeeded_at="2026-12-26T11:01:30Z",
            )
            r3_fail_bounded = vi.build_record(
                record_id="dep-3-fail", build_id="personal-v3-bad", full_sha=SHA3, previous_sha=SHA2, included_prs=[8],
                deploy_started_at="2026-12-26T11:30:00Z", deploy_ended_at="2026-12-26T11:32:00Z", deploy_outcome="failed",
            )
            r4_fail_unbounded = vi.build_record(
                record_id="dep-4-fail-crash", build_id="personal-v4-crash", full_sha=SHA3, previous_sha=SHA2, included_prs=[9],
                deploy_started_at="2026-12-26T11:45:00Z", deploy_ended_at=None, deploy_outcome="failed",
            )
            r5_rb = vi.build_record(
                record_id="dep-5-rb", build_id="personal-v1-rb", full_sha=SHA1, previous_sha=SHA2, included_prs=[5],
                deploy_started_at="2026-12-26T12:00:00Z", deploy_succeeded_at="2026-12-26T12:00:45Z",
                is_rollback=True, rollback_from_build_id="personal-v2", rollback_to_build_id="personal-v1",
                rollback_reason_code="regression",
            )
            vi.append_history_record(hfile, r1)
            prefix_after_1 = hfile.read_bytes()
            vi.append_history_record(hfile, r2)
            vi.append_history_record(hfile, r3_fail_bounded)
            vi.append_history_record(hfile, r4_fail_unbounded)
            prefix_after_4 = hfile.read_bytes()
            vi.append_history_record(hfile, r5_rb)
            full_bytes = hfile.read_bytes()
            self.assertTrue(full_bytes.startswith(prefix_after_1))
            self.assertTrue(full_bytes.startswith(prefix_after_4))
            with self.assertRaises(vi.VersionMetadataError) as dup:
                vi.append_history_record(hfile, r5_rb)
            self.assertEqual(dup.exception.code, "duplicate_record_id")

            vfile = Path(tmp) / "version.json"
            vi.write_current_file(vfile, {k: v for k, v in r5_rb.items() if k != "record_id"})
            reg = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={})

            # Before earliest deployment.
            before = reg.history_payload(at="2026-12-26T09:59:59Z")["lookup"]
            self.assertEqual(before["match_status"], "before_history")
            self.assertEqual(before["certainty"], "unknown")
            self.assertIsNone(before["snapshot"])

            # During initial rollout of dep-1 before succeeded_at -> transition_uncertain.
            init_rollout = reg.history_payload(at="2026-12-26T10:00:30Z")["lookup"]
            self.assertEqual(init_rollout["match_status"], "transition_uncertain")
            self.assertEqual(init_rollout["certainty"], "uncertain")
            self.assertIsNone(init_rollout["snapshot"])
            self.assertEqual([r["build_id"] for r in init_rollout["overlapping_rollouts"]], ["personal-v1"])

            # Exact verified active start of dep-1 using KST string.
            at_1 = reg.history_payload(at="2026-12-26 19:01:00")["lookup"]
            self.assertEqual(at_1["match_status"], "verified_active")
            self.assertEqual(at_1["certainty"], "verified")
            self.assertEqual(at_1["snapshot"]["build_id"], "personal-v1")
            self.assertTrue(at_1["current_mismatch"])
            self.assertEqual(at_1["snapshot"]["interval"]["active_until"]["utc"], "2026-12-26T11:01:30Z")

            # During rollout of dep-2: MUST be transition_uncertain (does NOT falsely assert dep-1 or dep-2!).
            mid_rollout = reg.history_payload(at="2026-12-26T11:00:45Z")["lookup"]
            self.assertEqual(mid_rollout["match_status"], "transition_uncertain")
            self.assertEqual(mid_rollout["certainty"], "uncertain")
            self.assertIsNone(mid_rollout["snapshot"])
            self.assertEqual(mid_rollout["prior_active_snapshot"]["build_id"], "personal-v1")
            self.assertEqual([r["build_id"] for r in mid_rollout["overlapping_rollouts"]], ["personal-v2"])

            # Exact cutover of dep-2 -> verified_active.
            cutover_2 = reg.history_payload(at="2026-12-26T11:01:30Z")["lookup"]
            self.assertEqual(cutover_2["match_status"], "verified_active")
            self.assertEqual(cutover_2["snapshot"]["build_id"], "personal-v2")

            # Inside bounded failed attempt [11:30:00Z, 11:32:00Z] -> transition_uncertain with ended_at preserved.
            mid_fail = reg.history_payload(at="2026-12-26T11:31:15Z")["lookup"]
            self.assertEqual(mid_fail["match_status"], "transition_uncertain")
            self.assertEqual(mid_fail["certainty"], "uncertain")
            self.assertIsNone(mid_fail["snapshot"])
            self.assertEqual(mid_fail["prior_active_snapshot"]["build_id"], "personal-v2")
            self.assertEqual(mid_fail["overlapping_rollouts"][0]["deployed"]["ended_at"]["utc"], "2026-12-26T11:32:00Z")
            self.assertFalse(mid_fail["overlapping_rollouts"][0]["transition_end_unknown"])

            # Strictly after bounded failed attempt ended -> returns to verified_active on dep-2!
            after_fail = reg.history_payload(at="2026-12-26T11:35:00Z")["lookup"]
            self.assertEqual(after_fail["match_status"], "verified_active")
            self.assertEqual(after_fail["snapshot"]["build_id"], "personal-v2")

            # After unbounded failed attempt (ended_at=None) and before next succeeded deploy -> transition_uncertain with end_unknown=True.
            unbounded_fail = reg.history_payload(at="2026-12-26T11:50:00Z")["lookup"]
            self.assertEqual(unbounded_fail["match_status"], "transition_uncertain")
            self.assertEqual(unbounded_fail["certainty"], "uncertain")
            self.assertIsNone(unbounded_fail["snapshot"])
            self.assertTrue(unbounded_fail["overlapping_rollouts"][0]["transition_end_unknown"])

            # After rollback cutover -> verified_active on dep-5-rb (new rollback record).
            after_rb = reg.history_payload(at="2026-12-26T21:10:00+09:00")["lookup"]
            self.assertEqual(after_rb["match_status"], "verified_active")
            self.assertEqual(after_rb["snapshot"]["record_id"], "dep-5-rb")
            self.assertTrue(after_rb["snapshot"]["rollback"]["is_rollback"])
            self.assertFalse(after_rb["current_mismatch"])

            # Unrecorded history gap: running process has newer build_id not appended to history.jsonl.
            vfile_gap = Path(tmp) / "version-gap.json"
            vi.write_current_file(
                vfile_gap,
                vi.build_record(
                    build_id="personal-v99-unrecorded", full_sha=SHA3, previous_sha=SHA1,
                    deploy_started_at="2026-12-26T13:00:00Z", deploy_succeeded_at="2026-12-26T13:01:00Z",
                ),
            )
            reg_gap = vi.VersionRegistry.from_launch(version_file=vfile_gap, history_file=hfile, environ={})
            in_gap = reg_gap.history_payload(at="2026-12-26T13:05:00Z")["lookup"]
            self.assertEqual(in_gap["match_status"], "history_gap")
            self.assertEqual(in_gap["certainty"], "unknown")
            self.assertIsNone(in_gap["snapshot"])
            self.assertEqual(in_gap["prior_active_snapshot"]["record_id"], "dep-5-rb")
            self.assertEqual(in_gap["gap_reason"], "current_launch_unrecorded_in_history")
            # Earlier timestamp before gap is still verified_active.
            pre_gap = reg_gap.history_payload(at="2026-12-26T12:15:00Z")["lookup"]
            self.assertEqual(pre_gap["match_status"], "verified_active")
            self.assertEqual(pre_gap["snapshot"]["record_id"], "dep-5-rb")
            self.assertTrue(pre_gap["current_mismatch"])

            # Verify synthetic handoff succeeds and fails closed if prefix tampered.
            ok = vi.verify_handoff(version_file=vfile, history_file=hfile, prior_history_bytes=prefix_after_4)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["history_count"], 5)
            with self.assertRaises(vi.VersionMetadataError) as tampered:
                vi.verify_handoff(version_file=vfile, history_file=hfile, prior_history_bytes=b"tampered-prefix\n")
            self.assertEqual(tampered.exception.code, "history_prefix_mutated")


class SubprocessEntryPointAndHandoff(unittest.TestCase):
    def _spawn(self, data: Path, extra_args=(), extra_env=None):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://localhost:{port}"
        log_path = data / f"server-{port}.log"
        log = open(log_path, "w+")
        self.addCleanup(log.close)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GALPI_VERSION") and not k.startswith("GALPI_BUILD")
               and not k.startswith("GALPI_COMMIT") and not k.startswith("GALPI_OCI") and not k.startswith("GALPI_DEPLOY")
               and not k.startswith("GALPI_ROLLBACK") and not k.startswith("GALPI_PREVIOUS") and not k.startswith("GALPI_INCLUDED")}
        if extra_env:
            env.update(extra_env)
        proc = subprocess.Popen(
            [sys.executable, str(HERE / "server.py"), "--data", str(data), "serve",
             "--require-card-order", "v1", "--host-name", "localhost", "--port", str(port), *extra_args],
            stdout=log, stderr=log, env=env,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(url + "/login")
                return url
            except httpx.TransportError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError(log_path.read_text())
                time.sleep(0.05)

    def _login(self, url: str) -> httpx.Client:
        client = httpx.Client(base_url=url)
        self.addCleanup(client.close)
        r = client.post("/login", data={"password": PASSWORD})
        self.assertEqual(r.status_code, 303)
        client.headers["Cookie"] = r.headers["set-cookie"].split(";")[0]
        return client

    def test_real_server_entrypoint_declared_handoff_auth_pagination_and_disclosure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            data.mkdir()
            register_tokens(data)
            write_private(data / "web-password", hash_password(PASSWORD))

            meta_dir = root / "deploy-meta"
            vfile = meta_dir / "version.json"
            hfile = meta_dir / "history.jsonl"

            # Generate & append via actual CLI (including a failed attempt with --deploy-ended-at).
            gen = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "generate",
                 "--out", str(vfile),
                 "--build-id", "personal-20261226T110500Z-2222222",
                 "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                 "--deploy-started-at", "2026-12-26T11:04:00Z", "--deploy-succeeded-at", "2026-12-26T11:05:00Z"],
                capture_output=True, text=True, check=True,
            )
            self.assertTrue(json.loads(gen.stdout)["ok"])
            self.assertEqual(stat.S_IMODE(vfile.stat().st_mode), 0o600)
            subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "append-history",
                 "--history", str(hfile), "--record-id", "dep-001",
                 "--build-id", "personal-20261226T100000Z-1111111",
                 "--full-sha", SHA1, "--included-prs", "4",
                 "--deploy-started-at", "2026-12-26T09:59:00Z", "--deploy-succeeded-at", "2026-12-26T10:00:00Z"],
                capture_output=True, text=True, check=True,
            )
            subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "append-history",
                 "--history", str(hfile), "--record-id", "dep-002-fail",
                 "--build-id", "personal-20261226T103000Z-3333333",
                 "--full-sha", SHA3, "--previous-sha", SHA1, "--included-prs", "5",
                 "--deploy-outcome", "failed",
                 "--deploy-started-at", "2026-12-26T10:30:00Z", "--deploy-ended-at", "2026-12-26T10:32:00Z"],
                capture_output=True, text=True, check=True,
            )
            subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "append-history",
                 "--history", str(hfile), "--record-id", "dep-003",
                 "--build-id", "personal-20261226T110500Z-2222222",
                 "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                 "--deploy-started-at", "2026-12-26T11:04:00Z", "--deploy-succeeded-at", "2026-12-26T11:05:00Z"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(stat.S_IMODE(hfile.stat().st_mode), 0o600)

            url = self._spawn(data, ["--version-file", str(vfile), "--version-history-file", str(hfile)])

            # Disclosure boundary: unauthenticated /api/version, /api/version/history, /login, static files leak nothing.
            self.assertEqual(httpx.get(url + "/api/version").status_code, 401)
            self.assertEqual(httpx.get(url + "/api/version/history").status_code, 401)
            self.assertEqual(httpx.get(url + "/api/version", headers={"Host": "evil.example"}).status_code, 421)
            for public_path in ("/login", "/ui.js", "/ui.css", "/app.webmanifest"):
                body = httpx.get(url + public_path).text
                self.assertNotIn("personal-20261226T110500Z-2222222", body)
                self.assertNotIn(SHA2, body)
                self.assertNotIn("deploy-meta", body)

            client = self._login(url)
            self.assertEqual(client.post("/api/version", headers={"Origin": url}, json={}).status_code, 404)
            self.assertEqual(client.post("/api/version/history", headers={"Origin": url}, json={}).status_code, 404)
            self.assertEqual(client.get("/api/version/other").status_code, 404)

            r = client.get("/api/version")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertIn("etag", r.headers)
            self.assertEqual(client.get("/api/version", headers={"If-None-Match": r.headers["etag"]}).status_code, 304)
            receipt = r.json()
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["build_id"], "personal-20261226T110500Z-2222222")
            self.assertIsNone(receipt["oci"])
            self.assertNotIn("deploy-meta", json.dumps(receipt))

            # Pagination via limit & offset over HTTP.
            p1 = client.get("/api/version/history", params={"limit": "2", "offset": "0"}).json()
            self.assertEqual((p1["count"], p1["returned"], p1["has_more"], p1["next_offset"]), (3, 2, True, 2))
            p2 = client.get("/api/version/history", params={"limit": "2", "offset": "2"}).json()
            self.assertEqual((p2["returned"], p2["has_more"], p2["entries"][0]["record_id"]), (1, False, "dep-001"))

            # Verified active historical lookup.
            h_res = client.get("/api/version/history", params={"at": "2026-12-26T19:15:00+09:00"}).json()
            self.assertEqual(h_res["lookup"]["match_status"], "verified_active")
            self.assertEqual(h_res["lookup"]["snapshot"]["build_id"], "personal-20261226T100000Z-1111111")
            self.assertTrue(h_res["lookup"]["current_mismatch"])

            # Transition-uncertain lookup during failed deploy window [10:30Z, 10:32Z] = [19:30 KST, 19:32 KST].
            f_res = client.get("/api/version/history", params={"at": "2026-12-26 19:31:00"}).json()
            self.assertEqual(f_res["lookup"]["match_status"], "transition_uncertain")
            self.assertEqual(f_res["lookup"]["certainty"], "uncertain")
            self.assertIsNone(f_res["lookup"]["snapshot"])
            self.assertEqual(f_res["lookup"]["prior_active_snapshot"]["build_id"], "personal-20261226T100000Z-1111111")

            bad_at = client.get("/api/version/history", params={"at": "not-a-timestamp"})
            self.assertEqual(bad_at.status_code, 400)
            self.assertNotIn("not-a-timestamp", bad_at.text)
            self.assertEqual(client.get("/api/version/history", params={"limit": "999"}).status_code, 400)

            # Verify handoff CLI with actual server receipt JSON.
            receipt_file = meta_dir / "receipt.json"
            receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
            ver = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "verify-handoff",
                 "--version-file", str(vfile), "--history-file", str(hfile), "--receipt-file", str(receipt_file)],
                capture_output=True, text=True, check=True,
            )
            ver_json = json.loads(ver.stdout)
            self.assertTrue(ver_json["ok"])
            self.assertIn("receipt_matches_declared_launch", ver_json["checks"])

            bad_receipt = meta_dir / "bad-receipt.json"
            bad_receipt.write_text(json.dumps(receipt | {"build_id": "forged-build"}), encoding="utf-8")
            fail = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "verify-handoff",
                 "--version-file", str(vfile), "--history-file", str(hfile), "--receipt-file", str(bad_receipt)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(fail.returncode, 0)
            self.assertEqual(json.loads(fail.stderr)["code"], "receipt_mismatch_build_id")

    def test_real_server_entrypoint_old_launch_without_version_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            register_tokens(data)
            write_private(data / "web-password", hash_password(PASSWORD))
            url = self._spawn(data)
            client = self._login(url)
            v = client.get("/api/version").json()
            self.assertEqual(v["status"], "unknown")
            self.assertFalse(v["declared"])
            self.assertIsNone(v["build_id"])
            self.assertIsNone(v["oci"])
            self.assertEqual(v["history"]["status"], "unavailable")
            h = client.get("/api/version/history").json()
            self.assertEqual(h["status"], "unavailable")
            self.assertEqual(h["entries"], [])


if __name__ == "__main__":
    unittest.main()
