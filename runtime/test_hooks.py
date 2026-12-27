import base64
from contextlib import closing
import hashlib
import hmac
import json
import unittest

from hooks import DAY, EVENT, LIFE, RETRY, Failed, Hooks, post, public, target
from test_store import HOUR, Case

URL = "https://hooks.example.com/a?b=1"
KEY, NEXT = b"k" * 32, b"n" * 32


def whsec(key):
    return "whsec_" + base64.b64encode(key).decode()


class HooksCase(Case):
    def setUp(self):
        super().setUp()
        self.sent, self.status, self.echo = [], 200, True
        self.h = Hooks(self.s, "https://h.example", self.receive)

    def receive(self, url, body, headers):
        message = json.loads(body)
        if message.get("type") == "verification":
            self.verified = headers
            return 200, json.dumps({"challenge": message["challenge"] if self.echo else "no"}).encode()
        self.sent.append((message, headers, body))
        if isinstance(self.status, Exception):
            raise self.status
        return self.status, b""

    def ask(self, method, who="elm", secret=KEY, url=URL, **more):
        params = {"name": EVENT, "arguments": {}, "delivery": {"mode": "webhook", "url": url, "secret": whsec(secret)}} | more
        return self.h.answer(who, {"id": 1, "method": "events/" + method, "params": params})

    def told(self):
        self.sent.clear()
        self.h.deliver()
        return [(m["data"]["reason"], m["data"]["ref"]) for m, _, _ in self.sent]


