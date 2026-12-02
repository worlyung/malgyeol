"""맥에서만 달라지는 동작 (어느 운영체제에서 돌려도 확인됩니다)."""
import json
import os
import unittest
from unittest.mock import Mock, patch

from app import cli_ai, notify, version
from app.audio import capture


class MacTests(unittest.TestCase):
    def test_pc_sound_never_falls_back_to_microphone(self):
        with patch.object(capture, "IS_WINDOWS", False):
            for kind in ("loopback", "silent"):
                with self.assertRaises(capture.AudioUnavailable):
                    capture.make_source(kind)
            self.assertEqual(capture.make_source("microphone").kind, "microphone")

    def _latest(self, platform, data):
        response = Mock(content=json.dumps({"product": "malgyeol", "version": "9.0", **data}).encode())
        with patch.object(version.httpx, "get", return_value=response), patch.object(version.sys, "platform", platform):
            return version.fetch_latest()

    def test_update_offers_the_file_for_this_system(self):
        win = {"name": "a.exe", "url": "https://example.com/a.exe"}
        mac = {"name": "a.dmg", "url": "https://example.com/a.dmg"}
        self.assertEqual(self._latest("win32", {"download": win, "download_mac": mac})["assets"][0]["name"], "a.exe")
        self.assertEqual(self._latest("darwin", {"download": win, "download_mac": mac})["assets"][0]["name"], "a.dmg")
        self.assertIsNone(self._latest("darwin", {"download": win}))

    def test_finder_path_is_filled_once(self):
        with patch.object(cli_ai.sys, "platform", "darwin"), patch.dict(os.environ, {"PATH": "/usr/bin"}):
            cli_ai._refresh_path()
            first = os.environ["PATH"]
            cli_ai._refresh_path()
            self.assertEqual(os.environ["PATH"], first)
            self.assertIn("/opt/homebrew/bin", first)

    def test_notification_text_is_passed_as_argument(self):
        body = '" & do shell script "x'
        with patch.object(notify.sys, "platform", "darwin"), patch.object(notify.subprocess, "run") as run:
            notify._run({"LT_TITLE": "제목", "LT_BODY": body})
        args = run.call_args.args[0]
        self.assertEqual(args[-2:], ["제목", body])
        self.assertNotIn(body, args[2])


if __name__ == "__main__":
    unittest.main()
