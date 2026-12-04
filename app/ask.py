"""말결아: 회의 중에 "말결아, …" 하고 부르면 질문을 알아듣고 자료를 찾아 출처와 함께 답합니다.

찾는 곳 (이 순서로 보여 줍니다)
1. 지금 회의에서 앞서 나온 말
2. 이 회의에 넣은 회의 자료 (PDF·MD)
3. 지난 회의 기록
4. 옵시디언 볼트 (설정에서 정한 폴더의 .md 만. 이 PC 안에서만 찾습니다)
5. 인터넷 (퍼플렉시티) — 기본은 꺼져 있습니다. 켜면 '정리한 질문'만 보냅니다.

찾아낸 구절과 질문은 답을 쓰는 AI(번역용 Gemini 키가 있으면 Gemini, 없으면 요약용 AI)에 보냅니다.
출처가 없는 답은 '확인 필요'로 표시합니다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

from . import config, paths, summarize, translate
from .export import hms

log = logging.getLogger(__name__)

WAKE = re.compile(r"말\s*결\s*[아야]\s*[,.!?~]*\s*")
WAIT_SEC = 10.0              # "말결아" 뒤가 짧으면 다음 문장까지 이만큼 기다려 붙입니다
MIN_QUESTION = 6             # 이보다 짧으면 질문이 아직 안 끝난 것으로 봅니다
CONTEXT_SEGMENTS = 20        # 질문 앞의 대화를 이만큼 함께 봅니다 (무엇을 묻는지 알아듣기 위해)
MAX_HITS = 8
PAST_SESSIONS = 80           # 지난 회의는 최근 것부터 이만큼만 훑습니다
VAULT_MAX_FILES = 30000
VAULT_MAX_BYTES = 400_000
PPLX_URL = "https://api.perplexity.ai/v1/responses"

ORIGIN_LABEL = {"meeting": "이 회의", "material": "회의 자료", "past": "지난 회의", "vault": "볼트", "web": "인터넷"}

# 회의 자료 원문 (main 의 /api/material 이 채우고 비웁니다): [(파일 이름, 글)]
MATERIALS: list[tuple[str, str]] = []

PLAN_SYSTEM = (
    "너는 회의 보조 비서 '말결'이다. 회의 중 누군가 '말결아'라고 부르며 물었다. "
    "앞의 대화를 보고 무엇을 묻는지 한 문장 질문으로 정리하고, 자료에서 찾을 검색어를 뽑아라. "
    "'그거', '아까 그 사람'처럼 가리키는 말은 앞 대화로 풀어서 쓴다. "
    'JSON 하나만 답한다: {"question": "...", "keywords": ["...", ...]}. '
    "검색어는 2~6개, 자료에 그대로 나올 만한 짧은 명사(사람 이름·사업명·숫자 등)로."
)
ANSWER_SYSTEM = (
    "너는 회의 보조 비서 '말결'이다. 받은 자료 구절만 근거로 질문에 짧게(2~4문장) 답한다. "
    "자료에 없는 내용은 지어내지 말고 '자료에서 찾지 못했습니다'라고 쓴다. "
    'JSON 하나만 답한다: {"answer": "...", "used": [근거로 쓴 구절 번호, ...]}.'
)


def find_wake(text: str) -> str | None:
    """'말결아'가 있으면 그 뒤의 말을 돌려줍니다 (없으면 None)."""
    m = WAKE.search(text or "")
    return text[m.end():].strip() if m else None


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _score(text: str, keys: list[str]) -> int:
    flat = _compact(text)
    return sum(1 for k in keys if k and k in flat)


def _chunks(text: str, size: int = 500) -> list[str]:
    """문단 단위로 자르되, 너무 긴 문단은 size 글자씩 나눕니다."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while para:
            out.append(para[:size])
            para = para[size:]
    return out


def _seg_line(s: dict) -> str:
    said = s.get("translation") or s.get("text") or ""
    return f"{s.get('speaker') or '화자 미상'}: {said}"


def search_meeting(segments: list[dict], keys: list[str], skip_ids: set[int]) -> list[dict]:
    hits = []
    for i, s in enumerate(segments):
        if s.get("id") in skip_ids:
            continue
        sc = _score(s.get("text", "") + " " + s.get("translation", ""), keys)
        if sc:
            near = segments[max(0, i - 1):i + 2]          # 앞뒤 한 문장씩 함께 (말이 끊겨 있을 때가 많음)
            hits.append({"origin": "meeting", "score": sc, "text": "\n".join(_seg_line(x) for x in near),
                         "label": f"이 회의 {hms(s.get('start', 0))}", "seg_id": s.get("id")})
    return hits


def search_materials(keys: list[str]) -> list[dict]:
    hits = []
    for name, text in list(MATERIALS):
        for chunk in _chunks(text):
            sc = _score(chunk, keys)
            if sc:
                hits.append({"origin": "material", "score": sc, "text": chunk, "label": name})
    return hits


