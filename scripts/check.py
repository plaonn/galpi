"""Isolate synthetic checks from local configuration and split Linux CI by test ID."""

import argparse
from collections import Counter
import hashlib
import os
import importlib.metadata
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts" / "guard"
RUNTIME = ROOT / "runtime"
RECOVERY = {"test_backup", "test_exercise_and_trust", "test_journal", "test_look_restore", "test_recovery_gate",
            "test_restore_integration", "test_review_repros", "test_unified_backup_ops"}
HTTP = {"test_drop_proof", "test_f3", "test_files", "test_generations", "test_guards",
        "test_latency", "test_look_proposals", "test_looks", "test_mobile_diag", "test_oauth", "test_preissued", "test_reader", "test_registration",
        "test_server", "test_tools", "test_wait"}
BROWSERS = tuple(f"browser-{i}" for i in range(4))
SHARDS = ("core", "http", "recovery", *BROWSERS)
FOCUS = """
test_mcp_contract
test_settings
test_registration.Marks
test_f3.EarlierShapes
test_chat.Naming.test_after_the_first_answer_its_assistant_is_asked_for_a_real_name_until_it_gives_one
test_looks.Served.test_it_is_in_no_file_anyone_may_fetch
test_looks.Served.test_nobody_but_the_owners_session_reads_or_writes
test_look_proposals.Served
test_report.ReportConsent.test_a_broad_one_given_before_stays_until_taken_back_and_is_given_no_more
test_review_terms.ReviewCases.test_d18_result_release_never_transfers_to_changed_conclusion
test_backup.Copy.test_a_post_quantum_key_works_where_age_has_it
test_backup.Copy.test_records_from_before_attachments_copy_too
test_tools.Hints.test_every_tool_says_all_four
test_guards
test_server.Live.test_initialize_delivers_conversation_guidance
test_server.Live.test_public_tool_inputs_and_review_v2
test_review_v2
test_server.Live.test_two_assistants_hand_over_and_identity_comes_from_the_token
test_server.Live.test_endpoint_needs_a_registered_token_and_known_host
test_server.Live.test_web_needs_login_and_escapes_records
test_server.Live.test_wrong_password_is_limited_and_log_has_no_secret
test_server.Live.test_only_style_and_script_are_kept_by_the_browser
test_store.Overview.test_lark_has_one_name_in_records_and_on_the_page
test_store.Tasks.test_only_the_holder_acts_and_outcome_fits_the_role
test_store.Watches.test_older_file_gets_titles_from_targets
test_chat.OlderFiles
test_chat.Branches.test_earlier_talk_does_not_go_to_another_worker
test_chat.Threads.test_another_worker_does_not_get_the_words_of_the_old_conversation
test_chat.Naming.test_names_there_before_stay_and_the_older_version_can_go_on
test_placed_contracts.Histories.test_a_file_from_before_is_opened_without_rewriting_or_closing_anything
test_files.Deleted.test_nothing_of_the_name_or_content_stays_in_the_records
test_files.Served.test_an_assistant_reads_through_its_tools_and_another_is_told_nothing
test_brands
test_oauth.Live.test_only_the_documented_claude_callback
test_oauth.Live.test_only_chatgpt_callbacks
test_oauth.Live.test_the_pages_name_the_app_by_its_callback_not_its_claim
test_oauth.Live.test_only_the_owner_can_approve
test_preissued.Settings
test_preissued.Mobile.test_three_apps_side_by_side_do_not_touch_each_other
test_oauth.Live.test_nothing_can_leave_this_computer
test_oauth.Live.test_from_discovery_to_the_right_assistant_beside_plain_tokens
test_preissued.Mobile.test_only_the_exact_callback_and_only_with_the_id
test_preissued.Mobile.test_lark_signs_in_beside_its_plain_token_and_refreshes
test_mobile_diag
test_images.Still.test_what_another_encoder_writes_is_drawn
test_recovery_gate.RecoveryConfirmationGate.test_no_credentials_in_backup_and_reconnect_prevents_old_grant_revival
""".split()


