"""요약 지시문이 조치대장 칸을 담고, 워드·메신저가 못 그리는 표를 요구하지 않는지 확인합니다."""
import unittest

from app import export, summarize


class SummaryPromptTests(unittest.TestCase):
    def test_prompt_formats_and_has_action_ledger(self):
        text = summarize.PROMPT.format(transcript="김하늘 [00:00:05] 안내판은 금요일까지 제작합니다.")
        self.assertIn("## 할 일 (조치대장)", text)
        self.assertIn("확정(담당·기한이 말로 나옴) / 기한 미정 / 담당 미정", text)
        self.assertIn("표(|)는 쓰지 말고", text)
        self.assertIn("안내판은 금요일까지", text)

    def test_ledger_lines_survive_word_and_messenger(self):
        summary = ("## 할 일 (조치대장)\n"
                   "- [확정] 안내판 제작 — 담당: 김하늘 / 기한: 금요일 — 근거: 김하늘 [00:00:05] \"금요일까지\"\n")
        self.assertIn("• [확정] 안내판 제작", export.plain_summary(summary))
        self.assertTrue(export.summary_docx(summary, "시험").startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
