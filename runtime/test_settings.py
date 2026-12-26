"""Synthetic configuration only. Exercise defaults separately from the CI profile."""

import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

import web


def profile(**env):
    with patch.dict(os.environ, env, clear=True):
        return runpy.run_path(str(Path(__file__).with_name("settings.py")))


class Settings(unittest.TestCase):
    def test_no_implicit_destinations(self):
        settings = profile()
        self.assertEqual(settings["ORIGINS"], {})
        self.assertEqual(settings["PREISSUED"], {})

    def test_named_client_and_palette_compatibility(self):
        url = "https://client.example/callback"
        settings = profile(GALPI_MOBILE_CLIENT="ExampleClient", GALPI_MOBILE_CALLBACK=url,
                           GALPI_LARK_ALIAS="neutral", GALPI_LOGIN_COOKIE="__Host-example")
        self.assertEqual(settings["PREISSUED"], {"ExampleClient": url})
        self.assertEqual(settings["LOGIN_COOKIE"], "__Host-example")
        self.assertEqual(settings["PALETTES"]["neutral"], "lark")
        with patch.object(web, "PALETTES", settings["PALETTES"]):
            file = unittest.mock.Mock()
            file.read_text.return_value = '{"one":"neutral","two":"unknown","user":"neutral"}'
            self.assertEqual(web.read_brands(file), {"one": "lark"})

    def test_bad_settings_fail_closed(self):
        for env in ({"GALPI_CHATGPT_ORIGIN": "https://app.example/path"},
                    {"GALPI_CLAUDE_ORIGIN": "http://app.example"},
                    {"GALPI_MOBILE_CALLBACK": "https://app.example@other.example/callback"},
                    {"GALPI_MOBILE_CALLBACK": "https://app.example/callback?next=1"},
                    {"GALPI_MOBILE_CLIENT": "Claude"}, {"GALPI_LOGIN_COOKIE": ""},
                    {"GALPI_LARK_ALIAS": "spruce"}):
            with self.subTest(field=next(iter(env))), self.assertRaises(ValueError):
                profile(**env)
