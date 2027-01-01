"""Synthetic report-only work, moved and reopened with user attachments."""
from test_moved import ReportCase
from review_uploads import ReviewUploads
from store import Refused
from test_contracts import attested, FINDING, METRICS


class MovedReportAttachments(ReportCase):
    def test_report_parity(self):
        for kind in ("delivery", "external"):
            for order in ("move_first", "reopen_first"):
                for attached in (False, True):
                    with self.subTest(kind=kind, order=order, attached=attached):
                        self.setUp()
                        self.c.registered = lambda who: f"synthetic registration {who}"
                        task = self.taken(kind)
                        if order == "move_first":
                            self.ask_move(self.b)
                        self.report()
                        closed = self.c.task(task)
                        self.assertEqual((closed["result"], closed["turn"]), ("completed", 1))
                        self.c.say(self.c_, "다른 대화의 합성 메시지", cards=[])
                        unrelated = self.s._look(lambda db, now: db.execute("SELECT max(id) FROM messages WHERE chat=?", (int(self.c_[2:]),)).fetchone()[0])
                        if attached:
                            drafts = ReviewUploads(self.c)
                            held = drafts.reserve([int(task[2:]), closed["turn"], "reopen", "", "0f" * 16, 0], "synthetic.txt", 1)
                            drafts.part_path(held).write_bytes(b"x")
                            drafts.stage(held)
                            drafts.submit(task, "reopen", closed["turn"], "다시 확인", "", "0f" * 16, [0])
                        else:
                            self.c.act(task, closed["turn"], "reopen", "다시 확인")
                        self.s.ack("elm", task, 2, self.at(5))
                        if attached:
                            message = self.s._look(lambda db, now: db.execute("SELECT message FROM files WHERE stored=?", (held["stored"],)).fetchone()[0])
                            self.assertIn(message, self.inputs(task))
                            self.c.reply("elm", closed["chat"], [message], "확인합니다", "answered", task=task)
                        if order == "reopen_first":
                            self.ask_move(self.b)
                        current = self.c.task(task)
                        self.assertEqual((current["holder"], current["turn"]), ("elm", 2))
                        self.classify(task)
                        if kind == "external":
                            evidence = list(METRICS) + ["합성 수정 후 확인한 새 근거"]
                            self.s.note("elm", task, "합성 재확인", evidence, FINDING)
                            event = self.c.about(task)["work_contract"]["evidence_event"]
                            contract, what = attested(self.source, event), dict(summary=FINDING, evidence=evidence)
                        else:
                            contract, what = self.statement()
                            what["evidence"] = list(what["evidence"]) + ["합성 수정 후 확인한 새 근거"]
                        before = self.rows()
                        for bad in (dict(me="lark", turn=2), dict(me="elm", turn=3)):
                            with self.assertRaises(Refused):
                                self.report((contract, what), **bad)
                        self.assertEqual(self.rows(), before)
                        self.report((contract, what), turn=2)
                        self.assertEqual(self.c.task(task)["result"], "completed")
                        self.assertNotIn(unrelated, self.inputs(task))
                        self.assertIsNone(self.s._look(lambda db, now: db.execute("SELECT handled_at FROM messages WHERE id=?", (unrelated,)).fetchone()[0]))
