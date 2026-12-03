"""맥에서만 달라지는 동작 (어느 운영체제에서 돌려도 확인됩니다)."""
import json
import os
import unittest

import numpy as np
from unittest.mock import Mock, patch

from app import cli_ai, notify, version
from app.audio import capture


class MacTests(unittest.TestCase):
    def test_pc_sound_never_falls_back_to_microphone(self):
        with patch.object(capture, "IS_WINDOWS", False), patch.object(capture.sys, "platform", "linux"):
            for kind in ("loopback", "silent"):
                with self.assertRaises(capture.AudioUnavailable):
                    capture.make_source(kind)
            self.assertEqual(capture.make_source("microphone").kind, "microphone")

    def test_mac_meeting_sound_mixes_computer_sound_into_microphone(self):
        from app.audio import mac_sound

        with patch.object(capture, "IS_WINDOWS", False), patch.object(capture.sys, "platform", "darwin"):
            src = capture.make_source("loopback", device_index=3)
        self.assertIsInstance(src, mac_sound.MacMeetingSource)
        self.assertEqual((src.mic.kind, src.mic.device_index), ("microphone", 3))
        mic = [np.full(800, 0.1, np.float32), np.full(800, 0.1, np.float32)]
        src.mic.chunks = lambda: iter(mic)
        src._buf = np.full(1000, 0.5, np.float32)          # 컴퓨터 소리가 마이크보다 적게 쌓인 경우
        out = list(src.chunks())
        self.assertTrue(np.allclose(out[0], 0.6))
        self.assertTrue(np.allclose(out[1][:200], 0.6) and np.allclose(out[1][200:], 0.1))
        self.assertEqual(len(src._buf), 0)

    def test_missing_helper_is_a_clear_message(self):
        from app.audio import mac_sound

        with patch.object(mac_sound, "HELPER", mac_sound.paths.ROOT / "없음"):
            with self.assertRaisesRegex(capture.AudioUnavailable, "마이크"):
                mac_sound.MacMeetingSource().start()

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