def cases(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from cases(case)
        else:
            yield case


def shard(case):
    import test_ui
    import test_looks_ui

    module = type(case).__module__
    if isinstance(case, (test_ui.Page, test_looks_ui.Settings)):
        return BROWSERS[int(hashlib.sha256(case.id().encode()).hexdigest(), 16) % len(BROWSERS)]
    if module in RECOVERY:
        return "recovery"
    return "http" if module in HTTP else "core"


def verify_guard():
    import sitecustomize

    if Path(sitecustomize.__file__).resolve() != GUARD / "sitecustomize.py":
        raise RuntimeError("missing test guard")
    for host in ("blocked.invalid", "127.example", "192.0.2.1", "2001:db8::1"):
        try:
            socket.getaddrinfo(host, 443)
        except PermissionError:
            continue
        raise RuntimeError("DNS guard failed")


def verify_pins():
    if sys.version_info[:3] != (3, 13, 14):
        raise RuntimeError("expected Python 3.13.14")
    lock = (RUNTIME / "requirements-linux.lock").read_text()
    pins = dict(re.findall(r"^([\w.-]+)==([^\s]+)", lock, re.M))
    for filename in ("requirements.txt", "requirements-test.txt"):
        for line in (RUNTIME / filename).read_text().splitlines():
            if line and not line.startswith("-r "):
                package, version = line.split("==")
                if pins.get(package) != version:
                    raise RuntimeError(f"refresh the lock for {package}")
    for package, version in pins.items():
        if importlib.metadata.version(package) != version:
            raise RuntimeError(f"unexpected version of {package}")
    for program in ("age", "age-keygen"):
        if subprocess.check_output([program, "--version"], text=True).strip().lstrip("v") != "1.4.0":
            raise RuntimeError(f"expected {program} 1.4.0")


def run(mode):
    verify_guard()
    if mode in SHARDS:
        verify_pins()
    loader = unittest.TestLoader()
    if mode == "focus":
        suite = loader.loadTestsFromNames(FOCUS)
    elif mode == "prototype":
        suite = loader.discover(str(ROOT / "tests"))
    else:
        found = {}
        for case in cases(loader.discover(str(RUNTIME))):
            found[case.id()] = case  # shared base classes imported by several modules
        if loader.errors:
            raise RuntimeError("test discovery failed: " + "\n".join(loader.errors))
        counts = Counter(map(shard, found.values()))
        if set(counts) != set(SHARDS):
            raise RuntimeError("missing or unrecognized shard")
        print(len(found), "unique cases", dict(sorted(counts.items())), flush=True)
        if mode == "plan":
            return 0
        suite = unittest.TestSuite(c for c in found.values() if shard(c) == mode)
    result = unittest.TextTestRunner(verbosity=2 if mode == "prototype" else 1).run(suite)
    return int(not result.testsRun or not result.wasSuccessful() or bool(result.skipped))


def _has_local_legacy_git():
    if shutil.which("git") is None:
        return False
    return subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-e", "8c67a23626f6ea1903e7b84f66771cc08b232fb2^{commit}"],
        capture_output=True,
    ).returncode == 0


def _requires_legacy_fixture_env(mode, env=None):
    if mode != "core":
        return False
    env = os.environ if env is None else env
    if env.get("GALPI_LEGACY_8C67A236_RUNTIME"):
        return False
    return env.get("GITHUB_ACTIONS") == "true" or not _has_local_legacy_git()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("focus", "plan", "prototype", *SHARDS))
    args = parser.parse_args()
    if args.mode not in ("focus", "plan"):
        if sys.platform != "linux" or os.environ.get("CI") != "true" or {name for _, name in socket.if_nameindex()} != {"lo"}:
            parser.error("full shards require CI=true and Linux with loopback as the only network interface")
    with tempfile.TemporaryDirectory() as folder:
        env = {
            "PATH": os.environ["PATH"], "HOME": folder, "TMPDIR": folder,
            "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
            "PYTHONPATH": os.pathsep.join(map(str, (GUARD, ROOT / "src" if args.mode == "prototype" else RUNTIME))),
            "GALPI_CHATGPT_ORIGIN": "https://chatgpt.example",
            "GALPI_CLAUDE_ORIGIN": "https://claude.example",
            "GALPI_MOBILE_CALLBACK": "https://agent.mobile.example/api/client/oauth/callback",
        }
        if args.mode == "prototype":
            env["PYTHONWARNINGS"] = "error"
        if args.mode in BROWSERS:
            env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
        legacy_fixture = os.environ.get("GALPI_LEGACY_8C67A236_RUNTIME")
        if _requires_legacy_fixture_env(args.mode):
            parser.error(
                "core shard requires GALPI_LEGACY_8C67A236_RUNTIME in official CI or when local git 8c67a236 is unavailable"
            )
        if legacy_fixture:
            env["GALPI_LEGACY_8C67A236_RUNTIME"] = legacy_fixture
        command = "import check, sys; sys.exit(check.run(sys.argv[1]))"
        env["PYTHONPATH"] += os.pathsep + str(GUARD.parent)
        return subprocess.call([sys.executable, "-c", command, args.mode], env=env,
                               cwd=ROOT if args.mode == "prototype" else RUNTIME)


if __name__ == "__main__":
    raise SystemExit(main())
