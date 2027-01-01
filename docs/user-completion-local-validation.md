# User branch completion: local baseline evidence

This is synthetic local evidence, not a deployment or production-data check.

At base `05fe60e71374b8b7bdd08e36bcbb0662ddb02f48`, on macOS with Python 3.13.13 and the local test environment, the standalone test `test_chat_delta.LongHistory.test_lazy_writer_close_second_store_and_fork_lifecycle` fails at `runtime/test_chat_delta.py:375`: after the standalone store write, the assertion that the SQLite `-wal` file is absent fails. This was reproduced on an archive of the exact base with isolated HOME and the loopback Python guard; the test was not skipped or changed. The candidate also failed the same assertion before the later implementation. Local baseline output: `/tmp/galpi-h162-base-wal.log`.

The same base also reproduces the Playwright error `<html lang="ko">…</html> intercepts pointer events` in `test_sidebar_ui.RecursiveFoldInWebKit.test_multiple_targets_keep_ancestors_without_reading_or_unarchiving` and `test_permission_effects.Screen.test_a_permission_card_shows_effects_and_has_fixed_buttons`. Local baseline output: `/tmp/galpi-h162-base-webkit.log` and `/tmp/galpi-h162-base-permission.log`. This does not establish the baseline status of every browser failure.

Several archive and UI tests originally assumed assistants could archive and called the current user action archive. The updated tests explicitly check assistant refusal and preserve old assistant-origin archive evidence with synthetic historical fixtures. Other tests and environments must still be checked; a baseline failure is not a blanket exemption for all browser or archive failures.
