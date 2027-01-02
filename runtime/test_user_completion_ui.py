"""Completion through the synthetic authenticated web application."""

from test_ui import Page
from datetime import datetime, timedelta, timezone


class CompletionWeb(Page):
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine != "chromium":
            self.browser = getattr(self.play, self.engine).launch()
            self.addCleanup(self.browser.close)

    def test_menu_confirm_undo_and_legacy_archive(self):
        ids = self.grow("합성 갈래", "이전 보관")
        self.c.change("user", ids["이전 보관"], archived=True, anyway=True)
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url + "#chats")
        row = page.locator(".branch-row", has=page.locator("strong", has_text="합성 갈래"))
        row.hover()
        row.locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        dialog = page.locator("dialog")
        dialog.get_by_text("이 갈래를 완료할까요?").wait_for()
        dialog.get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").get_by_text("완료됨 ·").wait_for()
        self.assertTrue(self.c.completion_state(ids["합성 갈래"])["completed"])
        self.assertFalse(self.c.show(ids["합성 갈래"])["chat"]["archived"])
        page.locator(".went").get_by_role("button", name="실행 취소").click()
        page.locator(".went").wait_for(state="hidden")
        self.assertFalse(self.c.completion_state(ids["합성 갈래"])["completed"])
        page.locator(".keep input").click()
        old = page.locator(".branch-row", has=page.locator("strong", has_text="이전 보관"))
        old.get_by_text("보관됨").wait_for()
        self.assertFalse(self.c.completion_state(ids["이전 보관"])["completed"])
        self.assertEqual(errors, [])

    def test_stale_preview_and_undo_rejected_by_http(self):
        branch = self.grow("경합 갈래")["경합 갈래"]
        page = self.browser.new_page()
        page.goto(self.url)
        def get():
            return page.evaluate("id => fetch('/api/completion/' + id).then(r => r.json())", branch)
        def post(data):
            return page.evaluate("""([id, data]) => fetch('/api/completion/' + id, {
                method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
            }).then(async r => [r.status, await r.json()])""", [branch, data])
        first = get()
        self.c.say(branch, "새 합성 메시지")
        status, _ = post({"completed": True, "version": first["completion"]["version"], "witness": first["witness"]})
        self.assertEqual(status, 409)
        preview = get()
        status, done = post({"completed": True, "version": preview["completion"]["version"], "witness": preview["witness"]})
        self.assertEqual(status, 200)
        self.c.say(branch, "완료 후 새 말")
        self.assertFalse(self.c.completion_state(branch)["completed"])
        status, _ = post({"completed": False, "version": done["version"]})
        self.assertEqual(status, 409)

    def test_two_tabs_do_not_undo_a_newer_completion(self):
        branch = self.grow("두 탭 갈래")["두 탭 갈래"]
        context = self.browser.new_context()
        self.addCleanup(context.close)
        first, second = context.new_page(), context.new_page()
        first.goto(self.url)
        second.goto(self.url)
        def get(page):
            return page.evaluate("id => fetch('/api/completion/' + id).then(r => r.json())", branch)
        def post(page, data):
            return page.evaluate("""([id, data]) => fetch('/api/completion/' + id, {
                method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
            }).then(async r => [r.status, await r.json()])""", [branch, data])
        a, b = get(first), get(second)
        args = lambda p: {"completed": True, "version": p["completion"]["version"], "witness": p["witness"]}
        status, old = post(first, args(a))
        self.assertEqual(status, 200)
        self.assertEqual(post(second, args(b))[0], 409)
        status, resumed = post(second, {"completed": False, "version": old["version"]})
        self.assertEqual(status, 200)
        status, newer = post(second, args(get(second)))
        self.assertEqual(status, 200)
        self.assertGreater(newer["version"], resumed["version"])
        self.assertEqual(post(first, {"completed": False, "version": old["version"]})[0], 409)
        self.assertEqual(self.c.completion_state(branch), newer)

    def test_unauthenticated_cannot_complete(self):
        branch = self.grow("인증 갈래")["인증 갈래"]
        self.web._logged_in = lambda request: False
        page = self.browser.new_page()
        response = page.request.post(self.url + "api/completion/" + branch,
                                     headers={"Origin": self.url.rstrip("/")},
                                     data={"completed": True, "version": 0, "witness": {"events": 0, "messages": 0}})
        self.assertEqual(response.status, 401)
        self.assertFalse(self.c.completion_state(branch)["completed"])

    def test_cross_origin_and_missing_witness_are_refused(self):
        branch = self.grow("출처 갈래")["출처 갈래"]
        page = self.browser.new_page()
        page.goto(self.url)
        body = {"completed": True, "version": 0, "witness": {"events": 0, "messages": 0}}
        wrong = page.request.post(self.url + "api/completion/" + branch, headers={"Origin": "https://elsewhere.example"}, data=body)
        self.assertEqual(wrong.status, 403)
        missing = page.request.post(self.url + "api/completion/" + branch, headers={"Origin": self.url.rstrip("/")}, data={"completed": True, "version": 0})
        self.assertEqual(missing.status, 400)
        self.assertFalse(self.c.completion_state(branch)["completed"])

    def test_pending_permission_is_shown_and_untouched(self):
        branch = self.grow("확인 갈래")["확인 갈래"]
        self.c.say(branch, "합성 요청")
        message = self.c.read(branch)["waiting"][-1]["id"]
        task = self.c.reply("elm", branch, [message], "맡을게요", "taking", "합성 작업", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        question = self.c.contact("elm", "question", "합성 공개 여부", "공개할까요?", task, asks="permission")["contact"]
        decision = self.c.propose("elm", task, "합성 권한 결정", ["허용", "거절"], "", "합성 확인", "permission", effects=["grant", "deny"])["decision"]["id"]
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chats")
        reads = []
        page.on("request", lambda req: reads.append(req.url) if req.method == "GET" and
                (req.url.endswith("/api/completion/" + branch) or req.url.endswith("/api/chats/" + branch)) else None)
        row = page.locator(".branch-row", has=page.locator("strong", has_text="확인 갈래"))
        row.hover()
        row.locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        dialog = page.locator("dialog")
        dialog.get_by_text("합성 공개 여부").wait_for()
        dialog.get_by_text("합성 권한 결정").wait_for()
        dialog.get_by_text("합성 작업").wait_for()
        self.assertEqual([url.rsplit("/", 2)[-2] for url in reads][-2:], ["completion", "chats"])
        dialog.get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").get_by_text("완료됨 ·").wait_for()
        self.assertEqual(self.s.get(question)["status"], "open")
        self.assertEqual(next(d for d in self.c.about(task)["decisions"] if d["id"] == decision)["status"], "open")
        self.assertEqual(self.s.get(task)["state"], "open")
        self.assertTrue(any(item.get("question", {}).get("id") == question for item in self.c.state()["mine"]))
        page.locator(".turn-assist:visible").get_by_text("합성 공개 여부").wait_for()

    def test_pending_review_stays_in_user_turn_after_completion(self):
        branch = self.grow("검수 갈래")["검수 갈래"]
        self.c.say(branch, "결과는 내가 검수할게")
        message = self.c.read(branch)["waiting"][-1]["id"]
        task = self.c.reply("elm", branch, [message], "맡을게요", "taking", "검수 작업", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.classify(task, "hold")
        self.c.done("elm", task, 1, "completed", "합성 결과", ["합성 근거"])
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chats")
        row = page.locator(".branch-row", has=page.locator("strong", has_text="검수 갈래"))
        row.hover()
        row.locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        dialog = page.locator("dialog")
        dialog.get_by_text("검수 작업").wait_for()
        dialog.get_by_text("합성 결과").wait_for()
        dialog.get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").get_by_text("완료됨 ·").wait_for()
        self.assertEqual(self.c.task(task)["view"], "review")
        page.locator(".turn-assist:visible").get_by_text("검수 작업").wait_for()

    def test_assistant_answer_reopens_completed_branch_on_screen(self):
        branch = self.grow("새 답 갈래")["새 답 갈래"]
        self.c.say(branch, "아직 답을 기다리는 합성 말")
        message = self.c.read(branch)["waiting"][-1]["id"]
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chats")
        row = page.locator(".branch-row", has=page.locator("strong", has_text="새 답 갈래"))
        row.hover()
        row.locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        dialog = page.locator("dialog")
        dialog.get_by_text("아직 답을 기다리는 합성 말").wait_for()
        dialog.get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").get_by_text("완료됨 ·").wait_for()
        old = self.c.completion_state(branch)["version"]
        self.c.reply("elm", branch, [message], "합성 답", "answered")
        page.wait_for_function("id => chat(id) && !chat(id).completion.completed", arg=branch)
        row.wait_for()
        self.assertGreater(self.c.completion_state(branch)["version"], old)
        page.locator(".went").wait_for(state="hidden")

    def test_empty_branch_returns_to_its_original_message_and_undo_returns(self):
        branch = self.grow("빈 갈래")["빈 갈래"]
        start = self.c.show(branch)["start"]
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chat/" + branch)
        page.get_by_role("button", name="원래 대화에서 계속").click()
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").wait_for()
        self.assertEqual(page.evaluate("location.hash"), f"#chat/{start['chat']}/{start['id']}")
        page.locator(".went").get_by_role("button", name="실행 취소").click()
        page.wait_for_function("id => location.hash === '#chat/' + id", arg=branch)

    def test_completed_parent_keeps_child_visible(self):
        ids = self.grow("상위", ("하위", "상위"))
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chats")
        parent = page.locator(".branch-row", has=page.locator("strong", has_text="상위"))
        parent.hover()
        parent.locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        page.locator("dialog").get_by_text("하위 갈래 1개는 그대로 남아요.").wait_for()
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").get_by_text("하위 갈래가 열려 있어 목록에 남아요").wait_for()
        page.locator(".branch-row", has=page.locator("strong", has_text="하위")).wait_for()
        self.assertFalse(self.c.completion_state(ids["하위"])["completed"])

    def test_reopen_when_legacy_archive_and_completion_overlap(self):
        branch = self.grow("겹친 갈래")["겹친 갈래"]
        self.c.set_completion("user", branch, True, 0)
        self.c.change("user", branch, archived=True)
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        page.goto(self.url + "#chat/" + branch)
        page.get_by_role("button", name="다시 열기").click()
        page.locator(".composer").wait_for()
        shown = self.c.show(branch)["chat"]
        self.assertFalse(shown["archived"])
        self.assertFalse(shown["completion"]["completed"])

    def test_review_and_permission_can_still_be_pressed_on_a_completed_branch(self):
        for width in (1200, 390):
            with self.subTest(width=width):
                review_branch = self.grow(f"검수 누르기 {width}")[f"검수 누르기 {width}"]
                permission_branch = self.grow(f"권한 누르기 {width}")[f"권한 누르기 {width}"]

                def work(branch, title):
                    self.c.say(branch, "결과는 내가 검수할게")
                    message = self.c.read(branch)["waiting"][-1]["id"]
                    return self.c.reply("elm", branch, [message], "맡을게요", "taking", title, "끝",
                                        datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]

                reviewed = work(review_branch, f"누를 검수 {width}")
                self.classify(reviewed, "hold")
                self.c.done("elm", reviewed, 1, "completed", "합성 결과", ["합성 근거"])
                asked = work(permission_branch, f"누를 권한 {width}")
                decision = self.c.propose("elm", asked, "합성 권한 결정", ["허용", "거절"], "", "합성 확인", "permission",
                                          effects=["grant", "deny"])["decision"]["id"]
                for branch in (review_branch, permission_branch):
                    self.c.set_completion("user", branch, True, self.c.completion_state(branch)["version"])
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.url + "#chat/" + permission_branch)
                page.get_by_text("완료한 갈래예요.").wait_for()
                page.locator("#main .permission-card").get_by_role("button", name="허용 허용").click()
                if page.locator("dialog[open]").count():
                    page.locator("dialog").locator("[type=submit]").click()
                page.locator(".composer").wait_for()  # pressing it is news: the branch opens again
                self.assertNotEqual(next(d for d in self.c.about(asked)["decisions"] if d["id"] == decision)["status"], "open")
                self.assertFalse(self.c.completion_state(permission_branch)["completed"])

                page.goto(self.url + "#chat/" + review_branch)
                page.get_by_text("완료한 갈래예요.").wait_for()
                page.locator("#main").get_by_role("button", name="수락하고 끝내기").click()
                if page.locator("dialog[open]").count():
                    page.locator("dialog").locator("[type=submit]").click()
                page.get_by_text("수락했어요. 작업이 완료됐어요.").wait_for()
                self.assertEqual(self.s.get(reviewed)["state"], "closed")
                self.assertEqual(errors, [])
                page.close()

    def test_complete_undo_and_resume_by_finger_on_a_phone(self):
        branch = self.grow("손가락 갈래")["손가락 갈래"]
        context = self.browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url + "#chats")
        fits = lambda: page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        row = page.locator("#main .branch-row", has=page.locator("strong", has_text="손가락 갈래"))

        def complete():
            row.locator(".row-more").tap()
            page.get_by_role("menuitem", name="완료하기").tap()
            page.locator("dialog").get_by_text("이 갈래를 완료할까요?").wait_for()
            self.assertTrue(fits())
            page.locator("dialog").get_by_role("button", name="완료", exact=True).tap()
            page.locator(".went").get_by_text("완료됨 ·").wait_for()
            self.assertTrue(fits())

        complete()
        page.locator(".went").get_by_role("button", name="실행 취소").tap()
        page.locator(".went").wait_for(state="hidden")
        row.wait_for()
        self.assertFalse(self.c.completion_state(branch)["completed"])
        page.wait_for_timeout(600)  # a tap on the row that has just moved under the finger is not taken
        complete()
        page.goto(self.url + "#chat/" + branch)
        page.get_by_role("button", name="다시 열기").tap()
        page.locator(".composer").wait_for()
        self.assertFalse(self.c.completion_state(branch)["completed"])
        self.assertTrue(fits())
        self.assertEqual(errors, [])


class CompletionWebKit(CompletionWeb):
    engine = "webkit"
