"""말결아: 부르는 말 알아듣기, 찾는 곳별 검색, 인터넷은 기본 꺼짐, 키 보관, 답 카드 흐름."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import ask, config, paths, session


class AskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in (("DATA_DIR", self.root), ("SETTINGS_FILE", self.root / "settings.json"),
                            ("SECRETS_FILE", self.root / ".env"), ("SESSIONS_DIR", self.root / "sessions")):
            p = patch.object(paths, name, value)
            p.start()
            self.addCleanup(p.stop)
        config._cache = config._cache_stamp = None
        self.addCleanup(lambda: setattr(config, "_cache", None))
        self.addCleanup(ask.MATERIALS.clear)

    def test_wake_word(self):
        self.assertEqual(ask.find_wake("말결아, 그거 거기서 뭐라고 했지?"), "그거 거기서 뭐라고 했지?")
        self.assertEqual(ask.find_wake("말 결아 아까 예산"), "아까 예산")
        self.assertIsNone(ask.find_wake("말결 회의록에 남겨 주세요"))

    def test_each_place_is_searched(self):
        ask.MATERIALS.append(("안건.pdf", "1. 연수구 축제 예산 3억 원\n\n2. 기타"))
        past = self.root / "sessions" / "20261201-100000-abcd"
        past.mkdir(parents=True)
        (past / "meta.json").write_text(json.dumps({"title": "주간회의", "created": 1796000000}), "utf-8")
        (past / "transcript.json").write_text(json.dumps({"segments": [
            {"id": 3, "start": 65, "text": "축제 예산은 지난번에 줄었어요", "speaker": "김"}]}), "utf-8")
        vault = self.root / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        (vault / "사업.md").write_text("# 축제\n\n예산 집행 계획", "utf-8")
        (vault / ".obsidian" / "x.md").write_text("축제 예산", "utf-8")       # 설정 폴더는 건너뜀
        keys = ["축제", "예산"]
        hits = (ask.search_materials(keys) + ask.search_past(keys, "now")
                + ask.search_vault(keys, str(vault)))
        by = {h["origin"]: h for h in hits}
        self.assertEqual(by["material"]["label"], "안건.pdf")
        self.assertEqual((by["past"]["session_id"], by["past"]["seg_id"]), ("20261201-100000-abcd", 3))
        self.assertIn("주간회의", by["past"]["label"])
        self.assertEqual({h["label"] for h in hits if h["origin"] == "vault"}, {"사업.md"})
        self.assertEqual(ask.search_past(keys, "20261201-100000-abcd"), [])     # 지금 회의는 지난 회의에서 뺌

    def test_web_is_off_by_default_and_key_is_kept_secret(self):
        self.assertFalse(config.load()["ask"]["web"])
        config.save({"ask": {"web": True, "perplexity_key": "pplx-secret-9876"}})
        self.assertNotIn("pplx", (self.root / "settings.json").read_text("utf-8"))
        self.assertEqual(ask.perplexity_key(), "pplx-secret-9876")
        shown = config.public()["ask"]["perplexity_key"]
        self.assertTrue(shown.endswith("9876") and "secret" not in shown)

    def test_no_source_means_check_needed(self):
        out = ask.answer("예산 얼마?", [], None, {})
        self.assertEqual(out["status"], "unsure")
        hit = {"origin": "material", "score": 2, "text": "예산 3억 원", "label": "안건.pdf"}
        with patch.object(ask.summarize, "ask", return_value='{"answer": "3억 원입니다.", "used": [1]}'):
            out = ask.answer("예산 얼마?", [hit], None, {})
        self.assertEqual((out["status"], out["sources"][0]["label"]), ("ok", "안건.pdf"))
        with patch.object(ask.summarize, "ask", return_value='{"answer": "아마 3억", "used": []}'):
            self.assertEqual(ask.answer("예산 얼마?", [hit], None, {})["status"], "unsure")

    def _session(self):
        sess = session.Session.__new__(session.Session)
        sess.id, sess.store, sess._ask_wait = "s1", session.TranscriptStore(self.root), None
        return sess

    def test_card_is_sent_and_short_call_waits_for_next_sentence(self):
        sess, events = self._session(), []
        done = threading.Event()
        sess.on_event = lambda e: (events.append(e), e["card"]["status"] != "working" and done.set())
        call = session.Segment(id=1, start=10, end=11, text="말결아.")
        rest = session.Segment(id=2, start=12, end=14, text="아까 그 예산 얼마라고 했지?")
        for s in (call, rest):
            sess.store.add(s)
        with patch.object(ask, "run", return_value={"answer": "3억", "sources": [], "status": "unsure",
                                                    "question": "예산?"}) as run:
            sess._maybe_ask(call)
            self.assertEqual(events, [])                      # 아직 질문이 안 끝남
            sess._maybe_ask(rest)
            self.assertTrue(done.wait(5))
        asked, _ctx, _segs, skip, sid = run.call_args.args
        self.assertEqual((asked, skip, sid), ("아까 그 예산 얼마라고 했지?", {1, 2}, "s1"))
        self.assertEqual([e["card"]["status"] for e in events], ["working", "unsure"])
        self.assertEqual(events[-1]["card"]["id"], "s1-1")

    def test_materials_are_kept_with_the_meeting_and_found_later(self):
        ask.MATERIALS.append(("업무보고.pdf", "홍주 뮤지컬 서류는 12월 23일까지 제출"))
        past = self.root / "sessions" / "20261201-100000-abcd"
        ask.save_materials(past)
        (past / "meta.json").write_text(json.dumps({"title": "주간회의", "created": 1796000000}), "utf-8")
        ask.MATERIALS.clear()                                  # 앱을 껐다 켠 것처럼
        hits = ask.search_past(["홍주", "서류"], "now")
        self.assertEqual(hits[0]["origin"], "material")
        self.assertIn("업무보고.pdf", hits[0]["label"])
        self.assertIn("주간회의", hits[0]["label"])

    def test_chat_question_comes_back_as_a_card(self):
        from fastapi.testclient import TestClient
        from app.main import app, state

        events, done = [], threading.Event()

        def publish(e):
            events.append(e)
            if e["card"]["status"] != "working":
                done.set()
        with patch.object(state, "publish", publish), patch.object(state, "session", None), \
                patch.object(ask, "run", return_value={"answer": "3억", "sources": [], "status": "unsure"}) as run:
            client = TestClient(app)
            self.assertEqual(client.post("/api/ask", json={"question": "  "}).status_code, 400)
            r = client.post("/api/ask", json={"question": "지난 회의 예산 얼마였지?"})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(done.wait(5))
        self.assertEqual(run.call_args.args[0], "지난 회의 예산 얼마였지?")
        self.assertEqual([(e["card"]["status"], e["card"]["chat"]) for e in events], [("working", True), ("unsure", True)])

    def test_turned_off_does_nothing(self):
        config.save({"ask": {"enabled": False}})
        sess, events = self._session(), []
        sess.on_event = events.append
        sess._maybe_ask(session.Segment(id=1, start=0, end=1, text="말결아 예산 얼마였지?"))
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
