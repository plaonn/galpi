from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest

from store import KST, Refused, Store
import web

START = int(datetime(2026, 12, 19, 9, 0, tzinfo=KST).timestamp())
HOUR = 3600


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now, self.names = START, {"lark", "spruce", "elm"}
        self.path = Path(folder.name) / "t.sqlite3"
        self.s = Store(self.path, lambda: self.names, lambda: self.now)
        self.addCleanup(self.s.close)  # release the retained SQLite reader before the temporary folder

    def at(self, hours):
        return datetime.fromtimestamp(START, KST) + timedelta(hours=hours)

    def task(self, worker="spruce", review=False, **more):
        return self.s.create_task("lark", more.pop("title", "숙소 확인"), "부산 여행 준비", "체크인 시간을 확인", worker, review, **more)["task"]

    def actions(self, ref):
        return [e["action"] for e in self.s.get(ref)["history"]]


class Overview(Case):
    def test_stuck_tree_first_then_latest_move_and_finished_child_stays(self):
        old = self.task(title="오래된 일", worker="lark", next_check=self.at(100))["id"]
        child = self.task(title="하위", parent=old)["id"]
        other = self.task(title="하위 2", parent=old)["id"]
        self.s.done("spruce", child, 1, "completed", "찾음")
        self.now += 25 * HOUR
        first = self.task(title="새 일")["id"]
        self.now += HOUR
        second = self.task(title="더 새 일")["id"]
        o = self.s.overview()
        self.assertEqual([g["id"] for g in o["groups"]], [old, second, first])
        self.assertEqual([c["id"] for c in o["groups"][0]["below"]], [child, other])
        self.assertEqual((o["stalled"], o["moving"], o["closed_today"]), (1, 3, 0))
        self.assertEqual([t["id"] for t in o["closed"]], [child])

    def test_a_finished_task_has_the_same_card_everywhere_and_looks_ended(self):
        top = self.task(title="상위", worker="lark")["id"]
        child = self.task(title="하위", parent=top)["id"]
        self.s.done("spruce", child, 1, "completed", "세 곳을 찾음")
        o = self.s.overview()
        card = web.job(o["closed"][0], o["now"])
        self.assertEqual(web.overview(o).body.decode().count(card), 2)  # under its parent and in the finished list
        for part in ('class="job ended"', f'href="/{child}"', 'class="people"', 'class="steps"', "완료", "세 곳을 찾음"):
            self.assertIn(part, card)
        self.assertNotIn("ended", web.job(o["groups"][0] | {"below": []}, o["now"]))

    def test_closed_tree_leaves_the_overview(self):
        ref = self.task()["id"]
        self.s.done("spruce", ref, 1, "completed", "끝")
        o = self.s.overview()
        self.assertEqual((o["groups"], o["closed_today"]), ([], 1))

    def test_card_steps_and_history(self):
        ref = self.task(review=True)["id"]
        self.s.done("spruce", ref, 1, "completed", "초안")
        self.s.done("lark", ref, 2, "returned", "출처가 없음")
        r = self.s.get(ref)
        self.assertEqual([(m[1], m[2], m[3]) for m in web.walk(r)], [("결과", "spruce", None), ("고쳐 달라고 함", "lark", None)])
        self.assertIn("<b>spruce</b> 차례 · 0분째", web.flow(r))
        self.assertIn("아직 받지 않음", web.flow(r))
        self.assertNotIn("검수", web.steps(self.task(worker="lark")))

    def test_receiving_and_finishing_a_turn_are_one_marker_and_one_entry(self):
        def markers():
            return re.findall(r'<span class="(\w+)" title', web.steps(self.s.get(ref)))

        def entries():
            return [re.sub("<[^>]+>", "", head) for head in re.findall(r"</i><span>(.*?)</span><time>", web.flow(self.s.get(ref)))]

        ref = self.task(review=True)["id"]
        self.assertEqual(markers(), ["sent", "later"])
        self.now += HOUR
        self.s.ack("spruce", ref, 1, self.at(9))
        self.assertEqual((markers(), entries()), (["got", "later"], ["spruce 차례 · 1시간째"]))
        self.assertIn("받음 12-19 10:00", web.flow(self.s.get(ref)))
        self.now += HOUR
        self.s.done("spruce", ref, 1, "completed", "초안")
        self.assertEqual((markers(), entries()), (["past", "sent"], ["spruce 결과", "lark 차례 · 0분째"]))
        self.assertIn("받음 10:00 · 1시간 소요", web.flow(self.s.get(ref)))
        self.s.done("lark", ref, 2, "accepted", "확인함")
        self.assertEqual(markers(), ["past", "past"])

    def test_the_request_is_on_the_card_and_not_in_the_thread(self):
        ref = self.task(context="지난번 숙소는 만실")["id"]
        self.s.note("spruce", ref, "전화를 받지 않음")
        self.s.done("spruce", ref, 1, "completed", "15시부터")
        r = self.s.get(ref)
        card, thread = web.job(r, r["now"], link=False), web.flow(r)
        self.assertIn('<dt>배경</dt><dd class="text">지난번 숙소는 만실', card)
        self.assertNotIn("만실", thread)
        self.assertNotIn("맡김", thread)

    def test_notes_are_lines_inside_the_turn_they_were_left_in(self):
        def entries():
            return [re.sub("<[^>]+>", " ", x) for x in web.flow(self.s.get(ref)).split('<div class="turn')[1:]]

        ref = self.task(review=True)["id"]
        self.s.ack("spruce", ref, 1, self.at(9))
        self.s.note("spruce", ref, "전화를 받지 않음", ["통화 기록"])
        self.assertEqual(len(entries()), 1)
        self.assertIn("전화를 받지 않음", entries()[0])
        self.assertIn("근거: 통화 기록", entries()[0])
        self.s.done("spruce", ref, 1, "completed", "초안")
        self.s.note("spruce", ref, "한 곳 더 있음")
        first, now = entries()
        self.assertIn("전화를 받지 않음", first)
        self.assertNotIn("한 곳 더", first)
        self.assertIn("spruce: 한 곳 더 있음", now)
        self.s.done("lark", ref, 2, "accepted", "확인함")
        self.s.note("lark", ref, "영수증 받음")
        self.assertEqual(len(entries()), 2)
        self.assertIn("영수증 받음", entries()[1])

    def test_lark_has_one_name_in_records_and_on_the_page(self):
        self.names |= {"나비서"}
        ref = self.s.create_task("나비서", "제목", "목적", "기준", "spruce")["task"]["id"]
        self.addCleanup(web.BRANDS.reset, web.BRANDS.set({"나비서": "lark"}))  # what the owner's brands.json says
        page = web.detail(ref, self.s.get(ref), self.s.overview()).body.decode()
        self.assertIn("나비서", page)
        self.assertIn('class="who lark', page)

    def test_a_finished_card_says_how_long_it_took(self):
        ref = self.task()["id"]
        begin = self.at(0).isoformat()
        for minutes, said in ((0, "1분 미만"), (26, "26분"), (60, "1시간"), (206, "3시간 26분"), (1440, "1일"), (3085, "2일 3시간")):
            self.assertEqual(web.took(begin, (self.at(0) + timedelta(minutes=minutes)).isoformat()), said + " 소요")
        self.now += 206 * 60
        self.s.done("spruce", ref, 1, "completed", "15시부터")
        r = self.s.get(ref)
        self.assertIn("완료 · 12-19 12:26 · 3시간 26분 소요", web.job(r, r["now"], link=False))

    def test_a_receipt_stays_when_the_turn_was_handed_to_someone_else(self):
        ref = self.task()["id"]
        self.s.ack("spruce", ref, 1, self.at(9))
        self.s.reassign("lark", ref, "elm", "바쁨", "아직 시작 전")
        page = web.flow(self.s.get(ref))
        self.assertIn("<b>spruce</b> 받음", page)
        self.assertIn("<b>lark</b> 다시 맡김 → elm", page)
        self.assertIn("아직 받지 않음", page)


