"""Runs the real process and talks to it over HTTP with the MCP client and a plain HTTP client."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from admin import Tokens, hash_password, write_private
from chat import Chats
from store import Store
from web import rich

HERE = Path(__file__).parent
TEST_TOKENS = {"lark": "lark-" + "m" * 40, "elm": "elm-" + "d" * 40}
PASSWORD = "test password only"


def register(folder, names):
    write_private(folder / "tokens", "".join(f"{n}:{hashlib.sha256(TEST_TOKENS[n].encode()).hexdigest()}\n" for n in names))


def classify(case, task, term="no_effect"):
    inputs = case.ok("elm", "get_record", ref=task)["review_terms"]["pending_inputs"]
    for item in inputs:
        text = item["text"]
        case.ok("elm", "record_review_term", task=task, turn=1, term=term, source_message=item["source_message"],
                quote=text, quote_start=0, quote_end=len(text), reason="합성 원문 대조")


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.data = Path(temp.name)
        register(cls.data, TEST_TOKENS)
        write_private(cls.data / "web-password", hash_password(PASSWORD))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cls.url = f"http://localhost:{port}"
        cls.log = open(cls.data / "log", "w+")
        cls.addClassCleanup(cls.log.close)
        cls.process = subprocess.Popen(
            [sys.executable, HERE / "server.py", "--data", cls.data, "serve", "--require-card-order", "v1", "--host-name", "localhost", "--port", str(port)],
            stdout=cls.log, stderr=cls.log)
        cls.addClassCleanup(cls.process.wait)
        cls.addClassCleanup(cls.process.terminate)
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(cls.url + "/login")
                return
            except httpx.TransportError:
                if cls.process.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError((cls.data / "log").read_text())
                time.sleep(0.05)

    def call(self, who, *calls):
        async def go():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {TEST_TOKENS[who]}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    if not calls:
                        return (await session.list_tools()).tools
                    return [await session.call_tool(name, args) for name, args in calls]
        return asyncio.run(go())

    def ok(self, who, name, **args):
        result = self.call(who, (name, args))[0]
        self.assertFalse(result.isError, result.content)
        return json.loads(result.content[0].text)

    def browser(self):
        client = httpx.Client(base_url=self.url)
        self.addCleanup(client.close)
        response = client.post("/login", data={"password": PASSWORD})
        self.assertEqual(response.status_code, 303)
        # the cookie is Secure; a plain-HTTP test client will not send it by itself
        client.headers["Cookie"] = response.headers["set-cookie"].split(";")[0]
        return client

    def test_two_assistants_hand_over_and_identity_comes_from_the_token(self):
        made = self.ok("lark", "create_task", title="왕복 시험", goal="g", done_when="d", worker="elm", review=True)["task"]
        self.assertEqual(made["requester"], "lark")
        self.ok("elm", "ack", task=made["id"], turn=1, next_check="2099-01-01T09:00:00+09:00")
        self.ok("elm", "done", task=made["id"], turn=1, outcome="completed", summary="끝", evidence=["https://example.com/a"])
        refused = self.call("elm", ("done", dict(task=made["id"], turn=2, outcome="accepted", summary="내가 수락")))[0]
        self.assertTrue(refused.isError)
        self.assertIn("lark의 차례", refused.content[0].text)
        self.assertEqual(self.ok("lark", "done", task=made["id"], turn=2, outcome="accepted", summary="확인")["task"]["state"], "closed")

    def test_results_of_a_branch_call_carry_what_is_left(self):
        chats = Chats(Store(self.data / "handoff.sqlite3", lambda: set(TEST_TOKENS)))  # the user's side of the same file
        branch = chats.open("elm", "남은 걸음 시험")["id"]
        chats.say(branch, "초안 써 줘")
        asked = chats.read(branch)["waiting"][-1]["id"]
        chats.s.close()
        steps = self.ok("elm", "change_steps", chat=branch, version=0, reason="합성", changes=[{"do": "add", "text": "초안"}, {"do": "add", "text": "보내기"}])
        first = steps["steps"][0]["step"]
        self.assertEqual((steps["left"]["version"], steps["left"]["now"], steps["left"]["mine"], steps["left"]["later"]), (1, [first], [], 1))
        replied = self.ok("elm", "reply", chat=branch, messages=[asked], text="맡을게요.", result="taking", title="초안", done_when="끝냄",
                          next_check="2099-01-01T09:00:00+09:00")
        task = replied["task"]["id"]
        self.assertEqual((replied["left"]["mine"], replied["left"]["one_step"]), ([task], [task]))
        noted = self.ok("elm", "add_note", task=task, text="자료를 열어 봄")
        self.assertEqual(sorted(noted["left"]), ["later", "mine", "note", "now", "one_step", "user", "version"])
        finished = self.ok("elm", "done", task=task, turn=1, outcome="completed", summary="초안 완성")
        self.assertEqual(finished["left"]["user"], [task])
        alone = self.ok("elm", "create_task", title="갈래 없는 일", goal="g", done_when="d", worker="elm")["task"]["id"]
        self.assertNotIn("left", self.ok("elm", "add_note", task=alone, text="기록"))

    def test_the_work_view_is_asked_for_and_read_in_pages(self):
        made = [self.ok("lark", "create_task", title=f"작업 보기 {n}", goal="g", done_when="d", worker="elm")["task"]["id"] for n in range(3)]
        full, seen, after = self.ok("elm", "inbox"), [], ""
        while True:
            page = self.ok("elm", "inbox", view="work", limit=2, **({"after": after} if after else {}))
            self.assertEqual((page["view"], page["tool_contract"]), ("work", full["tool_contract"]))
            seen += [(i["ref"], i["turn"], i["act"]) for i in page["items"]]
            if not (after := page["next"]):
                break
        self.assertTrue(set(made) <= {ref for ref, _, _ in seen})
        self.assertEqual(len(seen), len(set(seen)))
        for bad in ({"view": "queue"}, {"view": "work", "limit": 201}, {"view": "work", "limit": 0}):
            self.assertTrue(self.call("elm", ("inbox", bad))[0].isError, bad)

    def test_time_without_zone_is_refused(self):
        made = self.ok("lark", "create_task", title="시간대", goal="g", done_when="d", worker="elm")["task"]
        self.assertTrue(self.call("elm", ("ack", dict(task=made["id"], turn=1, next_check="2099-01-01T09:00:00")))[0].isError)

    def test_initialize_delivers_conversation_guidance(self):
        from server import INSTRUCTIONS

        async def initialize():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {TEST_TOKENS['elm']}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    return (await session.initialize()).instructions

        actual = asyncio.run(initialize())
        self.assertEqual(actual, INSTRUCTIONS)
        guide = actual.split("- chats:", 1)[1].split("사용자의 메시지는", 1)[0]
        for text in ("프로젝트별 결과·질문·장애", "T-번호를 ref", "추적으로 표시한 작업의 notice만", "W-번호나 M-번호",
                     "내 대화의 H-번호", "기본 대화", "공통 갈래에 한 번만", "add_note", "next_check", "move_task는 사용자가"):
            self.assertIn(text, guide)
        for text in ("report_only=true", "보고 허용", "review_action=request", "이야기 중"):
            self.assertIn(text, actual)

    def test_public_tool_inputs_and_review_v2(self):
        tools = {t.name: t for t in self.call("elm")}
        self.assertEqual(len(tools), 45)
        self.assertEqual(sorted(tools["request_report_consent"].inputSchema["properties"]), ["task", "text", "turn"])
        review = tools["record_review_term"].inputSchema
        self.assertIn("source_message", review["required"])
        self.assertIn("no_effect", review["properties"]["term"]["enum"])
        for name in ("source_event", "also_unrelated"):
            self.assertIn(name, review["properties"])
            self.assertNotIn(name, review["required"])
        self.assertIn("record_standing", tools)
        action = tools["reply"].inputSchema["properties"]["review_action"]["anyOf"][0]["enum"]
        self.assertEqual(action, ["explain", "verify", "revise", "request"])
        for name in ("reply", "create_task", "done"):
            field = tools[name].inputSchema["properties"]["report_only"]
            self.assertEqual((field["type"], field["default"]), ("boolean", False))
        self.assertNotIn("조회·설명·설계 검토만", tools["done"].inputSchema["properties"]["report_only"]["description"])

    def test_contract_versions_and_task_binding_over_mcp(self):
        from test_contracts import ASK, PLAN, SUMMARY, PROOF, result

        h = self.ok("elm", "open_chat", title="계약", contract=dict(v=1, source="assistant"))["id"]
        client = self.browser()
        send = lambda **data: client.post("/api/say/" + h, headers={"Origin": self.url}, json=data)
        self.assertEqual(send(text=ASK, naming=2).status_code, 400)
        self.assertEqual(send(text=ASK, naming=1).status_code, 200)
        m = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
        ask = dict(chat=h, messages=[m], result="taking", title="검토", text="네", done_when="요약", report_only=True,
                   next_check="2099-01-01T09:00:00Z")
        plan = dict(v=1, responsibility="take", plan=PLAN)
        for bad in ({}, plan | {"plan": {}}, plan | {"v": 2}, plan | {"user_approved": True}):
            self.assertTrue(self.call("elm", ("reply", ask | {"contract": bad}))[0].isError)
        t = self.ok("elm", "reply", **ask, contract=plan)["task"]["id"]
        self.assertEqual(self.ok("elm", "get_record", ref=t)["work_contract"]["sources"], [m])
        done = dict(task=t, turn=1, outcome="completed", summary=SUMMARY, evidence=PROOF, report_only=True, contract=result(m))
        self.assertTrue(self.call("lark", ("done", done))[0].isError)
        self.assertNotIn("pending_inputs", self.ok("lark", "get_record", ref=t)["review_terms"])  # an assistant not on it sees none
        self.assertTrue(self.ok("elm", "get_record", ref=t)["review_terms"]["pending_inputs"])  # listed to record, and holding nothing
        self.assertEqual(self.ok("elm", "done", **done)["task"]["result"], "completed")
        self.assertTrue(self.ok("elm", "done", **done)["already_done"])
        self.assertEqual(client.get("/api/chats/" + h).json()["messages"][-1]["text"], SUMMARY)

    def test_external_observation_over_mcp_and_user_chat(self):
        from test_contracts import PILOT, FINDING, EXTERNAL, METRICS, attested

        client = self.browser()
        h = self.ok("elm", "open_chat", title="첫 측정")["id"]
        self.assertEqual(client.post("/api/say/" + h, headers={"Origin": self.url}, json={"text": PILOT, "naming": 1}).status_code, 200)
        m = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
        create = dict(title="첫 후보", goal="합성 표본 측정", done_when="기준 충족 여부 보고", worker="elm",
                      user_messages=[m], next_check="2099-01-01T09:00:00Z", report_only=True, contract=EXTERNAL)
        t = self.ok("elm", "create_task", **create)["task"]["id"]
        self.assertFalse(self.ok("elm", "create_task", **create)["created"])
        bad = create | dict(contract=EXTERNAL | dict(objective="research"))
        self.assertTrue(self.call("elm", ("create_task", bad))[0].isError)
        self.ok("elm", "reply", chat=h, messages=[m], task=t, text="측정할게요.", result="answered",
                contract=dict(v=1, responsibility="held", turn=1))
        note = dict(task=t, text="표본과 기준 비교", summary=FINDING, evidence=METRICS)
        self.assertTrue(self.call("lark", ("add_note", note))[0].isError)
        self.ok("elm", "add_note", **note)
        info = self.ok("elm", "get_record", ref=t)["work_contract"]
        self.assertEqual(info["sources"], [m])
        done = dict(task=t, turn=1, outcome="completed", summary=FINDING, evidence=METRICS, report_only=True,
                    contract=attested(m, info["evidence_event"]))
        self.assertTrue(self.call("lark", ("done", done))[0].isError)
        self.assertTrue(self.call("elm", ("done", done | dict(evidence=["다른 결과"])))[0].isError)
        self.assertEqual(self.ok("elm", "done", **done)["task"]["result"], "completed")
        self.assertTrue(self.ok("elm", "done", **done)["already_done"])
        chat = client.get("/api/chats/" + h).json()
        self.assertEqual(chat["results"], [])
        self.assertEqual([x["text"] for x in chat["messages"] if x.get("attested")], [FINDING])
        self.assertNotIn("authorization", self.ok("elm", "get_record", ref=t)["history"][-1])

    def test_every_tool_is_described(self):
        tools = self.call("lark")
        self.assertEqual(len(tools), 45)
        self.assertTrue(all(t.description for t in tools))

    def test_endpoint_needs_a_registered_token_and_known_host(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}):
            self.assertEqual(httpx.post(self.url + "/mcp", headers=headers, json={}).status_code, 401)
        self.assertEqual(httpx.get(self.url + "/login", headers={"Host": "evil.example"}).status_code, 421)

    def rpc(self, who, method, **params):
        headers = {"Authorization": f"Bearer {TEST_TOKENS[who]}", "Accept": "application/json, text/event-stream"}
        response = httpx.post(self.url + "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
        self.assertEqual((response.status_code, response.json()["id"]), (200, 7))
        return response.json()

    def test_events_are_announced_and_a_private_callback_is_refused(self):
        hello = self.rpc("elm", "initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo={"name": "t", "version": "1"})
        self.assertEqual(hello["result"]["capabilities"]["events"], {})
        self.assertIn("tools", hello["result"]["capabilities"])
        self.assertEqual([e["name"] for e in self.rpc("elm", "events/list")["result"]["events"]], ["inbox.changed"])
        delivery = {"mode": "webhook", "url": "https://localhost/x", "secret": "whsec_" + "A" * 44}
        refused = self.rpc("elm", "events/subscribe", name="inbox.changed", arguments={}, delivery=delivery)["error"]
        self.assertEqual((refused["code"], refused["data"]["reason"]), (-32015, "address_not_allowed"))
        self.assertEqual(self.rpc("elm", "events/unsubscribe", name="inbox.changed", arguments={}, delivery=delivery)["result"], {})
        self.assertEqual(self.rpc("elm", "events/other")["error"]["code"], -32601)
        self.assertEqual(httpx.post(self.url + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "events/list"}).status_code, 401)

    def test_a_plain_get_says_only_a_number(self):
        path = "/new/" + self.ok("elm", "new_work_link")["url"].split("/new/")[1]
        self.ok("elm", "inbox")
        before = httpx.get(self.url + path).json()["seq"]
        made = self.ok("lark", "create_task", title="비밀 제목", goal="g", done_when="d", worker="elm")["task"]
        answer = httpx.get(self.url + path)
        self.assertEqual((answer.status_code, answer.text, answer.headers["cache-control"]), (200, '{"seq": %d}' % (before + 1), "no-store"))
        for other in ("/new/", "/new/wrong", path + "x"):
            self.assertEqual(httpx.get(self.url + other).status_code, 404)
        self.assertEqual(httpx.post(self.url + path).status_code, 404)
        self.ok("elm", "done", task=made["id"], turn=1, outcome="completed", summary="끝")
        self.assertNotIn(path.removeprefix("/new/"), (self.data / "log").read_text())

    def test_revoked_assistant_loses_access_without_restart(self):
        self.addCleanup(register, self.data, TEST_TOKENS)
        register(self.data, ["lark"])
        headers = {"Authorization": f"Bearer {TEST_TOKENS['elm']}"}
        self.assertEqual(httpx.post(self.url + "/mcp", headers=headers, json={}).status_code, 401)

    def test_explicit_message_reply_and_legacy_post(self):
        client = self.browser()
        h = self.ok("elm", "open_chat", title="답장")["id"]
        url = "/api/say/" + h
        send = lambda **body: client.post(url, json=body, headers={"Origin": self.url})
        self.assertEqual(send(text="처음").status_code, 200)
        a = self.ok("elm", "read_chat", chat=h)["waiting"][0]
        self.assertNotIn("reply_to", a)
        self.ok("elm", "reply", chat=h, messages=[a["id"]], result="answered", text="내용")
        b = self.ok("elm", "read_chat", chat=h)["recent"][-1]
        self.assertEqual(b["reply_to"], [a["id"]])
        self.assertEqual(client.post(url, json={"text": "답", "reply_to": b["id"]}).status_code, 403)
        self.assertIn(httpx.post(self.url + url, headers={"Origin": self.url}, json={"text": "답", "reply_to": b["id"]}).status_code, (303, 401))
        self.assertEqual(send(text="안 보냄", reply_to=b["id"]+1).status_code, 409)
        self.assertEqual(send(text="답", reply_to=b["id"]).status_code, 200)
        c = self.ok("elm", "read_chat", chat=h)["waiting"][0]
        self.assertEqual([p["id"] for p in c["ancestors"]], [b["id"], a["id"]])
        child = self.ok("elm", "open_chat", message=c["id"])["id"]
        start = self.ok("elm", "read_chat", chat=child)["started_from"]
        self.assertEqual([p["text"] for p in start["ancestors"]], ["내용", "처음"])
        self.ok("elm", "reply", chat=h, messages=[c["id"]], result="noted")

    def test_the_rest_of_a_long_reply_chain_is_there_for_its_assistant_only(self):
        client = self.browser()
        h = self.ok("elm", "open_chat", title="긴 체인")["id"]
        ids = []
        for n in range(8):
            sent = client.post("/api/say/" + h, json={"text": f"체인 {n}"} | ({"reply_to": ids[-1]} if ids else {}), headers={"Origin": self.url})
            self.assertEqual(sent.status_code, 200)
            ids.append(self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"])
        child = self.ok("elm", "open_chat", message=ids[-1])["id"]
        # An app that still has the old list of tools reads and answers as it did, and only sees more in what it reads.
        read = self.ok("elm", "read_chat", chat=child)
        self.assertEqual(([p["id"] for p in read["started_from"]["ancestors"]], read["started_from"]["chain"]["total"]), (ids[-2:-7:-1], 7))
        client.post("/api/say/" + child, json={"text": "갈래의 말"}, headers={"Origin": self.url})
        said = self.ok("elm", "read_chat", chat=child)["waiting"][0]["id"]
        self.ok("elm", "reply", chat=child, messages=[said], result="answered", text="답")
        shown = client.get("/api/chats/" + child).json()
        self.assertEqual((len(shown["start"]["ancestors"]), "chain" in shown["start"]), (5, False))
        out = self.ok("elm", "read_context", chat=child)
        self.assertEqual([m["id"] for m in out["messages"]], ids[-2::-1])
        self.assertEqual(self.ok("elm", "read_context", chat=child, message=ids[0])["message"]["text"], "체인 0")
        for who, args in (("lark", {}), ("lark", {"message": ids[0]}), ("elm", {"message": said}), ("elm", {"message": str(ids[0])}), ("elm", {"cursor": True})):
            refused = self.call(who, ("read_context", {"chat": child} | args))[0]
            self.assertEqual((refused.isError, "체인 " in refused.content[0].text and "체인에" not in refused.content[0].text), (True, False), (who, args))
        self.ok("elm", "reply", chat=h, messages=ids, result="noted")

    def test_an_assistant_reads_only_its_own_conversations(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        base = home["elm"]
        self.assertEqual(send("say/" + base, text="CANARY-BASE").status_code, 200)
        branch = send("chats", who="elm", text="CANARY-BRANCH", title="원문 경계").json()["id"]
        unread = lambda h: next(c for c in client.get("/api/state").json()["chats"] if c["id"] == h)
        before = [unread(h) for h in (base, branch)]
        refusals = set()
        for h in (base, branch, "H-999999"):
            for more in ({}, {"before": 999999}):
                refused = self.call("lark", ("read_chat", {"chat": h} | more))[0]
                self.assertTrue(refused.isError, h)
                refusals.add(refused.content[0].text)
        self.assertEqual(len(refusals), 1, refusals)  # none and not yours look the same
        self.assertNotRegex(next(iter(refusals)), "CANARY|원문 경계|elm|H-")
        self.assertEqual([unread(h) for h in (base, branch)], before)  # a refusal reads nothing
        for h, words in ((base, "CANARY-BASE"), (branch, "CANARY-BRANCH")):
            self.assertIn(words, [m["text"] for m in self.ok("elm", "read_chat", chat=h)["waiting"]])
        self.assertFalse(self.call("lark", ("read_chat", {"chat": home["lark"]}))[0].isError)

    def test_after_a_task_is_handed_over_each_reads_its_own_conversations(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        def taken(h, title):
            self.assertEqual(send("say/" + h, text=title + " 해 줘").status_code, 200)
            m = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
            return self.ok("elm", "reply", chat=h, messages=[m], result="taking", text="네", title=title,
                           done_when=title, next_check="2099-01-01T09:00:00Z")["task"]["id"]
        alone = self.ok("elm", "open_chat", title="함께 가는 갈래")["id"]
        stays = self.ok("elm", "open_chat", title="남는 갈래")["id"]
        self.assertEqual(send("say/" + stays, text="CANARY-STAYS").status_code, 200)
        m = self.ok("elm", "read_chat", chat=stays)["waiting"][-1]["id"]
        self.ok("elm", "reply", chat=stays, messages=[m], result="answered", text="네")
        going, left = taken(alone, "따라갈 일"), taken(stays, "떠날 일")
        for task in (going, left):
            self.ok("elm", "reassign", task=task, to="lark", reason="담당 교체", summary=task + " 이어서 할 상황")
            got = self.ok("lark", "get_record", ref=task)
            self.assertEqual((got["worker"], got["summary"]), ("lark", task + " 이어서 할 상황"))
        # A branch of nothing but the task goes with it; one with earlier words stays, and the task shows in the new worker's base conversation.
        self.assertEqual([t["id"] for t in self.ok("lark", "read_chat", chat=alone)["tasks"]], [going])
        self.assertIn(left, [t["id"] for t in self.ok("lark", "read_chat", chat=home["lark"])["tasks"]])
        self.assertTrue(self.call("elm", ("read_chat", {"chat": alone}))[0].isError)
        self.assertTrue(self.call("lark", ("read_chat", {"chat": stays}))[0].isError)
        self.assertFalse(self.call("elm", ("read_chat", {"chat": stays}))[0].isError)

    def test_sibling_order_http_guards_and_old_client(self):
        client = self.browser()
        a = self.ok("elm", "open_chat", title="정렬-가")["id"]
        b = self.ok("elm", "open_chat", title="정렬-나")["id"]
        z = self.ok("elm", "open_chat", title="정렬-다")["id"]
        state = client.get("/api/state").json()
        parent = next(c["id"] for c in state["chats"] if c["who"] == "elm" and c["base"])
        ids = lambda: [c["id"] for c in client.get("/api/state").json()["chats"] if c["parent"] == parent and c["id"] in (a, b, z)]
        self.assertEqual(ids(), [a, b, z])
        seen = state["sibling_order"][parent]["seen"]
        url = "/api/order/" + z
        payload = {"parent": parent, "seen": seen, "action": "top", "order": [b, a, z]}
        self.assertEqual(client.post(url, json=payload).status_code, 403)
        self.assertIn(httpx.post(self.url + url, headers={"Origin": self.url}, json=payload).status_code, (303, 401))
        send = lambda path, body: client.post(path, json=body, headers={"Origin": self.url})
        self.assertEqual(send(url, {"parent": parent, "seen": seen, "action": "drag"}).status_code, 409)
        self.assertEqual(send(url, {"parent": parent, "seen": "stale", "action": "top"}).status_code, 409)
        self.assertEqual(send(url, payload).status_code, 200)
        self.assertEqual(ids(), [z, a, b])
        self.assertEqual(send(url, payload).status_code, 409)
        mine = self.ok("elm", "my_chats")["chats"]
        self.assertEqual(next(c["parent"] for c in mine if c["chat"] == z), parent)
        seen2 = client.get("/api/state").json()["sibling_order"][parent]["seen"]
        self.assertEqual(send("/api/order/" + a, {"parent": parent, "seen": seen2, "action": "reset"}).status_code, 200)
        self.assertEqual(ids(), [a, b, z])

    def test_a_list_of_steps_is_written_by_its_assistant_and_only_read_on_the_screen(self):
        client = self.browser()
        chat = self.ok("elm", "open_chat", title="걸음 시험")["id"]
        tools = {t.name: t.inputSchema for t in self.call("elm")}
        self.assertEqual(sorted(tools["change_steps"]["required"]), ["changes", "chat", "reason", "version"])
        self.assertEqual(sorted(tools["change_steps"]["$defs"]["StepChange"]["properties"]), ["after", "do", "evidence", "sequence", "status", "step", "task", "text"])
        self.assertEqual(self.ok("elm", "read_steps", chat=chat), {"chat": chat, "version": 0, "exists": False})
        add = {"chat": chat, "version": 0, "reason": "계획", "changes": [{"do": "add", "text": "첫 걸음"}, {"do": "add", "text": "둘째 걸음", "sequence": 1, "status": "doing", "evidence": "시작함"}]}
        self.assertEqual(self.ok("elm", "change_steps", **add)["version"], 1)
        self.assertFalse(self.ok("elm", "change_steps", **add)["changed"])
        for bad in (add | {"version": "1"}, add | {"changes": [{"do": "add", "text": "x", "extra": 1}]}, add | {"changes": []}):
            self.assertTrue(self.call("elm", ("change_steps", bad))[0].isError, bad)
        self.assertTrue(self.call("lark", ("read_steps", {"chat": chat}))[0].isError)
        self.assertEqual(self.ok("elm", "read_chat", chat=chat)["steps"]["state"], "doing")
        shown = client.get("/api/chats/" + chat).json()
        self.assertEqual([s["text"] for s in shown["steps"]["steps"]], ["첫 걸음", "둘째 걸음"])
        row = next(c for c in client.get("/api/state").json()["chats"] if c["id"] == chat)
        self.assertEqual(row["steps"], {"state": "doing", "doing": 1, "remaining": 1, "done": 0})
        for path in ("/api/steps/" + chat, "/api/chats/" + chat + "/steps"):  # the screen has no way to write one
            self.assertGreaterEqual(client.post(path, headers={"Origin": self.url}, json=add).status_code, 400)
        client.post("/api/chats/" + chat, headers={"Origin": self.url}, json=add)  # the one way there is for a conversation changes its name and no steps
        self.assertEqual(self.ok("elm", "read_steps", chat=chat)["version"], 1)

    def test_user_completion_and_assistant_archive_denial_over_wire(self):
        client = self.browser()
        branch = self.ok("elm", "open_chat", title="합성 완료 경계")["id"]
        for value in (True, False):
            result = self.call("elm", ("change_chat", {"chat": branch, "archived": value}))[0]
            self.assertTrue(result.isError)
            self.assertIn("사용자만", result.content[0].text)
        self.assertEqual(self.ok("elm", "change_chat", chat=branch, title="합성 이름")["title"], "합성 이름")
        preview = client.get("/api/completion/" + branch).json()
        no_user_session = httpx.post(self.url + "/api/completion/" + branch, headers={"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"},
                                     json={"completed": True, "version": preview["completion"]["version"], "witness": preview["witness"]})
        self.assertEqual(no_user_session.status_code, 401)
        result = client.post("/api/completion/" + branch, headers={"Origin": self.url},
                             json={"completed": True, "version": preview["completion"]["version"], "witness": preview["witness"]})
        self.assertEqual(result.status_code, 200, result.text)
        row = next(row for row in self.ok("elm", "my_chats")["chats"] if row["chat"] == branch)
        self.assertTrue(row["completion"]["completed"])
        self.assertFalse(row["archived"])

    def test_what_may_be_put_away_is_read_before_it_is_tried(self):
        client = self.browser()
        chat = self.ok("elm", "open_chat", title="도면 질의")["id"]
        say = lambda text: client.post("/api/say/" + chat, headers={"Origin": self.url}, json={"text": text}).status_code
        self.assertEqual(say("이 갈래 이제 치워 줘"), 200)
        read = self.ok("elm", "read_chat", chat=chat)
        m = read["waiting"][-1]["id"]
        self.assertEqual(read["archive"], {"ok": False, "blockers": [{"why": "갈래 보관과 완료는 사용자만 할 수 있습니다."}, {"why": "답하지 않은 메시지", "messages": [m]}], "user_confirms": ["답하지 않은 메시지"]})
        self.assertTrue(self.call("lark", ("read_chat", {"chat": chat}))[0].isError)
        self.assertNotIn(chat, [c["chat"] for c in self.ok("lark", "my_chats")["chats"]])
        self.ok("elm", "reply", chat=chat, messages=[m], text="보관할게요.", result="answered", nothing_left=True)
        child = self.ok("elm", "open_chat", title="하위 질의", message=m)["id"]
        listed = next(c for c in self.ok("elm", "my_chats")["chats"] if c["chat"] == chat)
        self.assertEqual((listed["archive"], listed["archived"]), ({"ok": False, "blockers": [{"why": "갈래 보관과 완료는 사용자만 할 수 있습니다."}], "user_confirms": []}, False))
        self.assertTrue(self.call("elm", ("change_chat", {"chat": chat, "archived": True}))[0].isError)
        self.assertEqual(client.post("/api/chats/" + chat, headers={"Origin": self.url}, json={"archived": True}).status_code, 200)
        self.assertEqual(self.ok("elm", "read_chat", chat=chat)["archive"], {"archived": True})
        state_chats = {c["id"]: c for c in client.get("/api/state").json()["chats"]}
        self.assertEqual((state_chats[chat]["archived"], state_chats[child]["archived"], state_chats[child]["parent"]), (True, False, chat))
        said = self.rpc("elm", "initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo={"name": "t", "version": "1"})["result"]["instructions"]
        for line in ("taking으로 따로 맡지 말고", "갈피의 기록(작업, 대화)을 닫은 것은 따로입니다", "비서는 change_chat으로 보관하거나 다시 열 수 없습니다"):
            self.assertIn(line, said)

    def test_diagnostic_responsibility_over_mcp(self):
        client = self.browser()
        before = self.ok("elm", "my_warnings")["total"]
        other_before = self.ok("lark", "my_warnings")["total"]
        source = self.ok("elm", "open_chat", title="합성 경고 진입점")["id"]
        for text, extra in (("운영 원칙을 지키겠습니다.", {}), ("다른 일 후에 알려드릴게요.", {"nothing_left": True}),
                            ("이미 결과를 보냈습니다.", {"contract": {"v": 1, "responsibility": "none"}})):
            response = client.post("/api/say/" + source, headers={"Origin": self.url}, json={"text": "확인"})
            self.assertEqual(response.status_code, 200)
            mid = self.ok("elm", "read_chat", chat=source)["waiting"][-1]["id"]
            reply = self.ok("elm", "reply", chat=source, messages=[mid], text=text, result="answered", **extra)
            self.assertNotIn("flagged", reply)
            self.assertNotIn("hint", reply)
        self.assertEqual(self.ok("elm", "my_warnings")["total"], before)
        response = client.post("/api/say/" + source, headers={"Origin": self.url}, json={"text": "전달"})
        self.assertEqual(response.status_code, 200)
        mid = self.ok("elm", "read_chat", chat=source)["waiting"][-1]["id"]
        reply = self.ok("elm", "reply", chat=source, messages=[mid], text="결과", result="answered", contract={"v": 1, "responsibility": "deliver"})
        self.assertIn("flagged", reply)
        self.assertEqual(self.ok("elm", "my_warnings")["total"], before + 1)
        self.assertEqual(self.ok("lark", "my_warnings")["total"], other_before)
        self.assertTrue(self.call("lark", ("read_chat", {"chat": source}))[0].isError)

    def test_warning_direct_child_over_mcp(self):
        client = self.browser()
        source = self.ok("elm", "open_chat", title="도면 질의")["id"]
        self.assertEqual(client.post("/api/say/" + source, headers={"Origin": self.url}, json={"text": "도면 확인"}).status_code, 200)
        m = self.ok("elm", "read_chat", chat=source)["waiting"][-1]["id"]
        warning = self.ok("elm", "reply", chat=source, messages=[m], result="answered", contract={"v": 1, "responsibility": "deliver"},
                          text="‘청록 도면’ 갈래에서 결과를 알려드릴게요.")["flagged"]["message"]
        child = self.ok("elm", "open_chat", title="청록 도면", message=warning)["id"]
        delivery = self.ok("elm", "contact_user", kind="notice", about="청록 도면", chat=child, text="청록 도면 검토 완료",
                           contract={"v": 1, "responsibility": "delivered", "warning": warning})
        proof = delivery["message"]
        self.assertTrue(self.call("elm", ("change_chat", {"chat": child, "archived": True}))[0].isError)
        self.assertEqual(client.post("/api/chats/" + child, headers={"Origin": self.url}, json={"archived": True}).status_code, 200)
        args = dict(message=warning, seen=m, how="done", reason="검토 결과 전달", said=proof,
                    contract={"v": 1, "revision": 0, "event": delivery["event"]})
        self.assertTrue(self.call("lark", ("settle_warning", args))[0].isError)
        out = self.ok("elm", "settle_warning", **args)
        self.assertEqual((out["chat"], out["message"], out["result_chat"], out["said"]), (source, warning, child, proof))
        self.assertFalse(self.ok("elm", "settle_warning", **args)["changed"])
        self.assertTrue(client.get("/api/chats/" + child).json()["chat"]["archived"])
        self.assertEqual(client.post(f"/api/flag/{warning}", headers={"Origin": self.url}, json={}).status_code, 200)
        self.assertTrue(self.call("elm", ("settle_warning", args))[0].isError)

    def test_a_short_branch_name_over_mcp_is_shown_and_clears_no_warning(self):
        client = self.browser()
        source = self.ok("elm", "open_chat", title="이름 질의")["id"]
        self.assertEqual(client.post("/api/say/" + source, headers={"Origin": self.url}, json={"text": "확인해 줘"}).status_code, 200)
        m = self.ok("elm", "read_chat", chat=source)["waiting"][-1]["id"]
        warning = self.ok("elm", "reply", chat=source, messages=[m], result="answered", contract={"v": 1, "responsibility": "deliver"}, text="‘좋아’ 갈래에서 결과를 알려드릴게요.")["flagged"]["message"]
        for contract in (None, {"v": 1, "source": "assistant"}):
            with self.subTest(contract=contract):
                child = self.ok("elm", "open_chat", title="좋아", message=warning, **({"contract": contract} if contract else {}))["id"]
                self.ok("elm", "contact_user", kind="notice", about="이름", chat=child, text="좋아 확인을 완료했습니다.", repeat_reason="새 근거")
                proof = self.ok("elm", "read_chat", chat=child)["recent"][-1]["id"]
                self.assertEqual(client.get("/api/chats/" + child).json()["chat"]["title"], "좋아")
                args = dict(message=warning, seen=m, how="done", reason="전달", said=proof)
                self.assertTrue(self.call("elm", ("settle_warning", args))[0].isError)

    def test_record_history_keeps_the_old_conversation_from_a_successor(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        h = self.ok("elm", "open_chat", title="담당 교체")["id"]
        def said(text):
            self.assertEqual(send("say/" + h, text=text).status_code, 200)
            return self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
        # Something said here before the task keeps the conversation with its assistant when the task goes to another.
        self.ok("elm", "reply", chat=h, messages=[said("안녕")], result="answered", text="네")
        t = self.ok("elm", "reply", chat=h, messages=[said("표 만들어 줘")], result="taking", text="네", title="표",
                    done_when="표", next_check="2099-01-01T09:00:00Z")["task"]["id"]
        for term, words in (("hold", "CANARY-HOLD 결과는 내가 검수할게"), ("no_effect", "CANARY-PRIVATE 병원에 다녀올게")):
            m = said(words)
            self.ok("elm", "reply", chat=h, messages=[m], result="answered", text="네")
            self.ok("elm", "record_review_term", task=t, turn=1, term=term, source_message=m, quote=words,
                    quote_start=0, quote_end=len(words), reason="CANARY-WHY 원문 대조")
        kept = [e for e in self.ok("elm", "get_record", ref=t)["history"] if e["action"] == "검수 조건"]
        self.ok("elm", "reassign", task=t, to="lark", reason="담당 교체", summary="표를 이어 만듭니다")
        self.ok("lark", "inbox")  # the task leaves the conversation, which stays elm's
        self.assertNotEqual(self.ok("lark", "get_record", ref=t)["chat"], h)
        for who in ("lark", "elm"):
            record = self.ok(who, "get_record", ref=t)
            self.assertNotIn("CANARY", json.dumps([record["history"], record["review_terms"]], ensure_ascii=False), who)
        seen = [e for e in self.ok("lark", "get_record", ref=t)["history"] if e["action"] == "검수 조건"]
        self.assertEqual([(e["term"], e["source_message"], e["source_hash"]) for e in seen],
                         [(e["term"], e["source_message"], e["source_hash"]) for e in kept])
        self.assertIn("CANARY-HOLD", client.get("/api/tasks/" + t).text)

    def test_report_review_and_web_authority(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        h = self.ok("elm", "open_chat", title="읽기 전용")["id"]
        def take(report, text="설계 설명해 줘"):
            self.assertEqual(send("say/" + h, text=text).status_code, 200)
            m = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
            return self.ok("elm", "reply", chat=h, messages=[m], result="taking", text="네", title="설명", done_when="결론",
                           next_check="2099-01-01T09:00:00Z", report_only=report)["task"]["id"]
        t = take(True)
        from test_contracts import result
        m = self.ok("elm", "get_record", ref=t)["asked"][0]["id"]
        done = dict(task=t, turn=1, outcome="completed", summary="두 항목입니다.", evidence=["표"], report_only=True,
                    contract=result(m, late=True))
        self.assertTrue(self.call("lark", ("done", done))[0].isError)
        self.assertNotIn("pending_inputs", self.ok("lark", "get_record", ref=t)["review_terms"])  # an assistant not on it sees none
        self.assertTrue(self.ok("elm", "get_record", ref=t)["review_terms"]["pending_inputs"])  # listed to record, and holding nothing
        self.assertEqual(self.ok("elm", "done", **done)["task"]["result"], "completed")
        self.assertTrue(self.ok("elm", "done", **done)["already_done"])
        self.assertEqual(client.get("/" + t).status_code, 200)
        a = take(False)
        self.ok("elm", "done", task=a, turn=1, outcome="completed", summary="설명")
        b = take(False)
        path, data = "/api/supersede/" + a, dict(turn=2, to=b, target_turn=1)
        for endpoint, payload in ((path, data), ("/api/tasks/" + a, dict(turn=2, action="allow_report"))):
            self.assertIn(httpx.post(self.url + endpoint, headers={"Origin": self.url}, json=payload).status_code, (401, 303))
            self.assertEqual(client.post(endpoint, headers={"Origin": "https://else.example"}, json=payload).status_code, 403)
        self.assertEqual(send("supersede/" + a, **data).status_code, 200)
        self.assertEqual(client.get("/" + a).status_code, 200)
        self.ok("elm", "done", task=b, turn=1, outcome="completed", summary="둘")
        self.assertEqual(send("say/" + h, task=b, text="다시 확인해 줘").status_code, 200)
        read = self.ok("elm", "read_chat", chat=h)
        m = read["waiting"][-1]["id"]
        self.assertIn(m, next(x for x in read["tasks"] if x["id"] == b)["review_messages"])
        result = self.ok("elm", "reply", task=b, chat=h, messages=[m], result="answered", text="다시 확인할게요.",
                         review_action="verify", review_turn=2, next_action="확인", next_check="2099-01-01T09:00:00Z")
        self.assertEqual(result["task"]["turn"], 3)
        # taken back: only the user, on the page, can waive the review they said they want
        c = take(False, "설계 설명해 줘. 결과는 내가 검수할게")
        classify(self, c, "hold")
        self.ok("elm", "done", task=c, turn=1, outcome="completed", summary="셋을 확인했습니다.", evidence=["표"])
        self.ok("elm", "withdraw_request", ref=c, turn=2, why="한 번 더 봄", next_action="확인", next_check="2099-01-01T09:00:00Z")
        follow = dict(task=c, turn=3, outcome="completed", summary="셋을 확인했습니다.", evidence=["표", "다시 센 표"], report_only=True)
        self.assertTrue(self.call("elm", ("done", follow))[0].isError)
        ask = dict(task=c, turn=3, text="근거를 더해 검수 없이 알려도 될까요?")
        self.assertTrue(self.call("lark", ("request_report_consent", ask))[0].isError)
        self.assertTrue(self.ok("elm", "request_report_consent", **ask)["requested"])
        self.assertTrue(self.call("elm", ("done", follow))[0].isError)  # asking gives nothing
        self.assertEqual([x["task"]["id"] for x in client.get("/api/state").json()["consents"]], [c])
        offer = client.get("/api/tasks/" + c).json()["report_consent"]
        self.assertEqual((offer["v"], offer["scopes"], offer["granted"], offer["result"]["turn"]), (1, ["same", "evidence"], None, 1))
        grant = dict(turn=3, action="consent_report", scope="evidence", basis=offer["basis"], seen=offer["seen"])
        for headers in ({"Origin": self.url}, {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}):  # an assistant's own token is no login
            self.assertIn(httpx.post(self.url + "/api/tasks/" + c, headers=headers, json=grant).status_code, (401, 303))
        self.assertEqual(client.post("/api/tasks/" + c, headers={"Origin": "https://else.example"}, json=grant).status_code, 403)
        self.assertEqual(send("tasks/" + c, **grant | {"basis": "0" * 32}).status_code, 409)
        self.assertEqual(send("tasks/" + c, **grant | {"seen": "1"}).status_code, 409)
        self.assertEqual(send("tasks/" + c, turn=3, action="allow_followup").status_code, 409)
        self.assertTrue(self.call("elm", ("done", follow))[0].isError)
        self.assertEqual(send("tasks/" + c, **grant).status_code, 200)
        cancel = dict(turn=3, action="cancel_report", consent=client.get("/api/tasks/" + c).json()["report_consent"]["granted"]["id"])
        self.assertEqual(send("tasks/" + c, **cancel).status_code, 200)
        self.assertTrue(self.call("elm", ("done", follow))[0].isError)
        offer = client.get("/api/tasks/" + c).json()["report_consent"]
        self.assertEqual(send("tasks/" + c, **grant | {"seen": offer["seen"]}).status_code, 200)
        read = self.ok("elm", "read_chat", chat=h)  # the button is told as the user's own words, once
        self.assertEqual([m["text"].count("검수 없이 보고해도 돼.") for m in read["waiting"] if m.get("task") == c], [1])
        self.assertEqual(self.ok("elm", "get_record", ref=c)["report_consent"]["scope"], "evidence")
        self.assertEqual(self.ok("elm", "done", **follow)["task"]["result"], "completed")

    def test_a_review_talked_about_is_asked_for_again_over_the_wire(self):
        client = self.browser()
        say = lambda text, **more: self.assertEqual(client.post("/api/say/H-1", json={"text": text} | more, headers={"Origin": self.url}).status_code, 200)
        say("표 정리해 줘")
        m = self.ok("elm", "read_chat", chat="H-1")["waiting"][-1]["id"]
        t = self.ok("elm", "reply", chat="H-1", messages=[m], result="taking", text="네", title="표", done_when="표", next_check="2099-01-01T09:00:00Z")["task"]["id"]
        self.ok("elm", "done", task=t, turn=1, outcome="completed", summary="표를 만들었어요")
        time.sleep(1.1)
        say("근거가 뭐야?", task=t)
        m = self.ok("elm", "read_chat", chat="H-1")["waiting"][-1]["id"]
        out = self.ok("elm", "reply", chat="H-1", messages=[m], result="answered", text="표 기준입니다.", task=t, review_action="explain", review_turn=2)
        self.assertNotIn("resting_review", out)  # a question leaves the card as it was
        card = client.get("/api/chats/H-1").json()["tasks"][t]["review_card"]
        self.assertTrue(card)
        ask = dict(chat="H-1", messages=[], result="answered", text="이제 검수해 주세요.", task=t, review_action="request", review_turn=2)
        self.assertTrue(self.call("lark", ("reply", ask))[0].isError)
        self.assertTrue(self.ok("elm", "reply", **ask)["already_requested"])
        shown = client.get("/api/chats/H-1").json()["tasks"][t]
        self.assertEqual((shown["review_card"], "review_talk" in shown), (card, False))

    def test_web_needs_login_and_escapes_records(self):
        made = self.ok("lark", "create_task", title="<script>alert(1)</script>", goal="g", done_when="d", worker="elm")["task"]
        for path in ("/", "/records", "/" + made["id"]):
            response = httpx.get(self.url + path)
            self.assertEqual((response.status_code, response.headers["location"]), (303, "/login"))
        forged = httpx.get(self.url + "/", headers={"Cookie": "__Host-handoff=99999999999.0000"})
        self.assertEqual(forged.status_code, 303)
        client = self.browser()
        home, detail = client.get("/records"), client.get("/" + made["id"])
        self.assertEqual((home.status_code, detail.status_code), (200, 200))
        for body in (home.text, detail.text):
            self.assertNotIn("<script>", body)
            self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("<form", home.text + detail.text)
        missing = client.get("/T-99999")
        self.assertEqual(missing.status_code, 404)
        for page, record in ((home, False), (detail, True), (missing, True)):  # the script and the style sheet rely on these parts
            self.assertEqual(page.text.count('<section id="list">') + page.text.count('<section id="detail">') + page.text.count("<header>"), 3)
            self.assertEqual("<body data-open>" in page.text, record)
            self.assertEqual('<section id="list"></section>' in page.text, record)
            self.assertEqual('<section id="detail"></section>' in page.text, not record)
        self.assertEqual(client.post("/" + made["id"]).status_code, 405)

    def test_only_the_user_hides_an_assistant(self):
        client, path = self.browser(), "/api/hide/elm"
        hidden = lambda: client.get("/api/state").json()["hidden"]
        for headers in ({"Origin": self.url}, {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}):
            self.assertIn(httpx.post(self.url + path, headers=headers, json={"hidden": True}).status_code, (401, 303))
        self.assertEqual(client.post(path, headers={"Origin": "https://else.example"}, json={"hidden": True}).status_code, 403)
        for wrong in ({}, {"hidden": 1}, {"hidden": "true"}):
            self.assertNotEqual(client.post(path, headers={"Origin": self.url}, json=wrong).status_code, 200)
        self.assertEqual(hidden(), [])
        self.assertEqual([t.name for t in self.call("elm") if "hide" in t.name or "hidden" in str(t.inputSchema)], [])
        before = self.ok("elm", "my_chats")
        self.assertEqual(client.post(path, headers={"Origin": self.url}, json={"hidden": True}).status_code, 200)
        self.assertEqual((hidden(), self.ok("elm", "my_chats")), (["elm"], before))
        self.assertEqual(client.post(path, headers={"Origin": self.url}, json={"hidden": False}).status_code, 200)
        self.assertEqual(hidden(), [])

    def test_an_assistant_that_only_promises_is_seen_through_the_whole_way(self):
        """An explicit delivery responsibility warns, and a taken task that is not done shows as stuck."""
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = next(c["id"] for c in client.get("/api/state").json()["chats"] if c["who"] == "elm" and c["base"])
        self.assertEqual(send("say/" + home, text="정산 왜 늦는지 봐 줘").status_code, 200)
        self.assertIn(home, [c["chat"] for c in self.ok("elm", "inbox")["chats"]])
        m = self.ok("elm", "read_chat", chat=home)["waiting"][-1]["id"]
        words = self.ok("elm", "reply", chat=home, messages=[m], result="answered", text="네, 확인해서 알려드릴게요.", contract={"v": 1, "responsibility": "deliver"})
        self.assertIn("flagged", words)
        self.assertIn("words", [i["kind"] for i in client.get("/api/state").json()["stalled"]])
        self.assertEqual(send("say/" + home, text="그럼 맡아서 봐 줘").status_code, 200)
        m = self.ok("elm", "read_chat", chat=home)["waiting"][-1]["id"]
        soon = datetime.fromtimestamp(int(time.time()) + 2, timezone.utc).isoformat()
        task = self.ok("elm", "reply", chat=home, messages=[m], result="taking", text="네, 확인해서 알려드릴게요.",
                       title="정산 지연", done_when="원인을 적음", next_check=soon)["task"]["id"]
        state = client.get("/api/state").json()
        self.assertIn(task, [t["id"] for t in state["moving"]])
        time.sleep(3.2)  # the assistant does nothing
        state = client.get("/api/state").json()
        self.assertIn(task, [i["task"]["id"] for i in state["stalled"] if i["kind"] == "task"])
        self.assertEqual(send("tasks/" + task, action="nudge", turn=1).status_code, 200)
        self.assertIn(task, [t["id"] for t in self.ok("elm", "inbox")["to_receive"]])
        self.ok("elm", "done", task=task, turn=2, outcome="completed", summary="대기 시간이 원인", evidence=["로그 03:10"], check=["원인이 맞는지"], accept_if="납득되면")
        self.assertEqual(client.get("/api/tasks/" + task).json()["check"], ["원인이 맞는지"])
        self.assertIn("원인이 맞는지", client.get("/" + task).text)
        self.assertEqual(send("tasks/" + task, action="accept", turn=3).status_code, 200)
        self.assertEqual(client.get("/api/tasks/" + task).json()["view"], "done")

    def test_asking_back_and_replacing_over_the_wire(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        task = send("give", who="elm", text="숙소 고르기 시험").json()["task"]
        soon = datetime.fromtimestamp(int(time.time()) + 3600, timezone.utc).isoformat()
        self.ok("elm", "ack", task=task, turn=1, next_check=soon)
        first = self.ok("elm", "propose_decision", task=task, title="숙소", options=["가", "나"], reason="r", kind="choice")["decision"]["id"]
        chat = send("ask/" + first, text="조식 돼?").json()["chat"]
        self.assertEqual(send("decide/" + first, choice="가").status_code, 409)
        read = self.ok("elm", "read_chat", chat=chat)
        ident = next(m["id"] for m in read["waiting"] if m.get("asks_about") == first)
        new = self.ok("elm", "withdraw_decision", decision=first, why="조식 되는 곳으로", options=["다", "라"])["new"]["id"]
        self.ok("elm", "reply", chat=chat, messages=[ident], result="answered", text="되는 곳으로 바꿨어요.")
        self.assertEqual(send("decide/" + first, choice="가").status_code, 409)
        self.assertEqual(send("decide/" + new, choice="다").status_code, 200)
        asked = self.ok("elm", "contact_user", kind="question", about="시험 결제", text="결제할까요?", ref=task, asks="answer")["contact"]
        old = send("answer/" + asked, text="오늘 회의 몇 시야")  # a page from before answers had their own card
        self.assertEqual((old.status_code, "새로고침" in old.json()["message"], self.ok("elm", "get_record", ref=asked)["status"]), (409, True, "open"))
        self.assertEqual(send("ask/" + asked, text="얼마야?").status_code, 200)
        self.assertEqual(send("answer/" + asked, text="응", card=True).status_code, 200)

    def test_asked_for_read_and_adopted_over_the_wire(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        send("say/" + home["elm"], text="등록과 읽음 시험")
        last = lambda: client.get("/api/chats/" + home["elm"]).json()["messages"][-1]
        self.ok("elm", "inbox")
        self.assertTrue(self.call("lark", ("read_chat", {"chat": home["elm"]}))[0].isError)
        self.assertFalse(last()["read"])
        ident = self.ok("elm", "read_chat", chat=home["elm"])["waiting"][-1]["id"]
        self.assertTrue(last()["read"])
        task = dict(title="대신 등록", goal="g", done_when="d", next_check="2099-01-01T09:00:00+09:00")
        self.assertTrue(self.call("lark", ("create_task", task | dict(worker="lark", user_messages=[ident])))[0].isError)
        self.assertTrue(self.call("elm", ("create_task", task | dict(worker="elm", review=True)))[0].isError)
        made = self.ok("elm", "create_task", **task, worker="elm", user_messages=[ident])["task"]
        self.assertEqual((made["requester"], self.ok("lark", "get_record", ref=made["id"])["registered_by"]), ("user", "elm"))
        own = self.ok("elm", "create_task", **task | dict(title="스스로"), worker="elm")["task"]
        body = {"tasks": [{"id": own["id"], "turn": 1}]}
        self.assertEqual(httpx.post(self.url + "/api/adopt", json=body, headers={"Origin": self.url}).status_code, 401)
        self.assertEqual(httpx.post(self.url + "/api/adopt", json=body, headers={"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}).status_code, 401)
        self.assertEqual(client.post("/api/adopt", json=body, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.post("/api/adopt", json={"tasks": [{"id": own["id"]}]}, headers={"Origin": self.url}).status_code, 400)
        self.assertNotIn("adopt", " ".join(t.name for t in self.call("elm")))
        self.assertEqual(send("adopt", **body).json(), {"adopted": [own["id"]], "left": []})
        self.assertEqual(client.get("/api/tasks/" + own["id"]).json()["requester"], "user")
        self.assertEqual(client.get("/" + own["id"]).status_code, 200)  # the older page still draws it

    def test_look_back_over_the_tool_and_the_page_tells_the_same(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url}).json()
        branch = send("chats", who="elm", text="합성 되짚기 갈래", title="되짚기")["id"]
        word = self.ok("elm", "read_chat", chat=branch)["waiting"][-1]["id"]
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        task = self.ok("elm", "reply", chat=branch, messages=[word], text="맡을게요", result="taking", title="되짚을 일", done_when="끝",
                       next_check=soon.isoformat())["task"]["id"]
        card = self.ok("elm", "propose_decision", task=task, title="합성 형식", options=["가", "나"], advice="", reason="합성 이유", kind="choice")["decision"]["id"]
        send("decide/" + card, choice="나")
        listed = self.ok("elm", "look_back", chat=branch)
        self.assertEqual([(x["title"], x["value"], x["source"]) for x in listed["items"]], [("합성 형식", "나", "사용자가 선택")])
        self.assertEqual(listed["parent"]["has_parent"], False)
        self.assertEqual(client.get("/api/look_back/" + branch).json()["settled"], listed["settled"])
        self.assertEqual(client.get("/api/chats/" + branch).json()["context"]["counts"], listed["settled"])
        found = self.ok("elm", "look_back", chat=branch, query="되짚기")
        self.assertEqual([m["text"] for m in found["messages"]], ["합성 되짚기 갈래"])
        self.assertEqual(self.ok("elm", "look_back", chat=branch, message=word)["message"]["text"], "합성 되짚기 갈래")
        refused = [self.call("lark", (name, {"chat": branch}))[0] for name in ("look_back", "read_chat")]
        self.assertTrue(all(r.isError for r in refused))
        self.assertEqual(*(r.content[0].text.split(": ", 1)[1] for r in refused))

    def test_hints_reach_the_app(self):
        tools = self.call("elm")
        self.assertEqual(len(tools), 45)
        for t in tools:
            sent = t.annotations.model_dump(exclude_none=True)
            self.assertEqual(set(sent), {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}, t.name)

    def test_the_user_moves_a_branch_on_the_page(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        a, b = (send("chats", who="elm", text=t, title=t).json()["id"] for t in ("제주", "올해"))
        way = {"to": b, "from": home["elm"], "seen": 0}
        self.assertEqual([send("move/" + a, **(way | x)).status_code for x in ({"seen": "0"}, {"seen": True}, {"seen": None}, {"seen": 0.5})], [400] * 4)
        self.assertEqual(send("move/" + a, to=b).status_code, 400)
        self.assertEqual([send("move/" + x, **(way | y)).status_code for x, y in ((a, {"to": a}), (home["elm"], {}), (a, {"to": home["lark"]}), (a, {"seen": 7}), (a, {"from": ""}), (a, {"to": ""}), (a, {"to": 3}))], [409] * 7)
        out = {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}  # the page and taking back are the user's alone
        self.assertEqual([httpx.post(f"{self.url}/api/{p}/{a}", json=way, headers=out).status_code for p in ("move", "unmove")], [401] * 2)
        self.assertEqual(client.post("/api/move/" + a, json=way, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.get("/api/chats/" + b).json()["moves"], [])
        moved = send("move/" + a, **way).json()
        self.assertEqual((moved["changed"], moved["parent"], send("move/" + a, **way).json()["changed"]), (True, b, False))
        read = self.ok("elm", "read_chat", chat=a)
        self.assertEqual((read["started_from"]["chat"], read["started_from"]["from"], list(read["moved"])), (b, "system", ["next"]))  # it came from no message before
        self.assertEqual([send("unmove/" + a, seen=x).status_code for x in ("1", moved["move"] + 1)], [400, 409])
        self.assertEqual(send("unmove/" + a, seen=moved["move"]).json()["parent"], home["elm"])
        self.assertNotIn("started_from", self.ok("elm", "read_chat", chat=a))

    def test_an_assistant_moves_only_its_own_and_the_user_takes_it_back(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        a, b = (send("chats", who="elm", text=f"{t} 비밀 이야기", title=t).json()["id"] for t in ("옮길 것", "모을 곳"))
        theirs = send("chats", who="lark", text="남의 말", title="남의 갈래").json()["id"]
        self.assertEqual([t.name for t in self.call("elm") if "move" in t.name], ["move_chat", "move_task"])
        listed = self.ok("elm", "my_chats")["chats"]
        spot = {c["chat"]: c for c in listed}
        self.assertNotIn(theirs, spot)
        self.assertFalse([w for w in ("비밀 이야기", "남의", home["lark"]) if w in json.dumps(listed, ensure_ascii=False)])
        way = {"chat": a, "to": b, "parent": spot[a]["parent"], "last_move": spot[a]["last_move"]}
        for who, more in (("lark", {}), ("lark", {"to": theirs}), ("elm", {"to": theirs}), ("elm", {"chat": theirs}), ("elm", {"to": home["lark"]}), ("elm", {"chat": home["elm"]}), ("elm", {"to": a}), ("elm", {"last_move": 9})):
            self.assertTrue(self.call(who, ("move_chat", way | more))[0].isError, (who, more))
        self.assertTrue(self.call("elm", ("move_chat", {"chat": a, "to": b}))[0].isError)  # what it saw has to be said
        moved = self.ok("elm", "move_chat", **way)
        self.assertEqual((moved["changed"], moved["parent"], moved["last_moved_by"], self.ok("elm", "move_chat", **way)["changed"]), (True, b, "assistant", False))
        page = client.get("/api/chats/" + a).json()
        self.assertEqual((page["moves"][-1]["by"], page["chat"]["points"]["now"]["chat"]), ("elm", b))
        self.assertEqual(send("unmove/" + a, seen=moved["last_move"]).json()["parent"], home["elm"])
        self.assertTrue(self.call("elm", ("move_chat", way))[0].isError)
        self.assertTrue(next(c for c in self.ok("elm", "my_chats")["chats"] if c["chat"] == a)["taken_back"])

    def test_a_task_goes_to_another_conversation_of_its_own_assistant_only(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        new = send("chats", who="elm", text="", title="x")
        self.assertEqual(new.status_code, 409)
        a, theirs = (send("chats", who=w, text="말", title="모을 곳").json()["id"] for w in ("elm", "lark"))
        task = send("give", who="elm", text="옮겨 볼 일").json()["task"]
        got = self.ok("elm", "get_record", ref=task)
        self.assertNotIn("home_step", got)
        way = {"task": task, "to": a, "chat": got["chat"], "turn": got["turn"], "chat_move": got["chat_move"]}
        for who, more in (("lark", {}), ("lark", {"to": theirs}), ("elm", {"to": theirs}), ("elm", {"to": home["lark"]}), ("elm", {"turn": 2}), ("elm", {"chat": a}), ("elm", {"chat_move": 9}), ("elm", {"task": "T-999"})):
            self.assertTrue(self.call(who, ("move_task", way | more))[0].isError, (who, more))
        moved = self.ok("elm", "move_task", **way)
        self.assertEqual((moved["changed"], moved["chat"], moved["turn"], self.ok("elm", "move_task", **way)["changed"]), (True, a, 1, False))
        self.assertEqual([t["id"] for t in self.ok("elm", "read_chat", chat=a)["tasks"]], [task])
        listed = self.ok("elm", "read_steps", chat=a)
        self.assertEqual([s["owned_tasks"] for s in listed["steps"]], [[task]])
        step = listed["steps"][0]["step"]
        self.assertEqual(self.ok("elm", "get_record", ref=task)["home_step"], step)
        self.assertNotIn("home_step", self.ok("lark", "get_record", ref=task))
        edited = self.ok("elm", "change_steps", chat=a, version=listed["version"], reason="진행 정리",
                         changes=[dict(do="add", text="생략", sequence=1, status="dropped"), dict(do="add", text="검토", sequence=2)])
        self.assertEqual(edited["steps"][1]["status"], "dropped")
        for headers, status in (({}, "stopped"), ({"X-Step-Homes": "1"}, "dropped")):
            detail = client.get("/api/chats/" + a, headers=headers).json()
            self.assertEqual(detail["steps"]["steps"][1]["status"], status)
            self.assertEqual(detail["own"], [task])
        owned = self.ok("elm", "change_steps", chat=a, version=edited["version"], reason="검토 단계로",
                        changes=[dict(do="own", step=edited["steps"][-1]["step"], task=task)])
        self.assertEqual([s["owned_tasks"] for s in owned["steps"]], [[], [task]])
        page = client.get("/api/tasks/" + task).json()
        self.assertEqual((page["chat"], page["origin"]["chat"], page["history"][-1]["action"], page["history"][-1]["actor"]), (a, home["elm"], "대화 옮김", "elm"))
        self.assertEqual(client.get("/" + task).status_code, 200)  # the older page draws it too
        back = {"to": home["elm"], "from": a, "turn": 1, "seen": moved["chat_move"]}
        self.assertEqual([send("place/" + task, **(back | x)).status_code for x in ({"seen": "1"}, {"turn": True}, {"turn": None}, {"to": theirs}, {"seen": 0})], [400, 400, 400, 409, 409])
        out = {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}
        self.assertEqual(httpx.post(f"{self.url}/api/place/{task}", json=back, headers=out).status_code, 401)
        self.assertEqual(client.post("/api/place/" + task, json=back, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(send("place/" + task, **back).json()["chat"], home["elm"])
        self.assertTrue(self.call("elm", ("move_task", way))[0].isError)  # the user took it back
        self.assertNotIn("home_step", self.ok("elm", "get_record", ref=task))
        self.assertFalse(any(s["owned_tasks"] for s in self.ok("elm", "read_steps", chat=a)["steps"]))

    def test_a_move_keeps_who_asked_and_what_is_said_in_every_place_over_the_wire(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        other = send("chats", who="elm", text="x", title="모을 곳").json()["id"]
        theirs = self.ok("lark", "read_chat", chat=send("chats", who="lark", text="남의 말", title="남의 갈래").json()["id"])["waiting"][0]["id"]
        task = send("give", who="elm", text="옮겨 볼 일").json()["task"]
        tool = next(t for t in self.call("elm") if t.name == "move_task")
        self.assertIn("user_message", tool.inputSchema["properties"])
        self.assertNotIn("user_message", tool.inputSchema["required"])
        self.assertEqual((tool.annotations.readOnlyHint, tool.annotations.destructiveHint, tool.annotations.idempotentHint), (False, False, True))
        send("say/" + home["elm"], text="그 일 모을 곳으로 옮겨 줘")
        said = self.ok("elm", "read_chat", chat=home["elm"])["waiting"][-1]["id"]
        got = self.ok("elm", "get_record", ref=task)
        way = {"task": task, "to": other, "chat": got["chat"], "turn": got["turn"], "chat_move": got["chat_move"]}
        for bad in (theirs, 999, "1", True):
            self.assertTrue(self.call("elm", ("move_task", way | {"user_message": bad}))[0].isError, bad)
        self.assertTrue(self.ok("elm", "move_task", **way, user_message=said)["changed"])
        moved = self.ok("elm", "get_record", ref=task)
        self.assertEqual(moved["history"][-1]["asked_by"], {"actor": "user", "message": said, "chat": home["elm"]})
        self.assertEqual(send("say/" + home["elm"], text="옮기기 전 자리에서 덧붙이는 말").status_code, 200)
        late = self.ok("elm", "read_chat", chat=home["elm"])["waiting"][-1]["id"]
        pending = self.ok("elm", "get_record", ref=task)["review_terms"]["pending_inputs"]
        self.assertLessEqual({said, late}, {x.get("source_message") for x in pending})

    def test_a_moved_task_is_reported_over_the_wire_only_with_who_asked_for_each_move(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        other = send("chats", who="elm", text="x", title="모을 곳").json()["id"]
        read = lambda chat: self.ok("elm", "read_chat", chat=chat)["waiting"][-1]["id"]
        for chat in (home["elm"], other):  # one server for all tests here: what others left unanswered would hold a report, as it should
            left = [m["id"] for m in self.ok("elm", "read_chat", chat=chat)["waiting"]]
            if left:
                self.ok("elm", "reply", chat=chat, messages=left, result="answered", text="네")

        def take():
            send("say/" + home["elm"], text="설계 검토해 줘")
            m = read(home["elm"])
            plan = dict(v=1, scope="delivery", outside="none", review="report")
            task = self.ok("elm", "reply", chat=home["elm"], messages=[m], result="taking", text="볼게요", title=f"검토 {m}", done_when="답 전달",
                           next_check="2099-01-01T00:00:00+09:00", report_only=True, contract=dict(v=1, responsibility="take", plan=plan))["task"]["id"]
            for item in self.ok("elm", "get_record", ref=task)["review_terms"]["pending_inputs"]:
                self.ok("elm", "record_review_term", task=task, turn=1, term="no_effect", source_message=item["source_message"],
                        quote=item["text"], quote_start=0, quote_end=len(item["text"]), reason="합성 원문 대조")
            got = self.ok("elm", "get_record", ref=task)
            way = {"task": task, "to": other, "chat": got["chat"], "turn": got["turn"], "chat_move": got["chat_move"]}
            report = dict(task=task, turn=1, outcome="completed", summary="검토 완료", evidence=["검토표"], report_only=True,
                          contract=dict(v=1, scope="delivery", outside="none", status="completed", pending=[], follow_up="none", sources=[m]))
            return task, way, report

        def classify(task):
            for item in self.ok("elm", "get_record", ref=task)["review_terms"]["pending_inputs"]:
                self.ok("elm", "record_review_term", task=task, turn=1, term="no_effect", source_message=item["source_message"],
                        quote=item["text"], quote_start=0, quote_end=len(item["text"]), reason="합성 원문 대조")

        task, way, report = take()  # moved on nobody's recorded words
        self.ok("elm", "move_task", **way)
        classify(task)
        refused = self.call("elm", ("done", report))[0]
        self.assertTrue(refused.isError)
        self.assertIn("누가 옮기게", refused.content[0].text)
        task, way, report = take()  # on the user's words
        send("say/" + home["elm"], text=f"{task} 모을 곳으로 옮겨 줘")
        said = read(home["elm"])
        self.ok("elm", "reply", chat=home["elm"], messages=[said], result="answered", text="옮길게요")
        self.ok("elm", "move_task", **way, user_message=said)
        classify(task)
        self.assertEqual(self.ok("elm", "done", **report)["task"]["result"], "completed")
        task, way, report = take()  # by the user's own button
        self.assertEqual(send("place/" + task, to=other, **{"from": way["chat"]}, turn=1, seen=0).status_code, 200)
        classify(task)
        self.assertEqual(self.ok("elm", "done", **report)["task"]["result"], "completed")
        send("say/" + home["elm"], text="설계를 다시 검토해 줘")  # still unanswered when the work moves on
        asked = read(home["elm"])
        task = self.ok("elm", "create_task", user_messages=[asked], title=f"재검토 {asked}", goal="g", done_when="d", worker="elm",
                       next_check="2099-01-01T00:00:00+09:00", contract=dict(v=1, scope="delivery", outside="none", review="unknown"))["task"]["id"]
        got = self.ok("elm", "get_record", ref=task)
        self.assertEqual(send("place/" + task, to=other, **{"from": got["chat"]}, turn=1, seen=0).status_code, 200)
        held = dict(chat=home["elm"], messages=[asked], result="answered", text="옮긴 곳에서 이어 볼게요", task=task,
                    contract=dict(v=1, responsibility="held", turn=1))
        self.assertTrue(self.call("elm", ("reply", held | {"contract": dict(v=1, responsibility="held", turn=2)}))[0].isError)
        self.assertEqual(self.ok("elm", "reply", **held)["chat"], home["elm"])
        self.assertEqual(self.ok("elm", "get_record", ref=task)["chat"], other)

    def test_what_kind_of_work_it_is_is_said_over_the_wire(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        side = send("chats", who="elm", text="소식 지켜봐 줘", title="소식").json()["id"]
        m = self.ok("elm", "read_chat", chat=side)["waiting"][0]["id"]
        task = self.ok("elm", "reply", chat=side, messages=[m], result="taking", text="지켜볼게요", title="소식 보기", done_when="d", next_check="2099-01-01T00:00:00+09:00")["task"]["id"]
        self.assertIs(self.ok("elm", "get_record", ref=task)["tracking"], False)  # a far time alone means nothing
        self.assertTrue(self.call("elm", ("change_chat", {"chat": side, "archived": True}))[0].isError)
        for who, more in (("lark", {}), ("elm", {"turn": 2}), ("elm", {"task": "T-999"}), ("elm", {"tracking": None})):
            self.assertTrue(self.call(who, ("mark_tracking", {"task": task, "turn": 1, "tracking": True} | more))[0].isError, (who, more))
        self.assertTrue(self.ok("elm", "mark_tracking", task=task, turn=1, tracking=True)["changed"])
        self.assertTrue(self.ok("elm", "read_chat", chat=side)["tasks"][0]["tracking"])
        self.assertTrue(self.call("elm", ("change_chat", {"chat": side, "archived": True}))[0].isError)
        self.assertEqual(client.post("/api/chats/" + side, headers={"Origin": self.url}, json={"archived": True}).status_code, 200)
        self.assertEqual(client.get("/" + task).status_code, 200)
        self.assertEqual([send("track/" + task, **x).status_code for x in ({"turn": 1, "tracking": 1}, {"turn": "1", "tracking": False}, {"turn": 1}, {"turn": 2, "tracking": False})], [400, 400, 400, 409])
        out = {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}
        self.assertEqual(httpx.post(f"{self.url}/api/track/{task}", json={"turn": 1, "tracking": False}, headers=out).status_code, 401)
        self.assertEqual(client.post("/api/track/" + task, json={"turn": 1, "tracking": False}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertIs(send("track/" + task, turn=1, tracking=False).json()["tracking"], False)
        self.assertTrue(self.call("elm", ("mark_tracking", {"task": task, "turn": 1, "tracking": True}))[0].isError)  # the user said otherwise

    def test_projects_and_new_branches_are_the_users_alone(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        p = send("projects", who="elm", name="등록한 것").json()["id"]
        self.assertEqual([send("projects/" + p, gone=x).status_code for x in ("yes", 1)], [400, 400])
        self.assertEqual(send("projects", who="elm", name="등록한 것").status_code, 409)
        self.assertEqual([send("projects/" + p, **x).status_code for x in ({"guide": "표로 정리"}, {"name": "등록한 것"}, {"guide": None}, {"guide": "늦음", "guide_was": ""}, {"guide": "가" * 1001})], [200, 200, 200, 409, 409])
        self.assertEqual(client.get("/api/state").json()["projects"][0]["guide"], "표로 정리")  # left alone by what does not speak of it
        side = send("chats", who="elm", text="시작", project=p).json()["id"]
        read = lambda who: json.loads(self.call(who, ("read_chat", {"chat": side}))[0].content[0].text).get("project", {}).get("guide")
        self.assertEqual(read("elm"), "표로 정리")
        self.assertTrue(self.call("lark", ("read_chat", {"chat": side}))[0].isError)
        send("chats/" + side, archived=True, anyway=True, unanswered=[m["id"] for m in client.get("/api/chats/" + side).json()["messages"]])
        out = {"Origin": self.url, "Authorization": f"Bearer {TEST_TOKENS['elm']}"}
        self.assertEqual([httpx.post(f"{self.url}/api/{x}", json={"who": "elm", "name": "y"}, headers=out).status_code for x in ("projects", "projects/" + p)], [401] * 2)
        self.assertEqual(client.post("/api/projects", json={"who": "elm", "name": "y"}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertFalse([t.name for t in self.call("elm") if "project" in t.name])
        made = [send("chats", who="elm", text="첫 말", project=p, once="wire").json()["id"] for _ in range(2)]
        self.assertEqual(made[0], made[1])
        again = send("chats", who="elm", text="둘째 말", project=p, once="other")
        self.assertEqual((again.status_code, again.json()["left"]), (409, {"chat": made[0]}))
        below = send("chats", who="elm", text="그 아래", parent=made[0]).json()["id"]
        self.assertEqual(self.ok("elm", "read_chat", chat=below)["below"], {"chat": made[0], "title": "등록한 것"})

    def test_conversations_start_from_messages_over_the_wire(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url})
        home = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        send("say/" + home["elm"], text="갈라질 말")
        m = self.ok("elm", "read_chat", chat=home["elm"])["waiting"][-1]["id"]
        made = send("chats", who="elm", text="이름 없이 시작", message=m)
        self.assertEqual(made.status_code, 200)
        side = made.json()["id"]
        self.assertEqual(client.get("/api/chats/" + side).json()["start"]["text"], "갈라질 말")
        no = send(f"chats/{side}", archived=True)
        self.assertEqual((no.status_code, no.json().get("left")), (409, {"waiting": 1, "words": [m + 1], "upto": m + 1}))
        self.assertEqual([send("tasks/T-1", turn=1, action="accept", despite=x).status_code for x in ("12", {"a": 1}, ["x"])], [400] * 3)
        self.assertEqual([send(f"chats/{side}", archived=True, unanswered=x).status_code for x in ("12", {"a": 1}, ["x"], 3)], [400] * 4)
        self.assertTrue(self.call("elm", ("change_chat", {"chat": side, "archived": True, "anyway": True, "unanswered": [m + 1], "seen": m + 1}))[0].isError)
        self.assertTrue(send(f"chats/{side}", archived=True, unanswered=[m + 1], seen=m + 1).json()["archived"])
        self.assertFalse(self.call("elm", ("reply", {"chat": side, "messages": [m + 1], "result": "answered", "text": "네"}))[0].isError)
        self.assertEqual([(c["archived"], c["unread"]) for c in client.get("/api/state").json()["chats"] if c["id"] == side], [(False, 1)])
        self.assertEqual(self.ok("elm", "read_chat", chat=side)["started_from"]["id"], m)
        self.assertEqual((send("chats", who="lark", text="남의 말에서", message=m).status_code, send("chats", who="elm", text="x", message="abc").status_code), (409, 400))
        self.assertTrue(self.call("lark", ("open_chat", {"message": m}))[0].isError)
        self.assertEqual(self.ok("elm", "open_chat", message=m)["parent"], home["elm"])
        self.ok("elm", "change_chat", chat=side, title="다듬은 이름")
        self.assertEqual(send("chats/" + side, title="내 이름").json()["title"], "내 이름")
        self.assertTrue(self.call("elm", ("change_chat", {"chat": side, "title": "또 바꿈"}))[0].isError)

    def test_a_purpose_over_the_real_tool_and_the_screen_route(self):
        client, origin = self.browser(), {"Origin": self.url}
        send = lambda path, **data: client.post("/api/" + path, json=data, headers=origin)
        home = next(c["id"] for c in client.get("/api/state").json()["chats"] if c["base"] and c["who"] == "elm")
        send("say/" + home, text="베란다 텃밭 이야기")
        began = self.ok("elm", "read_chat", chat=home)["waiting"][-1]["id"]
        side = send("chats", who="elm", text="상추부터", message=began).json()["id"]
        read = lambda: self.ok("elm", "read_chat", chat=side)
        change = lambda **args: self.call("elm", ("change_chat", {"chat": side} | args))[0]
        self.assertNotIn("purpose", read())
        schema = {t.name: t for t in self.call("elm")}["change_chat"].inputSchema
        self.assertNotIn("purpose", schema.get("required", []))
        first = self.ok("elm", "change_chat", chat=side, purpose={"text": "봄까지 상추 키우기", "message": began, "seen": 0})
        had = read()["purpose"]
        self.assertEqual(first["purpose"], had | {"changed": True})

        # what an app fills in for what it was not told asks for nothing
        for blank in ("", None, {}, {"text": "", "message": None, "seen": None}, {"text": "", "message": 0, "seen": 0}):
            with self.subTest(blank=blank):
                done = change(title="텃밭", purpose=blank)
                self.assertFalse(done.isError, done.content)
                self.assertNotIn("purpose", json.loads(done.content[0].text))
                self.assertEqual(read()["purpose"], had)
        for wrong in ({"text": "바꿈", "message": str(began), "seen": had["seen"]}, {"text": "바꿈", "message": True, "seen": had["seen"]},
                      {"text": 5, "message": began, "seen": had["seen"]}, {"text": "바꿈", "message": began, "seen": had["seen"], "by": "user"},
                      {"text": "바꿈"}, "봄까지"):
            with self.subTest(wrong=wrong):
                self.assertTrue(change(title="바뀌면 안 됨", purpose=wrong).isError)
                self.assertEqual((read()["title"], read()["purpose"]), ("텃밭", had))

        mine = send("purpose/" + side, text="내가 먹을 만큼만", seen=had["seen"])
        self.assertEqual((mine.status_code, mine.json()), (200, {"changed": True}))
        self.assertEqual(send("purpose/" + side, text="내가 먹을 만큼만", seen=had["seen"]).json(), {"changed": False})  # an answer lost, sent again
        late = send("purpose/" + side, text="늦은 글", seen=had["seen"])
        self.assertEqual(late.status_code, 409)
        self.assertIn("쓴 글은 그대로", late.json()["message"])
        self.assertEqual([send("purpose/" + side, **x).status_code for x in ({"text": "x", "seen": "1"}, {"text": 5, "seen": 0}, {"text": "x"}, {"seen": 0})], [400] * 4)
        self.assertEqual(client.post("/api/purpose/" + side, json={"text": "x", "seen": 0}, headers={"Origin": "https://evil.example"}).status_code, 403)
        outside = origin | {"Authorization": f"Bearer {TEST_TOKENS['elm']}"}
        self.assertEqual(httpx.post(f"{self.url}/api/purpose/{side}", json={"text": "x", "seen": 0}, headers=outside).status_code, 401)

        # a screen from before this knows nothing of it: its saves leave it alone
        self.assertEqual(send("chats/" + side, title="내 텃밭").status_code, 200)
        self.assertEqual(send("chats/" + side, title="내 텃밭", purpose="").status_code, 200)
        shown = client.get("/api/chats/" + side).json()["purpose"]
        self.assertEqual((shown["text"], shown["by"]), ("내가 먹을 만큼만", "user"))
        self.assertEqual([(p["text"], p["by"], p["source"]) for p in shown["past"]], [("봄까지 상추 키우기", "elm", {"chat": home, "message": began})])
        self.assertNotIn("내가 먹을 만큼만", client.get("/api/state").text)
        self.assertEqual(read()["purpose"]["text"], "내가 먹을 만큼만")

    def test_writes_need_the_session_and_this_page(self):
        client, good = self.browser(), {"Origin": self.url}
        body = {"who": "elm", "text": "시험"}
        self.assertEqual(httpx.post(self.url + "/api/give", json=body, headers=good).status_code, 401)
        self.assertEqual(httpx.get(self.url + "/api/state").status_code, 401)
        for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "null"}, good | {"Content-Type": "text/plain"}):
            self.assertEqual(client.post("/api/give", content=json.dumps(body), headers={"Content-Type": "application/json"} | headers).status_code, 403, headers)
        self.assertEqual(client.post("/api/give", json=body, headers=good).status_code, 200)
        self.assertEqual(client.post("/api/tasks/T-1", json={"action": "accept"}, headers=good).status_code, 400)
        self.assertEqual(client.post("/api/chats/H-999", json={"title": "x"}, headers=good).status_code, 409)
        self.assertEqual(client.get("/api/nothing").status_code, 404)

    def test_only_style_and_script_are_kept_by_the_browser(self):
        client = self.browser()
        home = client.get("/records")
        self.assertEqual(home.headers["cache-control"], "no-store")
        self.assertIn("script-src 'self';", home.headers["content-security-policy"])
        for pattern, kind in ((r'href="(/style\.css\?v=\w+)"', "text/css"), (r'<script src="(/app\.js\?v=\w+)" defer></script>', "text/javascript"),
                              (r'rel="manifest" href="(/app\.webmanifest\?v=\w+)"', "application/manifest+json"), (r'rel="apple-touch-icon" href="(/icon\.png\?v=\w+)"', "image/png")):
            kept = httpx.get(self.url + re.search(pattern, home.text)[1])
            self.assertEqual((kept.status_code, kept.headers["content-type"].split(";")[0]), (200, kind))
            self.assertIn("immutable", kept.headers["cache-control"])
        self.assertEqual(home.text.count("<script"), 1)
        self.assertNotIn("<script", httpx.get(self.url + "/login").text)

    def test_hidden_words_cannot_stretch_the_page(self):
        """.sr-only is absolute: without a positioned scroller a long conversation leaves empty space under the page."""
        css = (HERE / "ui" / "ui.css").read_text()
        self.assertRegex(css, r"\n\.scroll \{ position: relative;")

    def test_every_kind_has_a_page(self):
        self.ok("lark", "save_memo", title="웹 메모", body="본문", tags=["웹"])
        w = self.ok("elm", "start_watch", title="웹 추적", target="https://example.com/watch", condition="변경", every_minutes=60, until="2099-01-01T09:00:00+09:00")["watch"]
        self.ok("elm", "report_check", watch=w["id"], ok=False, note="접속 오류")
        self.ok("elm", "end_watch", watch=w["id"], reason="시험 끝")
        c = self.ok("elm", "contact_user", kind="question", about="웹 질문", text="볼까요?", ref=w["id"])["contact"]
        client = self.browser()
        for ref in ("M-1", w["id"], c):
            self.assertEqual(client.get("/" + ref).status_code, 200, ref)
        self.assertEqual(client.get("/watches", follow_redirects=False).headers["location"], "/records#watches")
        tasks, watches, memos = client.get("/records").text.split('<section class="tab"')[1:]
        self.assertIn("볼까요?", memos)
        self.assertIn("웹 메모", memos)
        self.assertIn("웹 추적</a>", watches)
        self.assertIn('대상: <a href="https://example.com/watch"', watches)
        for text in ("볼까요?", "웹 메모"):
            self.assertNotIn(text, tasks + watches)

    def test_wrong_password_is_limited_and_log_has_no_secret(self):
        # runs against its own throttle window: ten misses, then even the right password waits
        from starlette.testclient import TestClient
        from web import Web
        now = [1000.0]
        client = TestClient(Web(None, self.data / "web-password", lambda: now[0]), follow_redirects=False)
        codes = [client.post("/login", data={"password": "no"}).status_code for _ in range(11)]
        self.assertEqual(codes, [401] * 10 + [429])
        self.assertEqual(client.post("/login", data={"password": PASSWORD}).status_code, 429)
        now[0] += 601
        self.assertEqual(client.post("/login", data={"password": PASSWORD}).status_code, 303)
        log = (self.data / "log").read_text()
        for secret in [*TEST_TOKENS.values(), PASSWORD, "볼까요?"]:
            self.assertNotIn(secret, log)


class Files(unittest.TestCase):
    def test_issue_stores_only_a_hash_and_open_file_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            tokens = Tokens(Path(folder) / "tokens")
            token = tokens.issue("lark")
            self.assertEqual(tokens.who(token.encode()), "lark")
            self.assertNotIn(token, tokens.path.read_text())
            self.assertNotEqual(tokens.issue("lark"), token)
            self.assertIsNone(tokens.who(token.encode()))
            os.chmod(tokens.path, 0o644)
            with self.assertRaises(RuntimeError):
                tokens.names()

    def test_links(self):
        self.assertEqual(rich('"https://a.example/?x=1&y=2".'), '&quot;<a href="https://a.example/?x=1&amp;y=2" rel="noreferrer">https://a.example/?x=1&amp;y=2</a>&quot;.')
        self.assertNotIn("<a", rich("javascript:alert(1)"))
        self.assertIn('href="/T-3"', rich("T-3 참고"))


class PasswordCommand(unittest.TestCase):
    def test_in_a_terminal_it_retries_then_saves_without_echo(self):
        with tempfile.TemporaryDirectory() as folder:
            pid, fd = pty.fork()
            if not pid:
                os.execv(sys.executable, [sys.executable, str(HERE / "admin.py"), "--data", folder, "password"])
            seen = ""

            def until(text):
                nonlocal seen
                while text not in seen:
                    self.assertTrue(select.select([fd], [], [], 20)[0], seen)
                    seen += os.read(fd, 4096).decode(errors="ignore")
                seen = seen[seen.index(text) + len(text):]
                return seen

            everything = []
            for prompt, typed in (("보이지 않음): ", ""), ("보이지 않음): ", PASSWORD), ("한 번 더: ", "different one"),
                                  ("보이지 않음): ", PASSWORD), ("한 번 더: ", PASSWORD)):
                everything.append(until(prompt))
                os.write(fd, typed.encode() + b"\n")
            everything.append(until("저장했습니다"))
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)
            os.close(fd)
            self.assertNotIn(PASSWORD, "".join(everything))
            saved = Path(folder) / "web-password"
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            self.assertEqual(saved.read_text(), hash_password(PASSWORD, saved.read_text().split(":")[0]))


if __name__ == "__main__":
    unittest.main()