def save_materials(session_dir: Path) -> None:
    """지금 넣어 둔 회의 자료를 그 회의 폴더에 함께 저장합니다 (다음 회의에서 '지난 자료'로 찾음)."""
    if MATERIALS:
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "materials.json").write_text(
            json.dumps([{"name": n, "text": t} for n, t in MATERIALS], ensure_ascii=False), "utf-8")


def search_past(keys: list[str], current_id: str) -> list[dict]:
    hits = []
    if not paths.SESSIONS_DIR.exists():
        return hits
    dirs = sorted((d for d in paths.SESSIONS_DIR.iterdir() if d.is_dir() and d.name != current_id), reverse=True)
    for d in dirs[:PAST_SESSIONS]:
        try:
            meta = json.loads((d / "meta.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        try:                                    # 녹취가 없어도 그 회의의 자료는 찾습니다
            segs = json.loads((d / "transcript.json").read_text("utf-8")).get("segments") or []
        except (OSError, ValueError):
            segs = []
        when = time.strftime("%Y-%m-%d", time.localtime(meta.get("created") or 0)) if meta.get("created") else ""
        title = meta.get("title") or "제목 없는 회의"
        for h in search_meeting(segs, keys, set()):
            seg = next((s for s in segs if s.get("id") == h["seg_id"]), {})
            h.update(origin="past", session_id=d.name, label=f"{title} ({when} {hms(seg.get('start', 0))})".replace("( ", "("))
            hits.append(h)
        try:
            mats = json.loads((d / "materials.json").read_text("utf-8"))
        except (OSError, ValueError):
            mats = []
        for m in mats:
            for chunk in _chunks(m.get("text") or ""):
                sc = _score(chunk, keys)
                if sc:
                    hits.append({"origin": "material", "score": sc, "text": chunk,
                                 "label": f"{title} ({when}) 자료 · {m.get('name') or ''}".replace("( ", "(")})
    return hits


def search_vault(keys: list[str], folder: str) -> list[dict]:
    hits = []
    root = Path(folder) if folder else None
    if not root or not root.is_dir():
        return hits
    for n, f in enumerate(root.rglob("*.md")):
        if n >= VAULT_MAX_FILES:
            break
        if any(p.startswith(".") for p in f.relative_to(root).parts):    # .obsidian·.trash 등은 건너뜀
            continue
        try:
            if f.stat().st_size > VAULT_MAX_BYTES:
                continue
            text = f.read_text("utf-8", errors="ignore")
        except OSError:
            continue
        name_score = _score(f.stem, keys)
        if not name_score and not _score(text, keys):
            continue
        for chunk in _chunks(text):
            sc = _score(chunk, keys)
            if sc:                                      # 파일 이름에도 검색어가 있으면 더 앞에
                hits.append({"origin": "vault", "score": sc + name_score, "text": chunk,
                             "label": str(f.relative_to(root)).replace("\\", "/"), "path": str(f)})
    return hits


def warm(acfg: dict) -> None:
    """회의를 시작할 때 볼트를 한 번 훑어 둡니다. 처음 물을 때 디스크를 읽느라 40초 걸리던 것이 4초로 줄어듭니다(실측)."""
    if acfg.get("enabled", True) and acfg.get("vault_dir"):
        threading.Thread(target=search_vault, args=([], acfg["vault_dir"]), name="ask-warm", daemon=True).start()


def pick(hits: list[dict], limit: int = MAX_HITS) -> list[dict]:
    """점수 높은 순. 같은 곳에서만 다 채우지 않게 한 곳당 3개까지."""
    out, per, seen = [], {}, set()
    for h in sorted(hits, key=lambda h: -h["score"]):
        if per.get(h["origin"], 0) >= 3 or h["text"] in seen:
            continue
        per[h["origin"]] = per.get(h["origin"], 0) + 1
        seen.add(h["text"])
        out.append(h)
        if len(out) >= limit:
            break
    return out


def perplexity_key() -> str:
    return config._read_api_key(config.PERPLEXITY_KEY) or ""


def search_web(question: str, key: str, timeout: float = 30) -> dict:
    """퍼플렉시티 검색. 회의 녹취는 보내지 않고 정리한 질문 한 줄만 보냅니다."""
    body = {"preset": "fast-search", "input": question + "\n한국어로 3문장 이내로 답하라.", "max_output_tokens": 500}
    req = urllib.request.Request(PPLX_URL, json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    return parse_web(data)


def parse_web(data: dict) -> dict:
    text, sources = "", []
    for o in data.get("output") or []:
        if o.get("type") == "search_results":
            for r in o.get("results") or []:
                if r.get("url") and len(sources) < 5:
                    sources.append({"origin": "web", "label": r.get("title") or r["url"], "url": r["url"]})
        elif o.get("type") == "message":
            text += "".join(c.get("text", "") for c in o.get("content") or [] if c.get("type") == "output_text")
    return {"text": re.sub(r"\[\d+\]", "", text).strip(), "sources": sources}


def _llm_cfg() -> dict:
    gk = translate.key()
    if gk:
        return {"provider": "gemini", "api_key": gk, "model": translate.MODEL}
    return config.load()["summary"]


def _json(answer: str) -> dict:
    m = re.search(r"\{.*\}", answer or "", re.S)
    return json.loads(m.group(0)) if m else {}


def plan(context: str, asked: str, llm: dict) -> tuple[str, list[str]]:
    prompt = f"[앞의 대화]\n{context}\n\n[말결아 뒤에 한 말]\n{asked}"
    data = _json(summarize.ask(prompt, llm, system=PLAN_SYSTEM, max_tokens=300, timeout=30))
    question = str(data.get("question") or asked).strip()
    keys = [_compact(str(k)) for k in data.get("keywords") or [] if len(_compact(str(k))) >= 2]
    return question, keys[:6] or [k for k in map(_compact, asked.split()) if len(k) >= 2][:6]


def answer(question: str, hits: list[dict], web: dict | None, llm: dict) -> dict:
    """{answer, sources, status}. status: ok(출처 있음) | unsure(출처 없음 → 확인 필요)"""
    blocks = [f"[{i}] ({ORIGIN_LABEL[h['origin']]} · {h['label']})\n{h['text']}" for i, h in enumerate(hits, 1)]
    if web and web.get("text"):
        blocks.append(f"[{len(hits) + 1}] (인터넷 검색 요약)\n{web['text']}")
    if not blocks:
        return {"answer": "회의·자료·볼트에서 관련 내용을 찾지 못했습니다.", "sources": [], "status": "unsure"}
    prompt = f"[질문]\n{question}\n\n[자료]\n" + "\n\n".join(blocks)
    data = _json(summarize.ask(prompt, llm, system=ANSWER_SYSTEM, max_tokens=500, timeout=45))
    used = {int(n) for n in data.get("used") or [] if str(n).isdigit()}
    sources = [{k: v for k, v in h.items() if k not in ("score", "text")} | {"quote": h["text"][:160]}
               for i, h in enumerate(hits, 1) if i in used]
    if web and len(hits) + 1 in used:
        sources += web["sources"]
    text = str(data.get("answer") or "").strip() or "답을 만들지 못했습니다."
    return {"answer": text, "sources": sources, "status": "ok" if sources else "unsure"}


def run(asked: str, context: str, segments: list[dict], skip_ids: set[int], session_id: str) -> dict:
    """질문 하나를 처리해 카드 내용을 돌려줍니다."""
    cfg = config.load()
    acfg = cfg.get("ask") or {}
    llm = _llm_cfg()
    if not summarize.available(llm):
        raise summarize.SummaryError("답을 쓸 AI가 연결되어 있지 않습니다. 설정에서 AI 연결을 확인하세요.")
    question, keys = plan(context, asked, llm)
    hits = (search_meeting(segments, keys, skip_ids) + search_materials(keys)
            + search_past(keys, session_id) + search_vault(keys, acfg.get("vault_dir") or ""))
    web = None
    pk = perplexity_key()
    if acfg.get("web") and pk:
        try:
            web = search_web(question, pk)
        except Exception:  # noqa: BLE001 - 인터넷이 안 돼도 로컬 답은 냅니다
            web = None
    out = answer(question, pick(hits), web, llm)
    out["question"] = question
    return out


def start(card: dict, asked: str, segments: list[dict], skip_ids: set[int], session_id: str, emit) -> None:
    """카드를 '찾는 중'으로 먼저 보내고, 따로 돌려 답을 채워 다시 보냅니다. (말로 부를 때·채팅으로 물을 때 공용)"""
    card.update(asked=asked, status="working")
    emit(dict(card))
    upto = card.get("seg_id")
    lines = [f"{s.get('speaker')}: {s.get('text')}" for s in segments if upto is None or s.get("id", 0) <= upto]
    context = "\n".join(lines[-CONTEXT_SEGMENTS:])

    def go() -> None:
        try:
            card.update(run(asked, context, segments, skip_ids, session_id))
        except Exception as exc:  # noqa: BLE001
            log.warning("말결아 실패: %s", exc)
            card.update(status="error", answer=f"찾지 못했습니다: {summarize.friendly_error(exc)}", sources=[])
        emit(dict(card))

    threading.Thread(target=go, name="ask", daemon=True).start()


def _selftest() -> None:
    assert find_wake("말결아 그거 뭐였지") == "그거 뭐였지"
    assert find_wake("자, 말 결아, 아까 예산") == "아까 예산"
    assert find_wake("말결 회의록") is None
    hits = search_meeting([{"id": 1, "start": 5, "text": "축제 예산은 3억", "speaker": "김"},
                           {"id": 2, "start": 9, "text": "말결아 예산 얼마", "speaker": "박"}], ["예산"], {2})
    assert len(hits) == 1 and hits[0]["seg_id"] == 1
    w = parse_web({"output": [{"type": "search_results", "results": [{"title": "t", "url": "https://x"}]},
                              {"type": "message", "content": [{"type": "output_text", "text": "답[1]"}]}]})
    assert w == {"text": "답", "sources": [{"origin": "web", "label": "t", "url": "https://x"}]}


if __name__ == "__main__":
    _selftest()
    print("ok")