class Tasks(Case):
    def test_without_review_worker_done_closes_and_requester_sees_result(self):
        t = self.task()
        self.assertEqual([x["id"] for x in self.s.inbox("spruce")["to_receive"]], [t["id"]])
        self.s.ack("spruce", t["id"], 1, self.at(5), "전화로 확인")
        self.assertEqual([x["id"] for x in self.s.inbox("spruce")["holding"]], [t["id"]])
        out = self.s.done("spruce", t["id"], 1, "completed", "15시부터", ["통화 10:20"])["task"]
        self.assertEqual((out["state"], out["result"]), ("closed", "completed"))
        self.assertEqual([x["summary"] for x in self.s.inbox("lark")["recent_results"]], ["15시부터"])

    def test_review_return_and_accept_keep_one_record(self):
        ref = self.task(review=True)["id"]
        self.s.ack("spruce", ref, 1, self.at(5))
        self.assertEqual(self.s.done("spruce", ref, 1, "completed", "초안")["task"]["holder"], "lark")
        self.s.ack("lark", ref, 2, self.at(6))
        back = self.s.done("lark", ref, 2, "returned", "출처가 없음")["task"]
        self.assertEqual((back["holder"], back["role"], back["acked"], back["turn"]), ("spruce", "worker", False, 3))
        with self.assertRaisesRegex(Refused, "차례가 바뀌"):
            self.s.ack("spruce", ref, 1, self.at(7))
        self.s.done("spruce", ref, 3, "completed", "출처 추가")
        self.assertEqual(self.s.done("lark", ref, 4, "accepted", "확인함")["task"]["state"], "closed")
        self.assertEqual(self.actions(ref), ["요청", "맡음", "끝냄", "맡음", "끝냄", "끝냄", "끝냄"])

    def test_not_completed_returns_to_requester_without_review(self):
        ref = self.task()["id"]
        out = self.s.done("spruce", ref, 1, "not_completed", "전화를 받지 않음")["task"]
        self.assertEqual((out["state"], out["holder"], out["role"]), ("open", "lark", "reviewer"))

    def test_only_the_holder_acts_and_outcome_fits_the_role(self):
        ref = self.task(review=True)["id"]
        with self.assertRaisesRegex(Refused, "spruce의 차례"):
            self.s.done("lark", ref, 1, "completed", "x")
        with self.assertRaisesRegex(Refused, "outcome"):
            self.s.done("spruce", ref, 1, "accepted", "x")

    def test_repeated_calls_do_not_repeat_the_effect(self):
        ref = self.task(review=True)["id"]
        self.assertFalse(self.s.create_task("lark", "숙소 확인", "부산 여행 준비", "다르게 적음", "spruce")["created"])
        self.s.done("spruce", ref, 1, "completed", "끝")
        again = self.s.done("spruce", ref, 1, "completed", "끝")
        self.assertTrue(again["already_done"])
        self.assertEqual(again["task"]["turn"], 2)

    def test_reassign_keeps_id_and_needs_a_new_ack(self):
        ref = self.task()["id"]
        self.s.ack("spruce", ref, 1, self.at(5))
        with self.assertRaises(Refused):
            self.s.reassign("elm", ref, "elm", "내가 할게", "x")
        out = self.s.reassign("lark", ref, "elm", "급함", "전화 두 번 실패")
        self.assertEqual((out["id"], out["holder"], out["acked"]), (ref, "elm", False))
        with self.assertRaises(Refused):
            self.s.done("spruce", ref, 1, "completed", "늦은 완료")

    def test_passed_check_time_and_unreceived_work_show_as_stalled(self):
        ref = self.task()["id"]
        self.now += 25 * HOUR
        self.assertEqual(self.s.inbox("lark")["stalled_requests"][0]["stalled"], "아직 받지 않음")
        self.s.ack("spruce", ref, 1, self.at(30))
        self.assertEqual(self.s.inbox("lark")["stalled_requests"], [])
        self.now += 6 * HOUR
        self.assertEqual(self.s.inbox("lark")["stalled_requests"][0]["stalled"], "다음 확인 시각이 지남")
        self.s.note("spruce", ref, "내일 다시 전화", next_check=self.at(50))
        self.assertEqual(self.s.inbox("lark")["stalled_requests"], [])

    def test_parent_does_not_assign_or_close_children(self):
        top = self.task(title="여행")["id"]
        child = self.task(worker="elm", title="항공", parent=top)["id"]
        self.assertEqual(self.s.done("spruce", top, 1, "completed", "끝")["open_children"], [child])
        self.assertEqual(self.s.get(child)["state"], "open")
        self.assertEqual([a["id"] for a in self.s.get(child)["above"]], [top])

    def test_unknown_assistant_and_secret_are_refused(self):
        with self.assertRaisesRegex(Refused, "등록되지 않은"):
            self.task(worker="nobody")
        ref = self.task()["id"]
        with self.assertRaisesRegex(Refused, "토큰"):
            self.s.note("spruce", ref, "키는 ghp_" + "a" * 36)

    def test_history_cannot_be_rewritten(self):
        self.task()
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        for sql in ("UPDATE events SET actor='x'", "DELETE FROM events"):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                db.execute(sql)

    def test_parallel_done_has_one_winner(self):
        ref = self.task(review=True)["id"]
        with ThreadPoolExecutor(8) as pool:
            out = list(pool.map(lambda _: self.s.done("spruce", ref, 1, "completed", "끝"), range(8)))
        self.assertEqual(sum("already_done" not in o for o in out), 1)
        self.assertEqual(self.s.get(ref)["turn"], 2)


