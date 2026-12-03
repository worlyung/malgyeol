"""외국어 문장을 한국어로 옮겨 자막·회의록에 함께 보여줍니다.

받아쓰기는 Soniox 가 그대로 합니다(한국어 힌트만 줘도 베트남어·영어를 알아들음, 26-12-03 실측).
- 기본: Soniox 자체 번역 (키 하나로 끝. 같은 연결에서 바로 옴)
- Gemini 키를 넣으면: 한국어가 아닌 문장만 글로 Gemini 에 보냅니다. 한 문장에 약 0.6초.
  Soniox 는 '양해각서'를 '회의록'으로 옮기는 등 뜻이 바뀐 적이 있어, 키가 있으면 Gemini 가 낫습니다(실측).
"""
from __future__ import annotations

import re

from . import config, summarize

MODEL = "gemini-3.1-flash-lite"
SYSTEM = ("너는 회의 자막 번역기다. 받은 외국어 문장을 자연스러운 한국어로만 옮겨라. "
          "설명·따옴표·원문 없이 번역문만 쓴다. 숫자·날짜·금액·고유명사는 정확히 옮긴다.")
_HANGUL = re.compile(r"[가-힣]")
_LETTER = re.compile(r"[^\W\d_]")


def is_foreign(text: str) -> bool:
    # shortcut: 한글이 한 자도 없고 글자가 있으면 외국어로 봅니다. 한국어와 외국어가 한 문장에 섞이면 옮기지 않습니다.
    return not _HANGUL.search(text) and bool(_LETTER.search(text))


def key() -> str:
    """번역용 Gemini 키. 따로 넣은 키가 없으면 요약을 Gemini 로 쓰는 경우 그 키를 씁니다."""
    own = config.gemini_key()
    if own:
        return own
    su = config.load()["summary"]
    return su.get("api_key", "") if su.get("provider") == "gemini" else ""


def mode(cfg: dict) -> str:
    """'gemini' | 'soniox' | '' (끔). Soniox 번역은 받아쓰기 엔진이 Soniox 일 때만 붙습니다."""
    if not (cfg.get("translate") or {}).get("enabled"):
        return ""
    return "gemini" if key() else "soniox"


def to_korean(text: str) -> str:
    return summarize.ask(text, {"provider": "gemini", "api_key": key(), "model": MODEL},
                         system=SYSTEM, max_tokens=400, timeout=15).strip()