class Events(HooksCase):
    def test_what_others_did_is_told_only_once(self):
        self.task("elm")  # before the subscription: not told
        self.now += 1
        self.assertIn("result", self.ask("subscribe"))
        given = self.task("elm", title="새 일")["id"]
        asked = self.s.create_task("elm", "맡긴 일", "g", "d", "lark")["task"]["id"]
        self.assertEqual(self.told(), [("assigned", given)])
        self.s.done("lark", asked, 1, "completed", "끝")
        self.assertEqual(self.told(), [("finished", asked)])
        self.assertEqual(self.told(), [])

    def test_a_task_left_for_oneself_is_told_unless_taken_at_once(self):
        self.ask("subscribe")
        self.s.create_task("elm", "지금 할 일", "g", "d", "elm", next_check=self.at(5))
        later = self.s.create_task("elm", "나중에 할 일", "g", "d", "elm")["task"]["id"]
        self.assertEqual(self.told(), [("assigned", later)])
        self.s.done("elm", later, 1, "completed", "끝")
        self.s.start_watch("elm", "추적", "대상", "조건", 60, self.at(5))
        self.s.report_check("elm", "W-1", True, event="바뀜", action_needed="살펴보기")
        self.assertEqual(self.told(), [])

    def test_a_result_to_review_and_a_returned_task_are_new_turns(self):
        self.ask("subscribe")
        ref = self.s.create_task("elm", "검수할 일", "g", "d", "lark", True)["task"]["id"]
        self.s.done("lark", ref, 1, "completed", "끝")
        self.assertEqual(self.told(), [("assigned", ref)])
        self.s.done("elm", ref, 2, "returned", "다시")
        self.s.done("lark", ref, 3, "completed", "끝")
        self.assertEqual(self.told(), [("assigned", ref)])

    def test_the_message_is_signed_and_carries_no_content(self):
        sub = self.ask("subscribe")["result"]
        self.assertEqual((sub["cursor"], sub["truncated"], sub["refreshBefore"]), (None, False, "2027-12-19T00:00:00Z"))
        ref = self.task("elm")["id"]
        self.told()
        message, headers, body = self.sent[0]
        self.assertEqual(message, {"eventId": headers["webhook-id"], "name": EVENT, "timestamp": "2026-12-19T00:00:00Z",
                                   "data": {"reason": "assigned", "ref": ref}, "cursor": None})
        raw = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
        self.assertEqual(headers["webhook-signature"], "v1," + base64.b64encode(hmac.new(KEY, raw, hashlib.sha256).digest()).decode())
        self.assertEqual(headers["X-MCP-Subscription-Id"], sub["id"])
        self.assertEqual(self.verified["X-MCP-Subscription-Id"], sub["id"])

    def test_refresh_keeps_one_subscription_and_signs_with_both_keys_for_a_day(self):
        first = self.ask("subscribe")["result"]["id"]
        self.assertEqual(self.ask("subscribe", secret=NEXT)["result"]["id"], first)
        ref = self.task("elm")["id"]
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(len(self.sent[0][1]["webhook-signature"].split()), 2)
        self.s.ack("elm", ref, 1, self.at(48))  # no outstanding work to remind about tomorrow
        self.now += DAY + 1
        self.task("elm", title="다음 날")
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(len(self.sent[0][1]["webhook-signature"].split()), 1)

    def test_failures_are_retried_with_the_same_id_until_given_up(self):
        self.ask("subscribe")
        self.task("elm")
        ids = set()
        for problem, wait in zip([500, TimeoutError(), 302, 500, 500, 500, 500], (*RETRY, 9 * HOUR)):
            self.status = problem
            self.assertEqual(len(self.told()), 1)
            ids.add(self.sent[0][0]["eventId"])
            self.assertEqual(self.told(), [])
            self.now += wait
        self.assertEqual((self.told(), len(ids)), ([("assigned", "T-1")], 1))
        self.assertNotIn(self.sent[0][0]["eventId"], ids)  # the exhausted delivery never returns

    def test_a_turn_taken_meanwhile_is_not_retried(self):
        self.ask("subscribe")
        ref = self.task("elm")["id"]
        self.status = 500
        self.told()
        self.s.ack("elm", ref, 1, self.at(5))
        self.now += HOUR
        self.assertEqual(self.told(), [])

    def test_it_stops_when_gone_unsubscribed_expired_or_revoked(self):
        self.ask("subscribe")
        self.status = 410
        self.task("elm")
        self.assertEqual(self.told(), [("assigned", "T-1")])
        self.status = 200
        second = self.task("elm", title="2")["id"]
        self.assertEqual(self.told(), [("assigned", second)])
        self.now += 1
        self.ask("subscribe")
        self.assertEqual((self.ask("unsubscribe")["result"], self.ask("unsubscribe")["result"]), ({}, {}))
        self.task("elm", title="3")
        self.assertEqual(self.told(), [])
        self.now += 1
        self.ask("subscribe")
        self.names.discard("elm")
        self.assertEqual(self.told(), [])
        self.names.add("elm")
        self.now += LIFE + 1
        late = self.task("elm", title="4")["id"]
        self.assertEqual(self.told(), [])
        self.ask("subscribe")  # resumed: what came while it was expired is told
        self.assertEqual(self.told(), [("assigned", late)])

    def test_assistants_do_not_share_subscriptions(self):
        mine = self.ask("subscribe")["result"]["id"]
        self.assertNotEqual(self.ask("subscribe", who="spruce")["result"]["id"], mine)
        self.ask("unsubscribe", who="spruce")
        self.task("elm")
        self.assertEqual(len(self.told()), 1)

    def test_bad_requests_leave_nothing_behind(self):
        self.echo = False
        self.assertEqual(self.ask("subscribe")["error"]["data"], {"reason": "challenge_failed"})
        self.echo = True
        for bad in (dict(name="x"), dict(arguments={"a": 1}), dict(delivery=None), dict(delivery={"mode": "poll", "url": URL}),
                    dict(delivery={"mode": "webhook", "url": URL}), dict(delivery={"mode": "webhook", "url": URL, "secret": whsec(b"short")})):
            self.assertEqual(self.ask("subscribe", **bad)["error"]["code"], -32602, bad)
        self.assertEqual(self.h.answer("elm", {"id": 1, "method": "events/subscribe", "params": [1]})["error"]["code"], -32602)
        self.task("elm")
        self.assertEqual(self.told(), [])

    def test_life_follows_the_request_within_limits(self):
        for asked, given in ((None, None), (10 ** 15, "2027-12-19T00:00:00Z"), (1, "2026-12-19T01:00:00Z"), (DAY * 1000, "2026-12-20T00:00:00Z")):
            self.assertEqual(self.ask("subscribe", ttlMs=asked)["result"]["refreshBefore"], given)


    def test_without_an_end_it_lasts_until_it_is_stopped(self):
        self.ask("subscribe", ttlMs=None)
        self.now += 3 * LIFE
        self.ask("subscribe", who="spruce")  # clears out old ones
        ref = self.task("elm")["id"]
        self.assertEqual(self.told(), [("assigned", ref)])
        self.ask("unsubscribe")
        self.task("elm", title="2")
        self.assertEqual(self.told(), [])