class Watches(Case):
    def start(self, who="spruce", condition="시간 변경", **more):
        return self.s.start_watch(who, more.pop("title", "항공편 변경"), more.pop("target", "KE123 항공편"), condition, 60, self.at(more.pop("until", 10)), requester="lark", **more)

    def test_healthy_watch_blocks_a_duplicate_but_another_condition_is_separate(self):
        self.start()
        self.s.report_check("spruce", "W-1", True)
        self.assertFalse(self.start("elm", target="ke123  항공편!")["started"])
        other = self.start("elm", "체크인 오픈")
        self.assertTrue(other["started"])
        self.assertEqual(other["same_target"], [{"id": "W-1", "title": "항공편 변경", "condition": "시간 변경"}])

    def test_title_names_the_card_but_does_not_make_a_new_watch(self):
        self.start()
        self.assertFalse(self.start("elm", title="다른 이름")["started"])
        self.assertEqual(self.s.get("W-1")["title"], "항공편 변경")
        self.now += 5 * HOUR
        self.assertEqual(self.s.overview()["groups"][0]["title"], "추적 조치 필요: 항공편 변경")
        self.start("elm", title="새 이름", take_over_reason="spruce이 멈춤")
        self.assertEqual(self.s.get("W-1")["title"], "새 이름")
        with self.assertRaisesRegex(Refused, "제목"):
            self.start(title=" ", target="다른 대상")

    def test_older_file_gets_titles_from_targets(self):
        self.start()
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE watches DROP COLUMN title")
        db.close()
        for _ in range(2):
            self.assertEqual(Store(self.path, lambda: self.names, lambda: self.now).get("W-1")["title"], "KE123 항공편")

    def test_clean_expiry_ends_the_run_and_worker_done_closes_the_report(self):
        self.start(until=3)
        for _ in range(3):
            self.now += HOUR - 60
            self.s.report_check("spruce", "W-1", True)
        self.now = START + 4 * HOUR
        report = self.s.inbox("spruce")["to_receive"][0]
        self.assertFalse(report["review"])
        self.assertFalse(self.s.get("W-1")["run"]["running"])
        self.assertEqual(self.s.done("spruce", report["id"], 1, "completed", "변경 없음")["task"]["state"], "closed")

    def test_unseen_interval_makes_the_report_reviewed(self):
        self.start(until=10)
        self.now += HOUR
        self.s.report_check("spruce", "W-1", True)
        self.now = START + 8 * HOUR
        self.s.report_check("spruce", "W-1", True)
        self.now = START + 11 * HOUR
        self.s.settle()  # reading does not
        run = self.s.get("W-1")["run"]
        self.assertEqual(len(run["unseen"]), 1)
        open_tasks = self.s.get("W-1")["open_tasks"]
        self.assertEqual(len(open_tasks), 1)  # the failure task became the end report
        t = self.s.get(open_tasks[0])
        self.assertTrue(t["review"])
        self.assertIn("변경 없음", t["summary"])
        self.assertEqual(self.s.done("spruce", t["id"], t["turn"], "completed", "일부 미확인")["task"]["holder"], "lark")

    def test_full_backfill_leaves_no_unseen_interval(self):
        self.start()
        self.now += 5 * HOUR
        out = self.s.report_check("spruce", "W-1", True, covers_since=self.at(0))
        self.assertEqual(out["watch"]["run"]["unseen"], [])
        t = self.s.get(out["watch"]["open_tasks"][0])
        self.assertEqual((t["state"], t["next_action"]), ("open", "끊긴 원인과 미확인 구간을 적고 done"))

    def test_repeated_failure_continues_one_open_task(self):
        self.start(until=48)
        self.now += 3 * HOUR
        self.s.settle()
        first = self.s.get("W-1")["open_tasks"]
        self.s.report_check("spruce", "W-1", True)
        self.now += 3 * HOUR
        self.s.settle()
        self.assertEqual(self.s.get("W-1")["open_tasks"], first)
        self.assertEqual(self.actions(first[0]), ["요청", "조회 복구", "다시 실패"])
        self.assertIn("복구", self.s.get(first[0])["next_action"])

    def test_failed_lookup_is_not_a_success(self):
        self.start()
        self.now += 3 * HOUR
        out = self.s.report_check("spruce", "W-1", False, "접속 오류")
        self.assertFalse(out["watch"]["run"]["healthy"])
        self.assertIsNone(out["watch"]["run"]["last_success"])

    def test_dead_watch_can_be_taken_over_and_old_report_stays(self):
        self.start()
        self.now += 5 * HOUR
        refused = self.start("elm")
        self.assertIn("take_over_reason", refused["reason"])
        out = self.start("elm", take_over_reason="spruce이 멈춤")
        self.assertEqual((out["watch"]["id"], out["watch"]["run"]["owner"]), ("W-1", "elm"))
        self.assertEqual(len(out["watch"]["open_tasks"]), 1)
        with self.assertRaisesRegex(Refused, "elm"):
            self.s.report_check("spruce", "W-1", True)

    def test_event_creates_one_task_and_again_after_it_closed(self):
        self.start()
        a = self.s.report_check("spruce", "W-1", True, event="출발 30분 지연", action_needed="픽업 변경")["task"]
        b = self.s.report_check("spruce", "W-1", True, event="출발 30분 지연", action_needed="픽업 변경")["task"]
        self.assertEqual(a["id"], b["id"])
        self.s.done("spruce", a["id"], 1, "completed", "변경함")
        c = self.s.report_check("spruce", "W-1", True, event="출발 30분 지연", action_needed="픽업 변경")["task"]
        self.assertNotEqual(a["id"], c["id"])
        self.assertEqual(c["state"], "open")

    def test_finished_and_ended_watches_leave_a_report(self):
        self.start()
        out = self.s.report_check("spruce", "W-1", True, event="체크인 열림", finished=True)
        self.assertEqual((out["watch"]["run"]["running"], out["end_report"]["holder"]), (False, "spruce"))
        self.start(condition="좌석")
        self.assertEqual(self.s.end_watch("lark", "W-2", "필요 없어짐")["end_report"]["state"], "open")


