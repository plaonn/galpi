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


class Lookup(ChatCase):
    def lookup(self, **kwargs):
        from look_back import lookup
        return lookup(self.s, self.home['elm'], 'elm', **kwargs)

    def test_unread_is_counted_not_returned_then_visible_when_read(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 감자 문장')
        before = self.rows()
        answer = self.lookup(query='합성 감자')
        self.assertEqual(answer['messages'], [])
        self.assertEqual(answer['unread'], 1)
        self.assertEqual(self.rows(), before)
        self.c.read(chat, me='elm')
        answer = self.lookup(query='합성 감자')
        self.assertEqual(answer['messages'][0]['text'], '합성 감자 문장')

    def test_wrong_chat_and_altered_cursor_are_refused(self):
        from look_back import lookup
        chat = self.home['elm']
        for i in range(12):
            self.c.say(chat, f'합성 검색 {i}')
        self.c.read(chat, me='elm')
        result = self.lookup(query='합성')
        cursor = result['cursor']
        with self.assertRaises(Refused):
            self.lookup(query='다른말', cursor=cursor)
        with self.assertRaises(Refused):
            self.lookup(query='합성', cursor=cursor[:-1] + ('A' if cursor[-1] != 'A' else 'B'))
        with self.assertRaises(Refused):
            lookup(self.s, self.home['lark'], 'elm')

    def test_search_and_message_pages_are_bounded(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 ' + '가' * 19990 + ' 끝말')
        self.c.read(chat, me='elm')
        out = self.lookup(query='끝말')
        self.assertEqual(len(out['messages']), 1)
        self.assertLessEqual(out['scanned_chars'], 600000)
        ident = out['messages'][0]['id']
        page = self.lookup(message=ident)
        self.assertEqual(len(page['message']['text']), 2000)
        parts = [page['message']['text']]
        while 'cursor' in page:
            page = self.lookup(message=ident, cursor=page['cursor'])
            parts.append(page['message']['text'])
        self.assertTrue(''.join(parts).endswith('끝말'))
