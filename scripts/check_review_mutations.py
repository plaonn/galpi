"""Negative controls for the review boundary. Run in a fresh test process.
Only replaces methods in memory. Each test creates its own disposable store.
"""
import inspect
from pathlib import Path
import sys
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
import chat
import review
import review_cutover as cutover
import review_migration as migration

BOUNDARY = "test_review_v2.Boundary."
TERMS = "test_review_terms."
SNAPSHOT = "test_review_v2.Snapshot.test_snapshot_and_exact_partial_retirement_once"
CHANGED = "test_review_v2.Snapshot.test_words_or_changes_about_a_listed_task_need_a_new_approval"
TAKEN_BACK = "test_review_v2.Snapshot.test_taking_back_or_replacing_the_approval"
BODY = "test_body_authority."
PROBES = [
    ("pending", chat.Chats, "_report", "if rv.pending(", "if False and rv.pending(",
     BOUNDARY + "test_ambiguous_ownership_survives_assistant_selection"),
    ("dynamic veto", review, "pending", 'mid, eid = s.get("source_message"), s.get("source_event")',
     'if "검수 필요" in s["text"]: return [s]\n        mid, eid = s.get("source_message"), s.get("source_event")',
     BOUNDARY + "test_no_live_language_classifier"),
    ("hold", chat.Chats, "_report", "if wanted:", "if False and wanted:",
     BOUNDARY + "test_reply_cannot_clear_unclassified_or_erase_hold"),
    ("command", chat.Chats, "record_review_term", "if not _exact_command(", "if False and not _exact_command(",
     BOUNDARY + "test_reply_cannot_clear_unclassified_or_erase_hold"),
    ("target", chat.Chats, "_current_instruction", "or not self._instruction_target(", "or False and not self._instruction_target(",
     TERMS + "AdversarialReviewTerms.test_actor_turn_foreign_task_ambiguous_multitask_and_result_binding"),
    ("contract", chat.Chats, "_report", "if not contract and not (released", "if False and not contract and not (released",
     BOUNDARY + "test_legacy_connector_does_not_bypass_typed_result"),
    ("permission", chat.Chats, "_report", "self._settled_first(db, t)", "pass",
     "test_cards.Permission.test_no_way_around_a_permission"),
    ("result", chat.Chats, "_review_terms_eval", "elif evidence is not None and", "elif False and evidence is not None and",
     TERMS + "AuditCase1To16.test_case02_result_only_release_postdates_review_after_and_blocks_fact_mutation"),
    ("snapshot", chat.Chats, "_review_terms_eval", 'holds.extend(rv.snapshots(db, t["id"]))', "pass", SNAPSHOT),
    ("card wording", migration, "authorized", '(card["title"], card["options"], card["advice"], card["reason"])',
     '(d["title"], json.loads(d["options"]), d["advice"], d["reason"])', "test_review_v2.Snapshot.test_an_approval_that_was_not_given_cannot_be_made_or_used_again"),
    ("not chosen", migration, "authorized", 'd["choice"] == card["options"][0] and', "True and",
     "test_review_v2.Snapshot.test_unapproved_source_and_stale_approval_stay_held"),
    ("moved list not current", migration, "apply_forms", 'check_forms(store, db, manifest, d["id"])', "pass",
     "test_form_migration.Forms.test_what_happens_after_the_list_or_the_press_needs_a_new_list"),
    ("moved state differs", migration, "apply_forms", "== before,", "== before or True,",
     "test_form_migration.Forms.test_a_move_that_would_change_what_is_held_writes_nothing"),
    ("moved by halves", migration, "check_forms", "and all(canonical(x) in listed for x in now", "or all(canonical(x) in listed for x in now",
     "test_form_migration.Forms.test_half_of_a_piece_of_work_cannot_be_listed"),
    ("move undone with more", migration, "only_that_move", "elif lost[name] or", "elif False and",
     "test_form_migration.Forms.test_only_the_copy_and_the_one_move_can_be_undone"),
    ("backup is the database", cutover, "_apart", "or backup.exists() and", "or False and backup.exists() and",
     "test_form_migration.Forms.test_a_backup_that_is_the_database_itself_is_refused_before_anything"),
    ("forged legacy origin", chat.Chats, "_review_terms_eval", 'if is_legacy and (e["actor"] != "system" or term != "hold"',
     'if False and is_legacy and (e["actor"] != "system" or term != "hold"',
     "test_form_migration.Forms.test_user_or_assistant_injected_legacy_snapshot_origin_is_strictly_refused"),
    ("unbacked legacy observation skip", chat.Chats, "_observation", 'and db.execute("SELECT 1 FROM review_retired WHERE basis=?", (term["alarm"],)).fetchone()',
     'and True',
     "test_form_migration.Forms.test_observation_preserved_across_form_only_migration_without_weakening_real_protections"),
    ("chosen again", migration, "authorized", '(USER, e["id"], len(prefix), prefix)', '(USER, 10**12, len(prefix), prefix)', TAKEN_BACK),
    ("words on a listed task", migration, "authorized", "(task, through, *ABOUT)", "(-1, through, *ABOUT)", CHANGED),
    ("changed target", migration, "target", "if e[\"action\"] not in ROUTINE and", "if False and",
     "test_review_v2.Snapshot.test_an_event_on_a_listed_task_puts_its_list_out_of_date"),
    ("twice", migration, "apply_once", "not rv.retired(db) &", "True or",
     "test_review_v2.Snapshot.test_two_batches_without_a_common_item_and_none_twice"),
    ("shared reply", review, "route", "if parent and not commanded:", "if False and parent and not commanded:",
     BOUNDARY + "test_a_reply_to_the_answer_of_a_shared_request_asks_all_its_tasks"),
    ("deep reply", review, "_thread", "todo += [", "if m == start: todo += [",
     BOUNDARY + "test_a_reply_far_down_a_thread_still_asks_every_task_of_the_request"),
    ("late thread", review, "_thread", "todo += [", "if m == start: todo += [",
     BOUNDARY + "test_a_task_registered_after_a_long_thread_gets_all_of_it"),
    ("too long", review, "_thread", "return None", "return seen",
     BOUNDARY + "test_a_thread_longer_than_is_followed_asks_instead_of_closing"),
    ("narrowed", review, "_narrowed", "FROM own_tasks WHERE message=?1", "FROM own_tasks WHERE message=?1 AND 0",
     BOUNDARY + "test_a_thread_the_user_put_on_one_task_is_not_widened_past_that"),
    ("exact candidates", migration, "check", "and all(canonical(x) in rows for x in manifest)", "", SNAPSHOT),
    ("question owner", review, "_asked_about", "AND t.worker=q.actor", "",
     BOUNDARY + "test_a_question_recorded_without_a_message_still_leads_to_its_task"),
    ("successor", chat.Chats, "_review_terms_view", "return out if reader is None else", "return out if True else",
     BOUNDARY + "test_a_successor_gets_no_words_of_the_old_conversation_from_review_terms"),
    ("planned cleanup", migration, "eligible", 'or plan and plan["plan"]["review"] == "required"', "",
     "test_review_v2.Snapshot.test_work_planned_for_review_is_never_offered_for_cleanup"),
    # What the words of a message may change.
    ("label stored", chat.Chats, "reply", "None if loose else made or about", "made or about",
     BODY + "SaidUnder.test_all_the_words_on_one_task"),
    ("label from some of the words", chat.Chats, "_said_under", "None not in tasks and len(set(tasks)) == 1", "len(set(tasks) - {None}) == 1",
     BODY + "SaidUnder.test_one_of_the_words_without_a_task_names_none"),
    ("quoted release", chat.Chats, "record_review_term", 'within_quotes=term == "hold" and scope == "task"', 'within_quotes=scope == "task"',
     BODY + "Hold.test_a_release_still_takes_no_quoted_words"),
    ("quoted result hold", chat.Chats, "record_review_term", 'within_quotes=term == "hold" and scope == "task"', 'within_quotes=term == "hold"',
     BODY + "Hold.test_one_result_still_takes_no_quoted_words"),
    ("any other number", chat.Chats, "record_review_term",
     'and not (scope == "task" and self._direct_reopen_bound(db, t, m) and self._same_line(db, t, m))', 'and not scope == "task"',
     BODY + "Hold.test_said_on_their_own_other_numbers_still_refuse"),
    ("reopen on a reply", chat.Chats, "_revision_source", """if _mentioned_task_ids(m["text"]) - {t["id"]} and not db.execute(""",
     """if _mentioned_task_ids(m["text"]) - {t["id"]} and not db.execute("SELECT 1 FROM reply_edges WHERE message=?", (m["id"],)).fetchone() and not db.execute(""",
     BODY + "Reopen.test_a_reply_alone_does_not"),
    ("candidate dropped", review, "_also_named", "for i in named if", "for i in () if",
     BODY + "Reopen.test_words_the_user_put_on_it_reopen_it"),
    ("short name as proof", chat.Chats, "open", "if title and not naming and not means(title):", "if False:",
     BODY + "NameAsProof.test_every_way_to_a_name"),
    ("short rename kept for good", chat.Chats, "change", "if title and auto and not naming and not means(title):", "if False:",
     BODY + "NameAsProof.test_every_way_to_a_name"),
    ("shown name as proof", chat.Chats, "_child_result", 'name = (self._old_name(db, child) or c)["title"]', 'name = c["title"]',
     BODY + "NameAsProof.test_every_way_to_a_name"),
    ("shown name of the one beside", chat.Chats, "_child_result", '(self._old_name(db, o["id"]) or o)["title"] == name', 'o["title"] == name',
     BODY + "NameAsProof.test_every_way_to_a_name"),
    ("short name written over", chat.Chats, "_name", "if name and old:", "if name and old and False:",
     BODY + "NameAsProof.test_every_way_to_a_name"),
]


def run(name):
    test = unittest.defaultTestLoader.loadTestsFromName(name)
    result = unittest.TestResult()
    test.run(result)
    if result.errors or result.skipped or result.testsRun != 1:
        raise RuntimeError(name, result.errors, result.skipped)
    return result.failures


def main():
    for label, owner, method, old, new, case in PROBES:
        fn = getattr(owner, method)
        source = textwrap.dedent(inspect.getsource(fn))
        if source.count(old) != 1 or run(case):
            raise RuntimeError("invalid baseline", label)
        changed = {}
        exec(compile(source.replace(old, new), "<synthetic mutation>", "exec"), fn.__globals__, changed)
        with patch.object(owner, method, changed[method]):
            if not run(case):
                raise AssertionError("survived: " + label)
        print("detected", label)


if __name__ == "__main__":
    main()
