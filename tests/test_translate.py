"""외국어 번역: 어떤 문장을 옮기는지, 키 보관, 문장에 번역이 붙는 흐름, 회의록에 함께 나오는지."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config, export, paths, session, translate


class TranslateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in (("DATA_DIR", self.root), ("SETTINGS_FILE", self.root / "settings.json"),
                            ("SECRETS_FILE", self.root / ".env"), ("GLOSSARY_FILE", self.root / "glossary.json")):
            p = patch.object(paths, name, value)
            p.start()
            self.addCleanup(p.stop)
        config._cache = config._cache_stamp = None
        self.addCleanup(lambda: setattr(config, "_cache", None))

    def test_only_sentences_without_hangul_are_foreign(self):
        self.assertTrue(translate.is_foreign("Chúng ta cố gắng ký biên bản ghi nhớ."))
        self.assertTrue(translate.is_foreign("Twelve meters should work."))
        self.assertTrue(translate.is_foreign("三月末までに署名しましょう。"))
        self.assertFalse(translate.is_foreign("숙박은 저희가 준비하겠습니다."))
        self.assertFalse(translate.is_foreign("MOU는 3월에 맺습니다."))
        self.assertFalse(translate.is_foreign("12, 3."))

    def test_key_is_kept_in_env_and_masked_on_screen(self):
        config.save({"translate": {"enabled": True, "gemini_key": "AIza-secret-1234"}})
        self.assertNotIn("AIza", (self.root / "settings.json").read_text("utf-8"))
        self.assertIn("GEMINI_API_KEY", (self.root / ".env").read_text("utf-8"))
        shown = config.public()["translate"]
        self.assertEqual((shown["enabled"], shown["gemini_key"][-4:]), (True, "1234"))
        self.assertNotIn("secret", shown["gemini_key"])
        self.assertEqual(translate.mode(config.load()), "gemini")
        config.save({"translate": {"enabled": False}})
        self.assertEqual(translate.mode(config.load()), "")

    def test_summary_gemini_key_is_used_when_no_own_key(self):
        config.save({"translate": {"enabled": True}})
        self.assertEqual(translate.mode(config.load()), "soniox")      # 키가 없으면 Soniox 자체 번역
        config.save({"summary": {"provider": "gemini", "api_key": "AIza-sum"}})
        self.assertEqual(translate.key(), "AIza-sum")

    def test_foreign_sentence_gets_translation_event(self):
        config.save({"translate": {"enabled": True, "gemini_key": "k"}})
        sess = session.Session.__new__(session.Session)
        sess.id, sess.store, events = "s1", session.TranscriptStore(self.root), []
        done = threading.Event()
        sess.on_event = lambda e: (events.append(e), done.set())
        ko = session.Segment(id=1, start=0, end=2, text="숙박은 저희가 준비하겠습니다.")
        vi = session.Segment(id=2, start=3, end=5, text="Rất tốt.")
        sess.store.add(ko)
        sess.store.add(vi)
        with patch.object(translate, "to_korean", side_effect=lambda t: "아주 좋습니다.") as call:
            sess._maybe_translate(ko)
            sess._maybe_translate(vi)
            self.assertTrue(done.wait(5))
        call.assert_called_once_with("Rất tốt.")
        self.assertEqual(events[0]["segments"][0]["translation"], "아주 좋습니다.")
        self.assertEqual((vi.translation, vi.edited, ko.translation), ("아주 좋습니다.", False, ""))
        self.assertIn('"translation": "아주 좋습니다."', (self.root / "transcript.json").read_text("utf-8"))

    def test_soniox_translation_pieces_follow_their_sentence(self):
        from app.asr import soniox_engine

        config.save({"translate": {"enabled": True}})
        eng = soniox_engine.SonioxEngine({}, key="k")
        sent = []

        class WS:
            def send(self, m):
                sent.append(m)

            def __iter__(self):
                tok = lambda text, s, e: {"text": text, "start_ms": s, "end_ms": e, "is_final": True,  # noqa: E731
                                          "translation_status": "original"}
                tr = lambda text: {"text": text, "is_final": True, "translation_status": "translation"}  # noqa: E731
                yield '{"tokens": [%s]}' % ",".join(__import__("json").dumps(t) for t in (
                    tok("Rất", 1000, 1300), tok(" tốt.", 1300, 1600), tr("아주"), tr(" 좋습니다."),
                    tok(" Ký", 2000, 2300), tok(" MOU.", 2300, 2800)))
                yield '{"tokens": [{"text": "양해각서 체결.", "is_final": true, "translation_status": "translation"}]}'

        with patch("websockets.sync.client.connect", return_value=WS()):
            eng._connect()
            eng._reader.join(2)
        self.assertIn('"target_language": "ko"', sent[0])
        self.assertEqual(eng.translation_for(1.0, 1.6), ("아주 좋습니다.", True))
        self.assertEqual(eng.translation_for(2.0, 2.8), ("양해각서 체결.", True))
        self.assertEqual(eng.translation_for(3.0, 4.0), ("", False))
        self.assertEqual([w.text for w in eng.step()], ["Rất", " tốt.", " Ký", " MOU."])   # 번역은 받아쓰기에 안 섞임
        config.save({"translate": {"enabled": True, "gemini_key": "g"}})
        sent.clear()
        with patch("websockets.sync.client.connect", return_value=WS()):
            eng._connect()
        self.assertNotIn("translation", sent[0])               # Gemini 키가 있으면 Soniox 번역은 안 씀

    def test_minutes_show_korean_first_with_original(self):
        segs = [{"start": 0, "end": 2, "speaker": "응우옌", "text": "Rất tốt.", "translation": "아주 좋습니다."},
                {"start": 3, "end": 4, "speaker": "김하늘", "text": "네."}]
        text = export.to_text(segs)
        self.assertIn("응우옌: 아주 좋습니다. (원문: Rất tốt.)", text)
        self.assertIn("김하늘: 네.", text)
        self.assertIn("아주 좋습니다. (원문: Rất tốt.)", export.to_srt(segs))


if __name__ == "__main__":
    unittest.main()
