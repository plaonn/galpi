"""Synthetic tests for launch-fixed version metadata, independent public OCI info, append-only history,
authenticated read-only /api/version endpoints, actual server.py subprocess entry point, and handoff CLI.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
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

    def test_append_only_history_intervals_rollbacks_and_reconstruction(self):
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
            r3_fail = vi.build_record(
                record_id="dep-3-fail", build_id="personal-v3-bad", full_sha=SHA3, previous_sha=SHA2, included_prs=[8],
                deploy_started_at="2026-12-26T11:30:00Z", deploy_succeeded_at=None, deploy_outcome="failed",
            )
            r4_rb = vi.build_record(
                record_id="dep-4-rb", build_id="personal-v1-rb", full_sha=SHA1, previous_sha=SHA2, included_prs=[5],
                deploy_started_at="2026-12-26T12:00:00Z", deploy_succeeded_at="2026-12-26T12:00:45Z",
                is_rollback=True, rollback_from_build_id="personal-v2", rollback_to_build_id="personal-v1",
                rollback_reason_code="regression",
            )
            vi.append_history_record(hfile, r1)
            prefix_after_1 = hfile.read_bytes()
            vi.append_history_record(hfile, r2)
            vi.append_history_record(hfile, r3_fail)
            prefix_after_3 = hfile.read_bytes()
            vi.append_history_record(hfile, r4_rb)
            full_bytes = hfile.read_bytes()
            # Strictly append-only: earlier bytes never rewritten.
            self.assertTrue(full_bytes.startswith(prefix_after_1))
            self.assertTrue(full_bytes.startswith(prefix_after_3))
            # Duplicate record_id rejected.
            with self.assertRaises(vi.VersionMetadataError) as dup:
                vi.append_history_record(hfile, r4_rb)
            self.assertEqual(dup.exception.code, "duplicate_record_id")

            vfile = Path(tmp) / "version.json"
            current_rec = {k: v for k, v in r4_rb.items() if k != "record_id"}
            vi.write_current_file(vfile, current_rec)
            reg = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={})

            # Before earliest deployment.
            before = reg.history_payload(at="2026-12-26T09:59:59Z")["lookup"]
            self.assertEqual(before["match_status"], "before_history")
            self.assertIsNone(before["snapshot"])

            # Exact start of dep-1 using KST string.
            at_1 = reg.history_payload(at="2026-12-26 19:01:00")["lookup"]
            self.assertEqual(at_1["match_status"], "matched")
            self.assertEqual(at_1["snapshot"]["build_id"], "personal-v1")
            self.assertTrue(at_1["current_mismatch"])
            self.assertEqual(at_1["snapshot"]["interval"]["active_until"]["utc"], "2026-12-26T11:01:30Z")

            # During rollout of dep-2: dep-1 is still active AND dep-2 is reported as overlapping rollout.
            mid_rollout = reg.history_payload(at="2026-12-26T11:00:45Z")["lookup"]
            self.assertEqual(mid_rollout["snapshot"]["build_id"], "personal-v1")
            self.assertEqual([r["build_id"] for r in mid_rollout["overlapping_rollouts"]], ["personal-v2"])

            # Exact cutover of dep-2: half-open [start, end) switches to dep-2.
            cutover_2 = reg.history_payload(at="2026-12-26T11:01:30Z")["lookup"]
            self.assertEqual(cutover_2["snapshot"]["build_id"], "personal-v2")

            # Failed deploy does not replace active dep-2 interval, but appears as overlapping rollout at its start time.
            at_fail = reg.history_payload(at="2026-12-26T11:30:00Z")["lookup"]
            self.assertEqual(at_fail["snapshot"]["build_id"], "personal-v2")
            self.assertEqual([r["build_id"] for r in at_fail["overlapping_rollouts"]], ["personal-v3-bad"])

            # After rollback: matches new rollback record dep-4-rb, not rewritten dep-1.
            after_rb = reg.history_payload(at="2026-12-26T21:10:00+09:00")["lookup"]
            self.assertEqual(after_rb["snapshot"]["record_id"], "dep-4-rb")
            self.assertTrue(after_rb["snapshot"]["rollback"]["is_rollback"])
            self.assertFalse(after_rb["current_mismatch"])

            # Verify synthetic handoff succeeds and fails closed if prefix tampered.
            ok = vi.verify_handoff(version_file=vfile, history_file=hfile, prior_history_bytes=prefix_after_3)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["history_count"], 4)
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

    def test_real_server_entrypoint_declared_handoff_auth_and_disclosure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            data.mkdir()
            register_tokens(data)
            write_private(data / "web-password", hash_password(PASSWORD))

            meta_dir = root / "deploy-meta"
            vfile = meta_dir / "version.json"
            hfile = meta_dir / "history.jsonl"

            # Generate & append via actual CLI (synthetic handoff flow).
            gen = subprocess.run(
                [sys.executable, str(HERE / "version_info.py"), "generate",
                 "--out", str(vfile),
                 "--build-id", "personal-20261226T110500Z-2222222",
                 "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                 "--deploy-started-at", "2026-12-26T11:04:00Z", "--deploy-succeeded-at", "2026-12-26T11:05:00Z"],
                capture_output=True, text=True, check=True,
            )
            self.assertTrue(json.loads(gen.stdout)["ok"])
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
                 "--history", str(hfile), "--record-id", "dep-002",
                 "--build-id", "personal-20261226T110500Z-2222222",
                 "--full-sha", SHA2, "--previous-sha", SHA1, "--included-prs", "5,6",
                 "--deploy-started-at", "2026-12-26T11:04:00Z", "--deploy-succeeded-at", "2026-12-26T11:05:00Z"],
                capture_output=True, text=True, check=True,
            )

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
            # Read-only: POST refused.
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

            # History + point-in-time reconstruction + invalid query handling.
            h_res = client.get("/api/version/history", params={"at": "2026-12-26T19:30:00+09:00"})
            self.assertEqual(h_res.status_code, 200)
            h_json = h_res.json()
            self.assertEqual(h_json["count"], 2)
            self.assertEqual(h_json["lookup"]["snapshot"]["build_id"], "personal-20261226T100000Z-1111111")
            self.assertTrue(h_json["lookup"]["current_mismatch"])
            bad_at = client.get("/api/version/history", params={"at": "not-a-timestamp"})
            self.assertEqual(bad_at.status_code, 400)
            self.assertNotIn("not-a-timestamp", bad_at.text)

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

            # Mutated receipt fails closed.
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
