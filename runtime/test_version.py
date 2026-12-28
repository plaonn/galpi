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

    def test_starting_launch_validation_and_never_allowed_in_history(self):
        starting = vi.build_record(
            build_id="personal-20261226T110500Z-2222222",
            full_sha=SHA2,
            previous_sha=SHA1,
            included_prs=[5, 6],
            deploy_started_at="2026-12-26T11:04:10Z",
            deploy_outcome="starting",
        )
        self.assertEqual(starting["deployed"]["outcome"], "starting")
        self.assertEqual(starting["deployed"]["started_at"], "2026-12-26T11:04:10Z")
        self.assertIsNone(starting["deployed"]["succeeded_at"])
        self.assertIsNone(starting["deployed"]["ended_at"])

        with tempfile.TemporaryDirectory() as tmp:
            vfile = Path(tmp) / "version.json"
            vi.write_current_file(vfile, starting)
            self.assertEqual(stat.S_IMODE(vfile.stat().st_mode), 0o600)
            loaded = vi.load_current_file(vfile)
            self.assertEqual(loaded["deployed"]["outcome"], "starting")
            self.assertEqual(loaded["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertIsNone(loaded["deployed"]["succeeded_at"])
            self.assertIsNone(loaded["deployed"]["ended_at"])

        env_reg = vi.VersionRegistry.from_launch(
            environ={
                "GALPI_BUILD_ID": "personal-env-start",
                "GALPI_COMMIT_SHA": SHA2,
                "GALPI_DEPLOY_OUTCOME": "starting",
                "GALPI_DEPLOY_STARTED_AT": "2026-12-26T11:04:10Z",
            },
            clock=lambda: 1798283112.0,
        )
        env_payload = env_reg.current_payload()
        self.assertEqual(env_payload["status"], "ok")
        self.assertEqual(env_payload["deployed"]["outcome"], "starting")
        self.assertIsNone(env_payload["deployed"]["succeeded_at"])
        self.assertIsNone(env_payload["deployed"]["ended_at"])

        # Invalid starting launch shapes must be rejected fail closed.
        bad_starting_cases = [
            starting | {"deployed": {"outcome": "starting"}},
            starting | {"deployed": {"outcome": "starting", "started_at": "2026-12-26T11:04:10"}},
            starting | {"deployed": {"outcome": "starting", "started_at": "2026-12-26T11:04:10Z", "succeeded_at": "2026-12-26T11:05:00Z"}},
            starting | {"deployed": {"outcome": "starting", "started_at": "2026-12-26T11:04:10Z", "ended_at": "2026-12-26T11:05:00Z"}},
        ]
        for idx, case in enumerate(bad_starting_cases):
            with self.subTest(bad_starting=idx), self.assertRaises(vi.VersionMetadataError):
                vi.validate_snapshot(case)

        with self.assertRaises(vi.VersionMetadataError):
            vi.build_record(build_id="b-bad", full_sha=SHA1, deploy_outcome="starting")

        # Never allow starting in terminal history (build_record, append_history_record, load_history_file, CLI).
        with self.assertRaises(vi.VersionMetadataError) as ctx_b:
            vi.build_record(
                record_id="dep-starting",
                build_id="b-start",
                full_sha=SHA1,
                deploy_started_at="2026-12-26T11:04:10Z",
                deploy_outcome="starting",
            )
        self.assertEqual(ctx_b.exception.code, "invalid_deploy_outcome")

        with tempfile.TemporaryDirectory() as tmp:
            hfile = Path(tmp) / "history.jsonl"
            raw_hist_starting = starting | {"record_id": "dep-starting"}
            with self.assertRaises(vi.VersionMetadataError) as ctx_a:
                vi.append_history_record(hfile, raw_hist_starting)
            self.assertEqual(ctx_a.exception.code, "invalid_deploy_outcome")
            self.assertFalse(hfile.exists())

            hfile.write_text(vi._canonical_json(raw_hist_starting) + "\n", encoding="utf-8")
            with self.assertRaises(vi.VersionMetadataError) as ctx_l:
                vi.load_history_file(hfile)
            self.assertEqual(ctx_l.exception.code, "invalid_deploy_outcome")

            cli_fail = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "append-history",
                 "--history", str(hfile), "--record-id", "dep-s", "--build-id", "b-s",
                 "--full-sha", SHA1, "--deploy-started-at", "2026-12-26T11:04:10Z",
                 "--deploy-outcome", "starting"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(cli_fail.returncode, 0)

    def test_starting_provisional_and_bounded_full_identity_projection_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vfile = root / "version.json"
            hfile = root / "history.jsonl"

            launch_kwargs = dict(
                build_id="mixed-20261226T110500Z-2222222",
                channel="mixed",
                full_sha=SHA2,
                short_sha="2222222",
                previous_sha=SHA1,
                included_prs=[5, 6],
                oci_version="0.2.0",
                oci_revision=SHA2,
                oci_digest=DIGEST1,
                oci_created_at="2026-12-26T11:00:00Z",
                oci_source="https://code.example/org/galpi",
                deploy_started_at="2026-12-26T11:04:10Z",
                is_rollback=True,
                rollback_from_build_id="mixed-prev",
                rollback_to_build_id="mixed-target",
                rollback_reason_code="regression",
            )
            starting_rec = vi.build_record(**launch_kwargs, deploy_outcome="starting")
            vi.write_current_file(vfile, starting_rec)
            reg = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={}, clock=lambda: 1798283112.0)

            # 1. Provisional state when history is absent.
            p0 = reg.current_payload()
            self.assertEqual(p0["status"], "ok")
            self.assertTrue(p0["declared"])
            self.assertEqual(p0["deployed"]["outcome"], "starting")
            self.assertEqual(p0["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertIsNone(p0["deployed"]["succeeded_at"])
            self.assertIsNone(p0["deployed"]["ended_at"])
            self.assertEqual(p0["history"]["status"], "unavailable")

            # Editing version.json after startup never alters frozen launch identity.
            vi.write_current_file(vfile, vi.build_record(build_id="other-build", full_sha=SHA3))
            self.assertEqual(reg.current_payload()["build_id"], launch_kwargs["build_id"])

            # 2. Mismatches on ANY single immutable identity field must fail closed (stay starting).
            mismatches = [
                ("build_id", launch_kwargs | {"build_id": "different-build"}),
                ("channel_oci", {k: v for k, v in launch_kwargs.items() if not k.startswith("oci_")} | {"channel": "personal"}),
                ("full_sha", launch_kwargs | {"full_sha": SHA3, "short_sha": "3333333"}),
                ("short_sha", launch_kwargs | {"short_sha": "22222222"}),
                ("previous_sha", launch_kwargs | {"previous_sha": SHA3}),
                ("included_prs", launch_kwargs | {"included_prs": [5]}),
                ("oci_version", launch_kwargs | {"oci_version": "0.2.1"}),
                ("rollback_reason", launch_kwargs | {"rollback_reason_code": "other"}),
                ("started_at", launch_kwargs | {"deploy_started_at": "2026-12-26T11:04:11Z"}),
            ]
            for idx, (label, kw) in enumerate(mismatches):
                with self.subTest(mismatch=label):
                    mh = root / f"mismatch-{idx}.jsonl"
                    rec = vi.build_record(record_id=f"mis-{idx}", **kw, deploy_succeeded_at="2026-12-26T11:05:00Z")
                    vi.append_history_record(mh, rec)
                    # Clone frozen starting snapshot into registry pointing at mh.
                    mreg = vi.VersionRegistry(
                        status="ok", snapshot=reg.snapshot, reason=None, source="file",
                        process_started_at=reg.process_started_at, history_path=mh,
                    )
                    mp = mreg.current_payload()
                    self.assertEqual(mp["history"]["status"], "ok")
                    self.assertEqual(mp["deployed"]["outcome"], "starting")
                    self.assertIsNone(mp["deployed"]["succeeded_at"])
                    self.assertIsNone(mp["deployed"]["ended_at"])

            # 3. Unique matching failed terminal record projects outcome="failed" honestly (never succeeded).
            h_fail = root / "fail.jsonl"
            fail_rec = vi.build_record(
                record_id="dep-fail-1", **launch_kwargs,
                deploy_outcome="failed", deploy_ended_at="2026-12-26T11:04:55Z",
            )
            vi.append_history_record(h_fail, fail_rec)
            reg_fail = vi.VersionRegistry(
                status="ok", snapshot=reg.snapshot, reason=None, source="file",
                process_started_at=reg.process_started_at, history_path=h_fail,
            )
            pf = reg_fail.current_payload()
            self.assertEqual(pf["deployed"]["outcome"], "failed")
            self.assertEqual(pf["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertIsNone(pf["deployed"]["succeeded_at"])
            self.assertEqual(pf["deployed"]["ended_at"]["utc"], "2026-12-26T11:04:55Z")
            # Frozen source snapshot remains unchanged.
            self.assertEqual(reg_fail.snapshot["deployed"]["outcome"], "starting")

            # 4. Unique matching succeeded terminal record (even with +09:00 started_at & later unrelated failed deploy)
            # projects actual completed time/outcome without mutating frozen identity.
            ok_rec = vi.build_record(
                record_id="dep-ok-1",
                **(launch_kwargs | {"deploy_started_at": "2026-12-26T20:04:10+09:00"}),
                deploy_succeeded_at="2026-12-26T11:05:00Z",
            )
            later_other_fail = vi.build_record(
                record_id="dep-other-fail",
                build_id="personal-next-attempt",
                full_sha=SHA3,
                previous_sha=SHA2,
                deploy_started_at="2026-12-26T12:00:00Z",
                deploy_ended_at="2026-12-26T12:01:00Z",
                deploy_outcome="failed",
            )
            vi.append_history_record(hfile, ok_rec)
            vi.append_history_record(hfile, later_other_fail)
            p_ok = reg.current_payload()
            self.assertEqual(p_ok["deployed"]["outcome"], "succeeded")
            self.assertEqual(p_ok["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertEqual(p_ok["deployed"]["succeeded_at"]["utc"], "2026-12-26T11:05:00Z")
            self.assertEqual(p_ok["deployed"]["ended_at"]["utc"], "2026-12-26T11:05:00Z")
            self.assertEqual(p_ok["build_id"], launch_kwargs["build_id"])
            self.assertEqual(reg.snapshot["deployed"]["outcome"], "starting")

            # 5. Ambiguous history (2 distinct record_ids matching same immutable identity) MUST fail closed to starting.
            dup_match = vi.build_record(
                record_id="dep-ok-2-ambiguous", **launch_kwargs,
                deploy_succeeded_at="2026-12-26T11:05:30Z",
            )
            vi.append_history_record(hfile, dup_match)
            p_ambig = reg.current_payload()
            self.assertEqual(p_ambig["history"]["status"], "ok")
            self.assertEqual(p_ambig["deployed"]["outcome"], "starting")
            self.assertIsNone(p_ambig["deployed"]["succeeded_at"])
            self.assertIsNone(p_ambig["deployed"]["ended_at"])

            # 6. Invalid/untrusted history (corrupt JSON, duplicate record_id, symlink) MUST fail closed to starting.
            h_bad = root / "bad.jsonl"
            h_bad.write_text(vi._canonical_json(ok_rec) + "\n{corrupt\n", encoding="utf-8")
            reg_bad = vi.VersionRegistry(
                status="ok", snapshot=reg.snapshot, reason=None, source="file",
                process_started_at=reg.process_started_at, history_path=h_bad,
            )
            p_bad = reg_bad.current_payload()
            self.assertEqual(p_bad["history"]["status"], "invalid")
            self.assertEqual(p_bad["deployed"]["outcome"], "starting")
            self.assertIsNone(p_bad["deployed"]["succeeded_at"])

            # 7. Legacy succeeded / failed launch files are completely unchanged (never projected from history).
            legacy_v = root / "legacy.json"
            legacy_rec = vi.build_record(
                build_id="legacy-v1", full_sha=SHA1,
                deploy_started_at="2026-12-26T09:00:00Z", deploy_succeeded_at="2026-12-26T09:01:00Z",
            )
            vi.write_current_file(legacy_v, legacy_rec)
            legacy_reg = vi.VersionRegistry.from_launch(version_file=legacy_v, history_file=hfile, environ={}, clock=lambda: 1798283112.0)
            lp = legacy_reg.current_payload()
            self.assertEqual(
                set(lp.keys()),
                {"schema_version", "status", "declared", "source", "reason", "build_id", "channel",
                 "personal", "oci", "deployed", "rollback", "process_started_at", "history", "disclosure"},
            )
            self.assertEqual(lp["deployed"]["outcome"], "succeeded")
            self.assertEqual(lp["deployed"]["succeeded_at"]["utc"], "2026-12-26T09:01:00Z")

    def test_append_history_intentional_idempotent_crash_retry_and_conflict_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hfile = root / "history.jsonl"
            rec = vi.build_record(
                record_id="dep-retry-001",
                build_id="personal-20261226T110500Z-2222222",
                full_sha=SHA2,
                previous_sha=SHA1,
                included_prs=[5, 6],
                deploy_started_at="2026-12-26T11:04:10Z",
                deploy_succeeded_at="2026-12-26T11:05:00Z",
            )
            vi.append_history_record(hfile, rec, idempotent=True)
            bytes_after_first = hfile.read_bytes()
            self.assertEqual(stat.S_IMODE(hfile.stat().st_mode), 0o600)

            # Default non-idempotent call still rejects duplicate record_id (no weakened check).
            with self.assertRaises(vi.VersionMetadataError) as non_idem:
                vi.append_history_record(hfile, rec)
            self.assertEqual(non_idem.exception.code, "duplicate_record_id")

            # Intentional idempotent retry with identical normalized full content (including KST offset + omitted rollback) succeeds with no rewrite/duplicate.
            equiv_raw = {
                "schema_version": 1,
                "record_id": "dep-retry-001",
                "build_id": "personal-20261226T110500Z-2222222",
                "personal": {
                    "full_sha": SHA2,
                    "previous_sha": SHA1,
                    "included_prs": [5, 6],
                },
                "oci": None,
                "deployed": {
                    "outcome": "succeeded",
                    "started_at": "2026-12-26T20:04:10+09:00",
                    "succeeded_at": "2026-12-26T20:05:00+09:00",
                },
            }
            vi.append_history_record(hfile, equiv_raw, idempotent=True)
            self.assertEqual(hfile.read_bytes(), bytes_after_first)
            self.assertEqual(len(vi.load_history_file(hfile)), 1)

            # Conflicting duplicate with same record_id must be rejected without implicit overwrite.
            conflicts = [
                vi.build_record(
                    record_id="dep-retry-001", build_id="personal-20261226T110500Z-2222222",
                    full_sha=SHA2, previous_sha=SHA1, included_prs=[5, 6],
                    deploy_started_at="2026-12-26T11:04:10Z", deploy_succeeded_at="2026-12-26T11:05:01Z",
                ),
                vi.build_record(
                    record_id="dep-retry-001", build_id="personal-20261226T110500Z-2222222",
                    full_sha=SHA2, previous_sha=SHA1, included_prs=[5],
                    deploy_started_at="2026-12-26T11:04:10Z", deploy_succeeded_at="2026-12-26T11:05:00Z",
                ),
                vi.build_record(
                    record_id="dep-retry-001", build_id="personal-20261226T110500Z-2222222",
                    full_sha=SHA2, previous_sha=SHA1, included_prs=[5, 6],
                    deploy_started_at="2026-12-26T11:04:10Z", deploy_ended_at="2026-12-26T11:05:00Z",
                    deploy_outcome="failed",
                ),
            ]
            for idx, bad in enumerate(conflicts):
                with self.subTest(conflict=idx), self.assertRaises(vi.VersionMetadataError) as c_err:
                    vi.append_history_record(hfile, bad, idempotent=True)
                self.assertEqual(c_err.exception.code, "conflicting_duplicate_record_id")
            self.assertEqual(hfile.read_bytes(), bytes_after_first)

            # Concurrent idempotent retries serialize cleanly under flock and produce exactly one entry.
            conc_same = root / "conc-same.jsonl"
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda _i: vi.append_history_record(conc_same, rec, idempotent=True), range(12)))
            self.assertEqual(len(vi.load_history_file(conc_same)), 1)

            # Corrupted trailing line after matching record_id still fails closed on idempotent retry.
            corrupt_h = root / "corrupt-after.jsonl"
            corrupt_h.write_bytes(bytes_after_first + b"{broken-json\n")
            with self.assertRaises(vi.VersionMetadataError) as corr_err:
                vi.append_history_record(corrupt_h, rec, idempotent=True)
            self.assertEqual(corr_err.exception.code, "history_file_json")

    def test_verify_handoff_starting_requires_exact_terminal_success_history_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vfile = root / "version.json"
            hfile = root / "history.jsonl"

            base_kw = dict(
                build_id="personal-20261226T110500Z-2222222",
                full_sha=SHA2,
                previous_sha=SHA1,
                included_prs=[5, 6],
                deploy_started_at="2026-12-26T11:04:10Z",
            )
            starting_rec = vi.build_record(**base_kw, deploy_outcome="starting")
            vi.write_current_file(vfile, starting_rec)

            # Without history_file, starting handoff must fail closed.
            with self.assertRaises(vi.VersionMetadataError) as no_h:
                vi.verify_handoff(version_file=vfile)
            self.assertEqual(no_h.exception.code, "starting_handoff_requires_history")

            # Seed prior build in history; starting build not yet recorded -> mismatch.
            r_prev = vi.build_record(
                record_id="dep-prev", build_id="personal-prev", full_sha=SHA1,
                deploy_started_at="2026-12-26T10:00:00Z", deploy_succeeded_at="2026-12-26T10:01:00Z",
            )
            vi.append_history_record(hfile, r_prev)
            prefix_before = hfile.read_bytes()

            reg = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={})
            provisional_receipt = reg.current_payload()
            self.assertEqual(provisional_receipt["deployed"]["outcome"], "starting")

            with self.assertRaises(vi.VersionMetadataError) as unrec:
                vi.verify_handoff(version_file=vfile, history_file=hfile, receipt_payload=provisional_receipt)
            self.assertEqual(unrec.exception.code, "handoff_mismatch_build_id")

            # History with only a matching failed record must fail closed.
            h_only_fail = root / "only-fail.jsonl"
            vi.append_history_record(
                h_only_fail,
                vi.build_record(record_id="dep-f", **base_kw, deploy_outcome="failed", deploy_ended_at="2026-12-26T11:04:50Z"),
            )
            with self.assertRaises(vi.VersionMetadataError) as only_fail:
                vi.verify_handoff(version_file=vfile, history_file=h_only_fail)
            self.assertEqual(only_fail.exception.code, "history_missing_succeeded")

            # History with matching build_id but wrong started_at must fail closed.
            h_wrong_start = root / "wrong-start.jsonl"
            vi.append_history_record(
                h_wrong_start,
                vi.build_record(
                    record_id="dep-ws",
                    **(base_kw | {"deploy_started_at": "2026-12-26T11:04:11Z"}),
                    deploy_succeeded_at="2026-12-26T11:05:00Z",
                ),
            )
            with self.assertRaises(vi.VersionMetadataError) as wrong_start:
                vi.verify_handoff(version_file=vfile, history_file=h_wrong_start)
            self.assertEqual(wrong_start.exception.code, "handoff_mismatch_deployed")

            # Append exact matching terminal success record to history.
            r_ok = vi.build_record(record_id="dep-ok", **base_kw, deploy_succeeded_at="2026-12-26T11:05:00Z")
            vi.append_history_record(hfile, r_ok)

            # Receipt still showing starting (e.g., fetched before append-history) must be rejected.
            with self.assertRaises(vi.VersionMetadataError) as stale_rcpt:
                vi.verify_handoff(version_file=vfile, history_file=hfile, receipt_payload=provisional_receipt)
            self.assertEqual(stale_rcpt.exception.code, "receipt_not_terminal_success")

            # Receipt with fabricated succeeded_at mismatching history must be rejected.
            live_receipt = reg.current_payload()
            forged_receipt = dict(live_receipt)
            forged_receipt["deployed"] = dict(live_receipt["deployed"], succeeded_at=vi.format_timestamp(datetime(2026, 12, 26, 11, 5, 1, tzinfo=timezone.utc)))
            with self.assertRaises(vi.VersionMetadataError) as forged:
                vi.verify_handoff(version_file=vfile, history_file=hfile, receipt_payload=forged_receipt)
            self.assertEqual(forged.exception.code, "receipt_mismatch_deployed")

            # Exact live receipt + prefix check succeeds cleanly!
            ok = vi.verify_handoff(
                version_file=vfile,
                history_file=hfile,
                prior_history_bytes=prefix_before,
                receipt_payload=live_receipt,
            )
            self.assertTrue(ok["ok"])
            self.assertIn("history_append_only_prefix_preserved", ok["checks"])
            self.assertIn("history_matches_current", ok["checks"])
            self.assertIn("receipt_matches_declared_launch", ok["checks"])

            # Ambiguous history (adding a second record matching same immutable identity) must fail closed.
            vi.append_history_record(
                hfile,
                vi.build_record(record_id="dep-ok-dup", **base_kw, deploy_succeeded_at="2026-12-26T11:05:10Z"),
            )
            with self.assertRaises(vi.VersionMetadataError) as ambig:
                vi.verify_handoff(version_file=vfile, history_file=hfile, receipt_payload=live_receipt)
            self.assertEqual(ambig.exception.code, "handoff_ambiguous_history")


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

    def test_real_server_entrypoint_starting_launch_single_restart_projection_idempotent_retry_and_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            data.mkdir()
            register_tokens(data)
            write_private(data / "web-password", hash_password(PASSWORD))

            meta_dir = root / "deploy-meta"
            vfile = meta_dir / "version.json"
            hfile = meta_dir / "history.jsonl"

            # Seed prior deployment in history.
            subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "append-history",
                 "--history", str(hfile), "--record-id", "dep-001",
                 "--build-id", "personal-20261226T100000Z-1111111",
                 "--full-sha", SHA1, "--included-prs", "4",
                 "--deploy-started-at", "2026-12-26T09:59:00Z", "--deploy-succeeded-at", "2026-12-26T10:00:00Z"],
                capture_output=True, text=True, check=True,
            )

            # Generate launch-only starting metadata BEFORE starting server (no premature succeeded_at!).
            gen = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "generate",
                 "--out", str(vfile),
                 "--build-id", "personal-20261226T110500Z-2222222",
                 "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                 "--deploy-outcome", "starting",
                 "--deploy-started-at", "2026-12-26T11:04:10Z"],
                capture_output=True, text=True, check=True,
            )
            self.assertTrue(json.loads(gen.stdout)["ok"])
            self.assertEqual(stat.S_IMODE(vfile.stat().st_mode), 0o600)

            # Single server launch with starting version.json.
            url = self._spawn(data, ["--version-file", str(vfile), "--version-history-file", str(hfile)])
            self.assertEqual(httpx.get(url + "/api/version").status_code, 401)
            client = self._login(url)
            self.assertEqual(client.post("/api/version", headers={"Origin": url}, json={}).status_code, 404)

            # Before append-history: provisional starting state, no fabricated succeeded_at.
            r1 = client.get("/api/version")
            self.assertEqual(r1.status_code, 200)
            etag1 = r1.headers["etag"]
            p1 = r1.json()
            self.assertEqual(p1["status"], "ok")
            self.assertEqual(p1["build_id"], "personal-20261226T110500Z-2222222")
            self.assertEqual(p1["deployed"]["outcome"], "starting")
            self.assertEqual(p1["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertIsNone(p1["deployed"]["succeeded_at"])
            self.assertIsNone(p1["deployed"]["ended_at"])

            # Verify-handoff must fail closed on provisional receipt before terminal history is appended.
            prov_receipt_file = meta_dir / "prov-receipt.json"
            prov_receipt_file.write_text(json.dumps(p1), encoding="utf-8")
            ver_fail = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "verify-handoff",
                 "--version-file", str(vfile), "--history-file", str(hfile), "--receipt-file", str(prov_receipt_file)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(ver_fail.returncode, 0)

            # Append terminal succeeded record + intentional idempotent crash retry (no duplicate line!).
            append_cmd = [
                sys.executable, str(HERE / "version_info.py"), "append-history",
                "--history", str(hfile), "--idempotent", "--record-id", "dep-002",
                "--build-id", "personal-20261226T110500Z-2222222",
                "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                "--deploy-started-at", "2026-12-26T11:04:10Z", "--deploy-succeeded-at", "2026-12-26T11:05:00Z",
            ]
            app1 = subprocess.run(append_cmd, capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(app1.stdout)["ok"])
            bytes_once = hfile.read_bytes()
            app2 = subprocess.run(append_cmd, capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(app2.stdout)["ok"])
            self.assertEqual(hfile.read_bytes(), bytes_once)
            self.assertEqual(stat.S_IMODE(hfile.stat().st_mode), 0o600)

            # Conflicting idempotent retry with same record_id must fail without mutating history.
            conflict_cmd = append_cmd[:-1] + ["2026-12-26T11:05:09Z"]
            conflict = subprocess.run(conflict_cmd, capture_output=True, text=True)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertEqual(json.loads(conflict.stderr)["code"], "conflicting_duplicate_record_id")
            self.assertEqual(hfile.read_bytes(), bytes_once)

            # WITHOUT restarting the server, /api/version projects actual completed time/outcome and updates ETag.
            r2 = client.get("/api/version", headers={"If-None-Match": etag1})
            self.assertEqual(r2.status_code, 200)
            self.assertNotEqual(r2.headers["etag"], etag1)
            receipt = r2.json()
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["build_id"], "personal-20261226T110500Z-2222222")
            self.assertEqual(receipt["deployed"]["outcome"], "succeeded")
            self.assertEqual(receipt["deployed"]["started_at"]["utc"], "2026-12-26T11:04:10Z")
            self.assertEqual(receipt["deployed"]["succeeded_at"]["utc"], "2026-12-26T11:05:00Z")
            self.assertEqual(receipt["deployed"]["ended_at"]["utc"], "2026-12-26T11:05:00Z")

            # Verify-handoff CLI succeeds with the exact post-history receipt (single launch, no second restart!).
            receipt_file = meta_dir / "receipt.json"
            receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
            ver_ok = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "verify-handoff",
                 "--version-file", str(vfile), "--history-file", str(hfile), "--receipt-file", str(receipt_file)],
                capture_output=True, text=True, check=True,
            )
            ver_json = json.loads(ver_ok.stdout)
            self.assertTrue(ver_json["ok"])
            self.assertIn("history_matches_current", ver_json["checks"])
            self.assertIn("receipt_matches_declared_launch", ver_json["checks"])


if __name__ == "__main__":
    unittest.main()