class Link(HooksCase):
    def key(self, **more):
        return self.h.link("lark", **more).removeprefix("https://h.example/new/")

    def test_the_number_moves_once_for_each_new_thing(self):
        key = self.key()
        self.task("lark", next_check=self.at(5))  # own task, taken at once
        self.assertEqual(self.h.number(key), 0)
        ref = self.s.create_task("elm", "부탁", "g", "d", "lark")["task"]["id"]
        self.assertEqual([self.h.number(key) for _ in range(3)], [1, 1, 1])  # still being handled
        self.h.read_inbox("lark")
        self.s.ack("lark", ref, 1, self.at(5))
        self.assertEqual(self.h.number(key), 1)
        self.s.done("spruce", self.task()["id"], 1, "completed", "끝")
        self.assertEqual(self.h.number(key), 2)
        self.h.read_inbox("lark")
        self.s.create_task("elm", "부탁 2", "g", "d", "lark")
        self.assertEqual(self.h.number(key), 3)
        self.assertEqual(self.h.number(self.key(renew=True)), 3)

    def test_what_was_handled_before_the_check_does_not_move_it(self):
        key = self.key()
        self.s.ack("lark", self.s.create_task("elm", "부탁", "g", "d", "lark")["task"]["id"], 1, self.at(5))
        self.s.done("spruce", self.task()["id"], 1, "completed", "끝")
        self.h.read_inbox("lark")
        self.assertEqual(self.h.number(key), 0)

    def test_it_starts_over_after_999(self):
        key = self.key()
        with closing(self.s._connect()) as db:
            db.execute("BEGIN")
            db.executemany("INSERT INTO counted VALUES('lark',?,1,'assigned')", [(n,) for n in range(1001, 2000)])
            db.execute("COMMIT")
        self.assertEqual(self.h.number(key), 999)
        self.s.create_task("elm", "부탁", "g", "d", "lark")
        self.assertEqual(self.h.number(key), 0)

    def test_the_key_is_stable_and_stops_when_renewed_or_revoked(self):
        key = self.key()
        self.assertEqual(self.key(), key)
        new = self.key(renew=True)
        self.assertEqual((self.h.number(key), self.h.number("")), (None, None))
        self.assertEqual(self.h.number(new), 0)
        self.names.discard("lark")
        self.assertIsNone(self.h.number(new))


class Callback(unittest.TestCase):
    def test_only_public_https_addresses(self):
        for bad in ("http://a.example/", "https://u:p@a.example/", "https://a.example/#x", "https://a.example:8443/", "https:///x",
                    "https://a.example/ x", "https://[::1", "", None, 3, ["https://a.example/"]):
            with self.assertRaises(Failed, msg=bad):
                target(bad)
        for bad in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.100.1.1", "0.0.0.0", "224.0.0.1", "::1", "fe80::1%en0", "fd00::1",
                    "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::"):
            self.assertFalse(public(bad), bad)
        for good in ("1.1.1.1", "2606:4700:4700::1111"):
            self.assertTrue(public(good), good)
        with self.assertRaises(PermissionError):
            post("https://127.0.0.1/", b"", {})


if __name__ == "__main__":
    unittest.main()