class MemosAndContacts(Case):
    def test_owner_edits_and_others_propose(self):
        self.s.save_memo("lark", "부산 숙소", "체크인 15시", ["여행"])
        self.s.save_memo("lark", "부산 숙소", "체크인 16시", ["여행"], "M-1", 1)
        with self.assertRaisesRegex(Refused, "버전"):
            self.s.save_memo("lark", "부산 숙소", "x", ["여행"], "M-1", 1)
        with self.assertRaisesRegex(Refused, "lark"):
            self.s.save_memo("elm", "부산 숙소", "x", ["여행"], "M-1", 2)
        t = self.s.suggest_memo_change("elm", "M-1", "체크인 14시", ["예약 메일"])["task"]
        self.assertEqual((t["holder"], t["requester"], t["review"]), ("lark", "elm", False))
        self.assertEqual(self.s.search(tag="여행")["memos"][0]["body"], "체크인 16시")
        self.assertEqual(self.s.get("M-1")["history"][0]["body"], "체크인 15시")

    def test_user_is_not_asked_twice(self):
        ref = self.task()["id"]
        self.assertTrue(self.s.contact_user("lark", "question", "부산 숙소 체크인 시간", "몇 시가 좋으세요?", ref)["proceed"])
        blocked = self.s.contact_user("elm", "question", "부산 숙소, 체크인 시간", "언제 들어가세요?")
        self.assertFalse(blocked["proceed"])
        self.s.record_answer("elm", "C-1", "“4시쯤”")
        again = self.s.contact_user("spruce", "question", "부산 숙소 체크인 시간", "몇 시?")
        self.assertEqual(again["existing"][0]["answer"], "“4시쯤”")
        self.assertIn("사용자의 답", self.actions(ref))
        near = self.s.contact_user("spruce", "question", "부산 숙소 주차", "차 가져가세요?")
        self.assertEqual((near["proceed"], near["related"][0]["id"]), (True, "C-1"))
        self.assertTrue(self.s.contact_user("spruce", "question", "부산 숙소 체크인 시간", "바뀌었나요?", repeat_reason="숙소가 시간을 바꿈")["proceed"])

    def test_undelivered_contact_can_be_sent_again(self):
        self.s.contact_user("lark", "notice", "항공 지연", "30분 지연")
        self.assertIn("직접 기록", self.s.contact_user("lark", "notice", "항공 지연", "30분 지연")["reason"])
        self.s.record_answer("lark", "C-1", not_delivered=True)
        self.assertTrue(self.s.contact_user("lark", "notice", "항공 지연", "30분 지연")["proceed"])

    def test_an_answer_heard_elsewhere_is_passed_on_once_and_set_right_only_by_who_passed_it_on(self):
        ref = self.task()["id"]
        self.s.contact_user("lark", "question", "좌석", "어디요?", ref)
        out = self.s.record_answer("elm", "C-1", "비밀스러운 창가")  # not who asked: whoever heard it
        self.assertEqual((out["status"], out["answer"], out["answered_by"]), ("answered", "비밀스러운 창가", "elm"))
        whole = self.s.get("C-1")
        self.assertEqual(self.s.record_answer("elm", "C-1", " 비밀스러운 창가 "), out)
        for who, what in (("spruce", {"answer": "복도"}), ("lark", {"answer": "복도"}), ("spruce", {"not_delivered": True}), ("lark", {"not_delivered": True}),
                          ("elm", {"not_delivered": True}), ("elm", {"answer": "비밀스러운 창가", "not_delivered": True})):
            with self.subTest(who, **what), self.assertRaisesRegex(Refused, "이미 답이 있는") as no:
                self.s.record_answer(who, "C-1", **what)
            self.assertNotRegex(str(no.exception), "비밀|elm|좌석|T-")
        self.assertEqual(self.s.get("C-1"), whole)
        self.assertIn("답함 · elm 비서가 전함", web.contact(whole))
        self.assertEqual(self.s.record_answer("elm", "C-1", "안쪽")["answer"], "안쪽")
        self.assertEqual([(e["actor"], e["text"], e.get("corrects")) for e in self.s.get("C-1")["history"][1:]], [("elm", "비밀스러운 창가", None), ("elm", "안쪽", "비밀스러운 창가")])
        self.assertEqual([e.get("corrects") for e in self.s.get(ref)["history"] if e["action"] == "사용자의 답"], [None, "비밀스러운 창가"])

    def test_only_who_sent_it_can_say_it_did_not_arrive(self):
        for i, kind in enumerate(("question", "notice"), 1):
            self.s.contact_user("lark", kind, f"주제 {i}", "말")
            whole = self.s.get(f"C-{i}")
            with self.assertRaisesRegex(Refused, "보낸 비서만"):
                self.s.record_answer("elm", f"C-{i}", not_delivered=True)
            self.assertEqual(self.s.get(f"C-{i}"), whole)
            self.assertEqual(self.s.record_answer("lark", f"C-{i}", not_delivered=True)["status"], "not_delivered")
            self.assertEqual(self.s.record_answer("elm", f"C-{i}", "그래도 들었어")["answered_by"], "elm")

    def test_an_answer_nobody_can_be_named_for_is_left_alone(self):
        self.s.contact_user("lark", "question", "색", "무슨 색?")
        with closing(self.s._connect()) as db:
            db.execute("UPDATE contacts SET status='answered',answer='파랑'")
        with self.assertRaisesRegex(Refused, "이미 답이 있는"):
            self.s.record_answer("lark", "C-1", "빨강")

    def test_two_assistants_at_once_leave_one_answer(self):
        self.s.contact_user("lark", "question", "색", "무슨 색?")
        start, got = threading.Barrier(2), []

        def tell(who, text):
            start.wait()
            try:
                got.append(self.s.record_answer(who, "C-1", text)["answer"])
            except Refused:
                got.append(None)
        both = [threading.Thread(target=tell, args=a) for a in (("elm", "파랑"), ("spruce", "빨강"))]
        [t.start() for t in both], [t.join() for t in both]
        self.assertEqual({None, self.s.get("C-1")["answer"]}, set(got))
        self.assertEqual(len(self.s.get("C-1")["history"]), 2)


