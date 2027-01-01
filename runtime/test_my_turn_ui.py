"""Synthetic browser tests for the compact '내 차례' navigation helper and collapsed diagnostics.

Verifies desktop (1280px) and mobile (390px) across:
- 0 / 1 / 3 / many real user actions (no separate #now dashboard, no 0-item empty screen)
- warning-only state (stalled task, unanswered silence, loose-words warning separated in collapsed diagnostics)
- multiple independent actions in the same branch + exact-action deduplication only
- pure navigation to exact branch + card with zero automatic answer/accept/permission/done/cross-read mutation
- disjoint assistants & visibility boundaries (inter-assistant / self-registered / hidden assistant)
- scroll, draft, IME preservation, keyboard accessibility, touch target height, and zero horizontal overflow
"""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import unittest

from test_ui import Page, sync_playwright


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class MyTurnNavigation(Page):
    names = {"elm", "lark"}

    def open_page(self, width, height=850):
        phone = width < 500
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=phone, is_mobile=phone)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        return page, errors

    def snap(self, page, name):
        out = os.environ.get("SHOTS")
        if out:
            Path(out).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(out) / f"{name}.png"))

    def fits(self, page):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)

    def make_task(self, chat_id, title, *, who="elm", hours=3, note_reply="네", review=False):
        soon = datetime.now(timezone.utc) + timedelta(hours=max(hours, 1))
        self.c.say(chat_id, f"{title} 부탁해요{' — 결과는 제가 직접 검수할게요' if review else ''}", cards=[])
        m = self.c.read(chat_id)["waiting"][-1]["id"]
        tid = self.c.reply(who, chat_id, [m], note_reply, "taking", title, "완료 기준", soon)["task"]["id"]
        if review:
            self.c.act(tid, 1, "review_term", term="hold", scope="task", seen=m, basis=self.c.task(tid)["review_terms"]["basis"])
        if hours < 0:
            self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now + hours * 3600, int(tid[2:]))))
        return tid

    def make_branch(self, parent, title, *, who="elm"):
        self.c.say(parent, f"{title} 시작", cards=[])
        m = self.c.read(parent)["waiting"][-1]["id"]
        self.c.reply(who, parent, [m], "", "noted")
        return self.c.start(who, message=m, title=title)["id"]

    def test_zero_one_three_and_many_actions_on_desktop_and_phone(self):
        b_plan = self.make_branch("H-1", "일정 정리")
        self.c.seen("H-1", 1 << 40)
        self.c.seen(b_plan, 1 << 40)

        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            # 0 actions: no separate Now nav/tab, no turn helper, no empty giant Now screen
            page.goto(self.url + "#now")
            page.locator(".chats:visible .chat-row").first.wait_for()
            self.assertEqual(page.locator("#nav-now, #tab-now, #tab-chats, .bottom").count(), 0)
            self.assertEqual(page.locator(".turn-assist:not(.is-empty):visible").count(), 0)
            self.assertEqual(page.locator(".turn-assist.is-empty:visible").count(), int(width > 760))  # the sidebar keeps a small "0건" tray
            self.assertEqual(page.evaluate("document.title"), "갈피")
            self.fits(page)
            self.snap(page, f"00-zero-{width}")
            page.close()
            self.assertEqual(errors, [])

        # 1 action
        t1 = self.make_task(b_plan, "회의 안건")
        self.c.contact("elm", "question", "참석자 확인", "외부 참석자도 포함할까요?", t1)
        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            self.assertEqual(box.locator(".turn-row").count(), 1)
            self.assertEqual(box.locator("[data-turn-toggle]").count(), 0)
            self.assertEqual(page.evaluate("document.title"), "(1) 갈피")
            self.fits(page)
            self.snap(page, f"01-one-{width}")
            page.close()
            self.assertEqual(errors, [])

        # 3 actions
        t2 = self.make_task(b_plan, "배포 방식")
        self.c.propose("elm", t2, "배포 창 선택", ["오전", "오후"], "오전", "트래픽이 적어요")
        t3 = self.make_task(b_plan, "문서 초안")
        self.s.done("elm", t3, 1, "completed", "초안 작성을 마쳤습니다", check=["제목 확인"])
        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            self.assertEqual(box.locator(".turn-row").count(), 3)
            self.assertEqual(box.locator("[data-turn-toggle]").count(), 0)
            self.assertEqual(page.evaluate("document.title"), "(3) 갈피")
            self.fits(page)
            self.snap(page, f"02-three-{width}")
            page.close()
            self.assertEqual(errors, [])

        # Many (6 actions): top 3 shown first, toggle reveals all 6 and collapses back
        t4 = self.make_task(b_plan, "권한 점검")
        self.c.propose("elm", t4, "임시 로그 삭제", ["삭제 진행", "보류"], "보류", "되돌릴 수 없어요", "permission", effects=["grant", "deny"])
        t5 = self.make_task(b_plan, "알림 채널")
        self.c.propose("elm", t5, "알림 받을 곳", ["메일", "메신저"], "메일", "요약 전달")
        t6 = self.make_task(b_plan, "장애 원인")
        self.s.done("elm", t6, 1, "not_completed", "로그 접근 권한이 없어 멈췄습니다")
        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            self.assertEqual(page.evaluate("document.title"), "(6) 갈피")
            self.assertEqual(box.locator(".turn-row").count(), 3)
            toggle = box.locator("[data-turn-toggle]")
            self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
            self.assertIn("+3", toggle.inner_text())
            self.fits(page)
            self.snap(page, f"03-many-collapsed-{width}")
            toggle.click()
            self.assertEqual(box.locator(".turn-row").count(), 6)
            self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
            # Every row meets minimum touch height (44px) and fits horizontally
            heights = box.locator(".turn-row").evaluate_all("(all) => all.map((e) => e.getBoundingClientRect().height)")
            self.assertTrue(all(h >= 43.5 for h in heights), heights)
            self.fits(page)
            self.snap(page, f"04-many-expanded-{width}")
            toggle.click()
            self.assertEqual(box.locator(".turn-row").count(), 3)
            self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
            page.close()
            self.assertEqual(errors, [])

    def test_warning_only_stays_separated_in_collapsed_diagnostics_and_preserves_original_text(self):
        # 1) delayed task
        t_late = self.make_task("H-1", "늦어진 보고서", hours=-4)
        # 2) unanswered silence message
        self.c.say("H-1", "아직 답이 없는 사용자 질문 원문입니다", cards=[])
        silence_id = self.c.read("H-1")["waiting"][-1]["id"]
        self.s._run(lambda db, now: db.execute("UPDATE messages SET at=? WHERE id=?", (now - 7200, silence_id)))
        # 3) Explicit delivery responsibility, preserving the original message text
        self.c.say("H-1", "확인해 줄 수 있어?", cards=[])
        ask_id = self.c.read("H-1")["waiting"][-1]["id"]
        self.c.reply("elm", "H-1", [ask_id], "내일 오전까지 확인해서 알려드리겠습니다.", "answered", contract={"v": 1, "responsibility": "deliver"})
        # Also an ordinary in-progress task so we verify it does not show in My Turn
        self.make_task("H-1", "정상 진행 작업", hours=5)

        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            page.locator(".chats:visible .chat-row").first.wait_for()
            # Zero real user actions -> no My Turn item, title stays quiet
            self.assertEqual(page.locator(".turn-assist:not(.is-empty):visible").count(), 0)
            self.assertEqual(page.evaluate("document.title"), "갈피")
            diag = page.locator(".diag-fold:visible")
            diag.wait_for()
            # Collapsed by default
            self.assertIsNone(diag.get_attribute("open"))
            self.assertIn("지연·진단", diag.locator("> summary").inner_text())
            self.assertEqual(diag.locator("> summary .diag-count").inner_text(), "3")
            self.fits(page)
            self.snap(page, f"05-warning-only-collapsed-{width}")

            # Open collapsed diagnostics: all 3 items + original warning text + diagnostic actions preserved
            diag.locator("> summary").click()
            self.assertIsNotNone(diag.get_attribute("open"))
            self.assertEqual(diag.locator("details.stuck").count(), 3)
            # Expand the loose-words warning and silence warning to check original text & controls
            words_row = diag.locator("details.stuck", has_text="내일 오전까지 확인해서 알려드리겠습니다.")
            words_row.locator("> summary").click()
            self.assertIn("말만 하고 맡은 기록이 없어요", words_row.inner_text())
            self.assertEqual(words_row.get_by_role("button", name="작업으로 맡기기").count(), 1)
            self.assertEqual(words_row.get_by_role("button", name="괜찮아요").count(), 1)
            late_row = diag.locator("details.stuck", has_text="늦어진 보고서")
            late_row.locator("> summary").click()
            self.assertEqual(late_row.get_by_role("button", name="소식 묻기").count(), 1)
            self.fits(page)
            self.snap(page, f"06-warning-only-expanded-{width}")

            # Clicking "대화 보기" navigates to the exact warning message without mutating records
            words_row.get_by_role("link", name=re.compile("대화 보기")).click()
            page.locator(".message.target", has_text="내일 오전까지 확인해서 알려드리겠습니다.").wait_for()
            page.close()
            self.assertEqual(errors, [])

    def test_multiple_independent_actions_same_branch_exact_dedup_and_pure_navigation(self):
        branch = self.make_branch("H-1", "출시 준비")
        other = self.make_branch("H-1", "별도 주제")
        self.c.say(other, "다른 갈래 안부", cards=[])
        m_other = self.c.read(other)["waiting"][-1]["id"]
        self.c.reply("elm", other, [m_other], "다른 갈래 미읽음 답장", "answered")
        self.c.seen(branch, 0)
        self.c.seen(other, 0)

        # 1. Question on T1
        t1 = self.make_task(branch, "일정 조율")
        q1 = self.c.contact("elm", "question", "확정 시각", "오후 3시로 잡을까요?", t1)["contact"]
        # 2 & 3. Two independent decisions on the SAME task T2 (one permission, one ordinary)
        t2 = self.make_task(branch, "배포 승인")
        d1 = self.c.propose("elm", t2, "외부 공지 게시", ["게시 허용", "보류"], "보류", "외부 공개 전 확인", "permission", effects=["grant", "deny"])["decision"]["id"]
        d2 = self.c.propose("elm", t2, "안내 문구 톤", ["간결하게", "자세하게"], "간결하게", "문구 스타일")["decision"]["id"]
        # 4. Live review result on T3
        t3 = self.make_task(branch, "체크리스트 초안")
        self.s.done("elm", t3, 1, "completed", "체크리스트 초안을 완성했습니다", check=["항목 누락 확인"])
        # 5. Report consent request on T4
        t4 = self.make_task(branch, "성능 측정", review=True)
        self.s.done("elm", t4, 1, "completed", "기준선 측정 완료", evidence=["기준선 측정 근거 로그"], check=["지표 확인"])
        self.c.withdraw_request("elm", t4, "추가 측정 1회", 2, "재측정", datetime.now(timezone.utc) + timedelta(hours=2))
        self.c.ask_report("elm", t4, 3, "결론이 같으면 검수 없이 바로 알려도 될까요?")
        # 6 & 7. Task T5 with BOTH an open decision AND a live review result
        t5 = self.make_task(branch, "릴리스 노트")
        d3 = self.c.propose("elm", t5, "변경 범위 표기", ["요약만", "전체 목록"], "요약만", "독자 가독성")["decision"]["id"]
        self.s.done("elm", t5, 1, "completed", "릴리스 노트 초안을 작성했습니다", check=["문구 확인"])

        def snapshot():
            return self.s._run(lambda db, now: {
                "tasks": [tuple(r) for r in db.execute("SELECT id,state,holder,turn,result FROM tasks ORDER BY id")],
                "decisions": [tuple(r) for r in db.execute("SELECT id,choice FROM decisions ORDER BY id")],
                "contacts": [tuple(r) for r in db.execute("SELECT id,status,answer FROM contacts ORDER BY id")],
                "events": db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "other_read": db.execute("SELECT read FROM chats WHERE id=?", (int(other[2:]),)).fetchone()["read"],
            })

        before = snapshot()

        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            self.assertEqual(page.evaluate("document.title"), "(7) 갈피")
            # Expand all 7 independent actions in the same branch
            box.locator("[data-turn-toggle]").click()
            self.assertEqual(box.locator(".turn-row").count(), 7)
            self.assertEqual(box.locator(".turn-row .badge.perm", has_text="권한 고르기").count(), 1)

            # Verify exact-duplicate aggregation only: duplicating D-1 in synthetic state collapses to 7, never merges distinct cards
            dedup_count = page.evaluate("""() => {
              const dup = structuredClone(state);
              const dItem = dup.mine.find((x) => x.kind === "decision" && x.decisions.some((d) => d.status === "open"));
              dup.mine.push(structuredClone(dItem));
              return myTurnItems(dup).length;
            }""")
            self.assertEqual(dedup_count, 7)

            self.fits(page)
            self.snap(page, f"07-same-branch-multi-{width}")

            # Click through multiple independent cards in the SAME branch (including same-branch card-to-card jump on desktop)
            targets = [
                ("확정 시각", f"ask-{q1}"),
                ("외부 공지 게시", f"ask-{d1}"),
                ("안내 문구 톤", f"ask-{d2}"),
                ("체크리스트 초안", f"ask-R-{t3}"),
                ("성능 측정", f"ask-P-{t4}"),
                ("변경 범위 표기", f"ask-{d3}"),
                ("릴리스 노트", f"ask-R-{t5}"),
            ]
            for label, dom_id in targets:
                with self.subTest(width=width, label=label):
                    if width < 500:
                        page.goto(self.url + "#chats")
                        if box.locator("[data-turn-toggle][aria-expanded='false']").count():
                            box.locator("[data-turn-toggle]").click()
                    box.locator(".turn-row", has=page.locator("strong", has_text=re.compile(f"^{re.escape(label)}$"))).click()
                    page.wait_for_function("(id) => document.activeElement?.id === id", arg=dom_id)
                    if dom_id == f"ask-{d1}":
                        self.snap(page, f"08-same-branch-jumped-{width}")

            # Pure navigation: zero answers, decisions, permissions, acceptances, consents, or other-branch read changes
            self.assertEqual(snapshot(), before)
            self.assertEqual(errors, [])
            page.close()

    def test_disjoint_assistants_visibility_boundaries_and_hidden_assistant(self):
        elm_branch = self.make_branch("H-1", "엘름 기획", who="elm")
        # Create lark's base conversation and branch
        lark_base = next(c["id"] for c in self.c.state()["chats"] if c["who"] == "lark" and c["base"])
        lark_branch = self.make_branch(lark_base, "라크 점검", who="lark")

        t_elm = self.make_task(elm_branch, "엘름 확인 건", who="elm")
        d_elm = self.c.propose("elm", t_elm, "엘름 방향 선택", ["안 A", "안 B"], "안 A", "방향 결정")["decision"]["id"]

        t_lark = self.make_task(lark_branch, "라크 확인 건", who="lark")
        q_lark = self.c.contact("lark", "question", "라크 질문", "보관 기간을 며칠로 할까요?", t_lark)["contact"]

        # Inter-assistant task (lark -> elm) and assistant self-registered task (own): must NOT leak into My Turn
        self.s.create_task("lark", "비서끼리 작업", "내부 협업", "끝", "elm", next_check=datetime.now(timezone.utc) + timedelta(hours=3))
        self.s.create_task("elm", "비서 자체 작업", "자체 점검", "끝", "elm", next_check=datetime.now(timezone.utc) + timedelta(hours=3))

        self.c.seen(elm_branch, 0)
        self.c.seen(lark_branch, 0)
        lark_read_before = self.s._run(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (int(lark_branch[2:]),)).fetchone()["read"])

        # Hide elm: elm collapses into 숨긴 비서 in the branch list, while elm's user action remains attributed to elm
        self.c.hide("elm", True)

        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            rows = box.locator(".turn-row").all_inner_texts()
            self.assertEqual(len(rows), 2)
            joined = "\n".join(rows)
            self.assertIn("엘름 방향 선택", joined)
            self.assertIn("elm · 엘름 기획", joined)
            self.assertIn("라크 질문", joined)
            self.assertIn("lark · 라크 점검", joined)
            self.assertNotIn("비서끼리 작업", joined)
            self.assertNotIn("비서 자체 작업", joined)
            # elm stays tucked under 숨긴 비서
            self.assertIn("숨긴 비서 (1)", page.locator(".tucked-head:visible").inner_text())
            self.fits(page)
            self.snap(page, f"09-disjoint-assistant-{width}")

            # Open elm's action: jumps directly to elm's branch & card without touching lark's read cursor or unhiding elm
            box.locator(".turn-row", has_text="엘름 방향 선택").click()
            page.wait_for_function("(id) => document.activeElement?.id === id", arg=f"ask-{d_elm}")
            self.assertEqual(self.c.state()["hidden"], ["elm"])
            lark_read_after = self.s._run(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (int(lark_branch[2:]),)).fetchone()["read"])
            self.assertEqual(lark_read_after, lark_read_before)
            self.assertEqual(errors, [])
            page.close()

    def test_desktop_sidebar_toggle_preserves_scroll_draft_and_ime_and_keyboard_a11y(self):
        branch = self.make_branch("H-1", "작성 중인 갈래")
        for i in range(18):
            self.c.say(branch, f"이전 대화 {i}", cards=[])
            m = self.c.read(branch)["waiting"][-1]["id"]
            self.c.reply("elm", branch, [m], f"이전 응답 {i}", "answered")
        # Create 4 actions so toggle exists + 1 stalled warning so diagnostics fold exists
        for i in range(4):
            t = self.make_task("H-1", f"할 일 {i}")
            self.c.propose("elm", t, f"결정 {i}", ["예", "아니오"], "예", "이유")
        self.make_task("H-1", "지연 진단 건", hours=-3)

        page, errors = self.open_page(1280, 850)
        page.goto(self.url + f"#chat/{branch}")
        composer = page.locator(".composer textarea")
        composer.wait_for()
        page.locator("#my-turn .turn-row").first.wait_for()

        # Scroll chat up a bit and type draft + active IME composition
        page.evaluate("() => { const s = document.querySelector('main .scroll'); s.scrollTop = 120; window.__box = document.querySelector('.composer textarea'); }")
        scroll_before = page.evaluate("() => document.querySelector('main .scroll').scrollTop")
        composer.focus()
        composer.fill("작성 중 초안 ")
        cdp = page.context.new_cdp_session(page)
        cdp.send("Input.imeSetComposition", {"text": "ㅎ", "selectionStart": 1, "selectionEnd": 1})

        # Background state refresh while composing in composer updates sidebar without breaking IME composition
        t_extra = self.make_task("H-1", "실시간 추가 건")
        self.c.propose("elm", t_extra, "실시간 결정", ["예", "아니오"], "예", "이유")
        page.evaluate("refresh(true)")
        page.locator("#my-turn .turn-title .count", has_text="5").wait_for()
        self.assertTrue(page.evaluate("() => window.__box.isConnected && document.activeElement === window.__box"))
        cdp.send("Input.insertText", {"text": "한"})
        self.assertEqual(composer.input_value(), "작성 중 초안 한")

        # Toggle My Turn expansion and Diagnostics fold via sidebar without losing composer DOM, draft, or chat scroll
        page.locator("#my-turn [data-turn-toggle]").click()
        self.assertEqual(page.locator("#my-turn .turn-row").count(), 5)
        page.locator("#diag-slot .diag-fold > summary").click()
        self.assertIsNotNone(page.locator("#diag-slot .diag-fold").get_attribute("open"))

        self.assertTrue(page.evaluate("() => window.__box.isConnected"))
        self.assertEqual(composer.input_value(), "작성 중 초안 한")
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('main .scroll').scrollTop"), scroll_before, delta=2)

        # Whole-panel collapse via sidebar preserves composer DOM, draft, scroll, and stays collapsed during live IME refresh
        collapse = page.locator("#my-turn [data-turn-collapse]")
        collapse.click()
        self.assertEqual(collapse.get_attribute("aria-expanded"), "false")
        self.assertEqual(page.locator("#my-turn .turn-row").count(), 0)
        self.assertTrue(page.evaluate("() => window.__box.isConnected"))
        self.assertEqual(composer.input_value(), "작성 중 초안 한")
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('main .scroll').scrollTop"), scroll_before, delta=2)

        composer.focus()
        cdp.send("Input.imeSetComposition", {"text": "ㄱ", "selectionStart": 1, "selectionEnd": 1})
        t_extra2 = self.make_task("H-1", "접힘 중 실시간 추가 건")
        self.c.propose("elm", t_extra2, "접힘 중 결정", ["예", "아니오"], "예", "이유")
        page.evaluate("refresh(true)")
        page.locator("#my-turn .turn-title .count", has_text="6건").wait_for()
        # Still collapsed, composer still focused with active IME intact
        self.assertEqual(page.locator("#my-turn [data-turn-collapse]").get_attribute("aria-expanded"), "false")
        self.assertEqual(page.locator("#my-turn .turn-row").count(), 0)
        self.assertTrue(page.evaluate("() => window.__box.isConnected && document.activeElement === window.__box"))
        cdp.send("Input.insertText", {"text": "글"})
        self.assertEqual(composer.input_value(), "작성 중 초안 한글")

        # Keyboard activation on whole-panel collapse & 3-vs-all toggle & row
        collapse = page.locator("#my-turn [data-turn-collapse]")
        collapse.focus()
        page.keyboard.press("Space")
        self.assertEqual(collapse.get_attribute("aria-expanded"), "true")
        self.assertEqual(page.locator("#my-turn .turn-row").count(), 6)
        self.assertEqual(page.evaluate("() => document.activeElement?.matches('[data-turn-collapse]')"), True)
        toggle = page.locator("#my-turn [data-turn-toggle]")
        toggle.focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.locator("#my-turn .turn-row").count(), 3)
        self.assertEqual(page.evaluate("() => document.activeElement?.matches('[data-turn-toggle]')"), True)
        first_row = page.locator("#my-turn .turn-row").first
        first_row.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => /^ask-D-/.test(document.activeElement?.id || '')")
        self.assertEqual(errors, [])
        page.close()

    def test_persistent_whole_panel_collapse_across_counts_reload_and_zero_transition(self):
        b_work = self.make_branch("H-1", "집중 갈래")
        self.c.seen("H-1", 1 << 40)
        self.c.seen(b_work, 1 << 40)

        t1 = self.make_task(b_work, "안건 하나")
        d1 = self.c.propose("elm", t1, "첫 번째 결정", ["안 1", "안 2"], "안 1", "이유")["decision"]["id"]

        def record_snapshot():
            return self.s._run(lambda db, now: {
                "tasks": [tuple(r) for r in db.execute("SELECT id,state,holder,turn,result FROM tasks ORDER BY id")],
                "decisions": [tuple(r) for r in db.execute("SELECT id,choice FROM decisions ORDER BY id")],
                "contacts": [tuple(r) for r in db.execute("SELECT id,status,answer FROM contacts ORDER BY id")],
                "events": db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            })

        # 1 -> collapse -> 3 -> 5 (count changes while collapsed) -> reload -> reopen (top 3 vs all 5)
        for width in (1280, 390):
            with self.subTest(phase="1-3-many-reload", width=width):
                page, errors = self.open_page(width, 844 if width < 500 else 850)
                page.goto(self.url)
                box = page.locator(".turn-assist:visible")
                collapse = box.locator("[data-turn-collapse]")
                collapse.wait_for()
                # Accessible 44px touch target and valid aria-controls even for 1 item
                self.assertGreaterEqual(collapse.bounding_box()["height"], 43.5)
                self.assertEqual(collapse.get_attribute("aria-expanded"), "true")
                panel_id = collapse.get_attribute("aria-controls")
                self.assertTrue(panel_id and page.locator(f"#{panel_id}").count() == 1)
                self.assertIn("내 차례", collapse.inner_text())
                self.assertIn("1건", collapse.inner_text())
                self.assertEqual(box.locator("[data-turn-toggle]").count(), 0)

                before = record_snapshot()
                collapse.click()
                self.assertEqual(collapse.get_attribute("aria-expanded"), "false")
                self.assertEqual(box.locator(".turn-row").count(), 0)
                self.assertIn("내 차례", collapse.inner_text())
                self.assertIn("1건", collapse.inner_text())
                self.assertIn("펼치기", collapse.inner_text())
                self.assertEqual(page.evaluate("() => localStorage.getItem('my-turn')"), "folded")
                self.assertEqual(record_snapshot(), before)
                self.fits(page)
                self.snap(page, f"10-collapse-1-folded-{width}")
                page.close()
                self.assertEqual(errors, [])

        # Grow to 3 items and verify a browser with collapsed preference stays collapsed at 3건, then grows to 5건 and survives reload
        t2 = self.make_task(b_work, "안건 둘")
        self.c.contact("elm", "question", "두 번째 질문", "언제 확인하실까요?", t2)
        t3 = self.make_task(b_work, "안건 셋")
        self.s.done("elm", t3, 1, "completed", "세 번째 결과 초안", check=["요약 확인"])

        t4 = self.make_task(b_work, "안건 넷")
        d4 = self.c.propose("elm", t4, "네 번째 결정", ["예", "아니오"], "예", "이유")["decision"]["id"]
        t5 = self.make_task(b_work, "안건 다섯")
        d5 = self.c.propose("elm", t5, "다섯 번째 결정", ["가", "나"], "가", "이유")["decision"]["id"]

        for width in (1280, 390):
            with self.subTest(phase="count-change-and-reload", width=width):
                page, errors = self.open_page(width, 844 if width < 500 else 850)
                # Start collapsed at 5 items, simulate live count change to 6 while collapsed, and reload
                page.goto(self.url)
                box = page.locator(".turn-assist:visible")
                box.locator("[data-turn-collapse]").wait_for()
                # Collapse from open state
                box.locator("[data-turn-collapse]").click()
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "false")
                self.assertEqual(box.locator(".turn-row").count(), 0)
                self.assertEqual(box.locator("[data-turn-toggle]").count(), 0)
                self.assertIn("5건", box.locator("[data-turn-collapse]").inner_text())
                # Live count change while collapsed (5 -> 6): count updates without unexpected expansion
                t_live = self.make_task(b_work, f"실시간 추가 {width}")
                d_live = self.c.propose("elm", t_live, f"실시간 결정 {width}", ["예", "아니오"], "예", "이유")["decision"]["id"]
                page.evaluate("refresh(true)")
                box.locator("[data-turn-collapse] .count", has_text="6건").wait_for()
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "false")
                self.assertEqual(box.locator(".turn-row").count(), 0)
                # Reload preserves collapsed state with updated count
                page.reload()
                box.locator("[data-turn-collapse]").wait_for()
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "false")
                self.assertEqual(box.locator(".turn-row").count(), 0)
                self.assertIn("6건", box.locator("[data-turn-collapse]").inner_text())
                self.fits(page)
                self.snap(page, f"12-collapse-many-folded-reloaded-{width}")

                # Re-open shows top 3 + separate 3-vs-all toggle (both >= 44px and non-confusing)
                box.locator("[data-turn-collapse]").click()
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "true")
                self.assertEqual(box.locator(".turn-row").count(), 3)
                toggle = box.locator("[data-turn-toggle]")
                self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
                self.assertIn("전체 보기 (+3)", toggle.inner_text())
                self.assertGreaterEqual(toggle.bounding_box()["height"], 43.5)
                self.fits(page)
                self.snap(page, f"13-collapse-many-reopened-top3-{width}")

                # Expand 3 -> all 6, then verify whole-panel collapse still collapses everything cleanly
                toggle.click()
                self.assertEqual(box.locator(".turn-row").count(), 6)
                self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
                self.assertIn("상위 3건만 보기", toggle.inner_text())
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "true")
                self.fits(page)
                self.snap(page, f"14-collapse-many-reopened-all-{width}")

                box.locator("[data-turn-collapse]").click()
                self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "false")
                self.assertEqual(box.locator(".turn-row").count(), 0)
                self.assertEqual(box.locator("[data-turn-toggle]").count(), 0)
                self.c.withdraw("elm", d_live, "테스트 정리")
                page.close()
                self.assertEqual(errors, [])

    def test_zero_items_hides_helper_but_remembers_collapsed_preference_on_zero_to_nonzero(self):
        b_work = self.make_branch("H-1", "전환 확인")
        self.c.seen("H-1", 1 << 40)
        self.c.seen(b_work, 1 << 40)

        t1 = self.make_task(b_work, "임시 결정 건")
        d1 = self.c.propose("elm", t1, "선택 1", ["예", "아니오"], "예", "이유")["decision"]["id"]
        t2 = self.make_task(b_work, "둘째 결정 건")
        d2 = self.c.propose("elm", t2, "선택 2", ["예", "아니오"], "예", "이유")["decision"]["id"]
        t3 = self.make_task(b_work, "셋째 결정 건")
        d3 = self.c.propose("elm", t3, "선택 3", ["예", "아니오"], "예", "이유")["decision"]["id"]

        contexts = []
        for width in (1280, 390):
            page, errors = self.open_page(width, 844 if width < 500 else 850)
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator("[data-turn-collapse]").wait_for()
            self.assertEqual(box.locator(".turn-row").count(), 3)
            box.locator("[data-turn-collapse]").click()
            self.assertEqual(box.locator("[data-turn-collapse]").get_attribute("aria-expanded"), "false")
            self.assertIn("3건", box.locator("[data-turn-collapse]").inner_text())
            self.fits(page)
            self.snap(page, f"11-collapse-3-folded-{width}")
            contexts.append((width, page, errors))

        # Resolve all 3 items -> count becomes 0 -> helper hides completely while localStorage remembers 'folded'
        for d in (d1, d2, d3):
            self.c.withdraw("elm", d, "정리됨")

        for width, page, errors in contexts:
            page.evaluate("refresh(true)")
            page.locator(".turn-assist:not(.is-empty):visible").wait_for(state="detached")
            self.assertEqual(page.evaluate("document.title"), "갈피")
            self.assertEqual(page.evaluate("() => localStorage.getItem('my-turn')"), "folded")
            self.fits(page)
            self.snap(page, f"15-zero-after-folded-{width}")

        # 0 -> nonzero: new item arrives -> helper reappears STILL collapsed with count '1건'
        t_new = self.make_task(b_work, "새 도착 건")
        d_new = self.c.propose("elm", t_new, "새로 도착한 결정", ["진행", "보류"], "진행", "확인 필요")["decision"]["id"]

        for width, page, errors in contexts:
            page.evaluate("refresh(true)")
            box = page.locator(".turn-assist:visible")
            collapse = box.locator("[data-turn-collapse]")
            collapse.wait_for()
            self.assertEqual(collapse.get_attribute("aria-expanded"), "false")
            self.assertIn("내 차례", collapse.inner_text())
            self.assertIn("1건", collapse.inner_text())
            self.assertEqual(box.locator(".turn-row").count(), 0)
            self.assertEqual(page.evaluate("document.title"), "(1) 갈피")
            self.fits(page)
            self.snap(page, f"16-zero-to-nonzero-still-folded-{width}")

            # User can open at any time and jump directly to the exact card
            collapse.click()
            self.assertEqual(collapse.get_attribute("aria-expanded"), "true")
            box.locator(".turn-row", has_text="새로 도착한 결정").click()
            page.wait_for_function("(id) => document.activeElement?.id === id", arg=f"ask-{d_new}")
            self.assertEqual(errors, [])
            page.close()

    def test_collapsed_diagnostics_does_not_leak_hidden_folds_on_task_screen_and_remains_discoverable(self):
        # Create an active standing role and a delayed warning so sidebar diagnostics holds both
        self.c.standing_create("user", "H-1", "상시 모니터링", "매일 상태를 지켜봄", user_direct=True)
        self.make_task("H-1", "지연 경보", hours=-3)
        t_open = self.make_task("H-1", "검수 조건 확인할 작업")

        page, errors = self.open_page(1280, 850)
        page.goto(self.url + f"#task/{t_open}")
        diag = page.locator("#diag-slot .diag-fold")
        diag.wait_for()
        self.assertIsNone(diag.get_attribute("open"))
        # Closed sidebar diagnostics must not mount hidden inner details.fold or .stuck ahead of <main>
        self.assertEqual(diag.locator("details.fold, details.stuck").count(), 0)
        # Task page's own standing fold is the first matching details.fold summary and is visible & clickable
        task_fold = page.locator("details.fold summary", has_text="지속 역할").first
        self.assertTrue(task_fold.is_visible())
        # Opening sidebar diagnostics immediately mounts and exposes both delayed warning and standing role
        diag.locator("> summary").click()
        self.assertIsNotNone(diag.get_attribute("open"))
        self.assertEqual(diag.locator("details.stuck").count(), 1)
        standing_fold = diag.locator("details.fold summary", has_text="지속 역할 1개")
        standing_fold.wait_for()
        standing_fold.click()
        diag.get_by_text("상시 모니터링").wait_for()
        # Closing diagnostics clears the inner body cleanly again
        diag.locator("> summary").click()
        self.assertIsNone(diag.get_attribute("open"))
        self.assertEqual(diag.locator("details.fold, details.stuck").count(), 0)
        self.assertEqual(errors, [])
        page.close()


if __name__ == "__main__":
    unittest.main()
