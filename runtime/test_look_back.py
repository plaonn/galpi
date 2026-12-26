"""Synthetic checks for conversation history discovery."""

from test_chat import ChatCase
from store import Refused


class Earlier(ChatCase):
    def test_short_history_is_unchanged_and_other_assistants_cannot_read(self):
        chat = self.home["elm"]
        self.c.say(chat, "합성 메시지")
        self.assertNotIn("earlier", self.c.read(chat, me="elm"))
        with self.assertRaisesRegex(Refused, "읽을 수 있는 내 대화가 아닙니다"):
            self.c.read(chat, me="lark")

    def test_owner_is_told_when_recent_history_is_omitted(self):
        chat = self.home["elm"]
        for i in range(12):
            self.c.say(chat, f"합성 메시지 {i}")
            waiting = self.c.read(chat, me="elm")["waiting"]
            self.c.reply("elm", chat, [waiting[-1]["id"]], "확인했어요", "answered")
        result = self.c.read(chat, me="elm")
        self.assertGreater(result["earlier"]["messages"], 0)
        self.assertGreater(result["earlier"]["from_user"], 0)
        self.assertNotIn("earlier", self.c.read(chat, before=result["recent"][0]["id"], me="elm"))