class Succession(Case):
    def test_successor_takes_over_turns_memos_and_watch_requests(self):
        ref = self.task(review=True)["id"]
        self.s.done("spruce", ref, 1, "completed", "끝")
        self.s.ack("lark", ref, 2, self.at(5))
        self.s.save_memo("lark", "메모", "본문", ["x"])
        self.s.start_watch("spruce", "제목", "대상", "조건", 60, self.at(5), requester="lark")
        self.names.remove("lark")
        self.assertEqual(self.s.overview()["groups"][0]["stalled"], "맡은 비서의 등록이 해제됨")
        with self.assertRaises(Refused):
            self.s.succeed("elm", "lark", "elm", "“나비서는 이제 안 써, 가비서가 받아”")
        preview = self.s.succession_preview("lark")
        out = self.s.succeed("user", "lark", "elm", basis=preview["basis"], once="a" * 32, source="web_ui")
        self.assertEqual(set(out["moved"]), {ref, "M-1", "W-1"})
        t = self.s.get(ref)
        self.assertEqual((t["requester"], t["holder"], t["role"], t["acked"], t["turn"]), ("elm", "elm", "reviewer", False, 3))
        self.assertEqual(self.s.done("elm", ref, 3, "accepted", "확인")["task"]["state"], "closed")


if __name__ == "__main__":
    unittest.main()
