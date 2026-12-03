"""맥 앱(말결.app)이 켜질 때 실행되는 파일.

    말결.app/Contents/MacOS/말결 --selftest    # 창 없이 앱에 든 부품이 모두 있는지 점검
"""
from __future__ import annotations

import sys


def selftest() -> int:
    import threading

    import httpx
    import numpy as np
    import sounddevice  # noqa: F401 - 마이크 부품
    import webview.platforms.cocoa  # noqa: F401 - 맥 창 부품

    from app import export, gui, paths, version
    from app.asr.soniox_engine import SonioxEngine  # noqa: F401
    from app.asr.vad import StreamingVAD
    from app.speakers import voice

    assert paths.MAC_APP and not paths.DATA_DIR.is_relative_to(paths.ROOT), paths.DATA_DIR
    for model in (paths.FACE_DETECT_MODEL, paths.FACE_RECOG_MODEL, paths.SPEAKER_EMBED_MODEL):
        assert model.exists(), model
    assert StreamingVAD()._model is not None, "말소리 감지 모델 없음"  # noqa: SLF001
    assert voice.get_embedder() is not None, f"목소리 구분 부품 없음: {voice.embedder_error()}"
    import cv2

    cv2.FaceDetectorYN.create(paths.ascii_safe(paths.FACE_DETECT_MODEL), "", (320, 320))
    assert export.summary_docx("# 점검\n내용", "점검")[:2] == b"PK"
    assert np.zeros(1).size == 1

    port = gui.free_port(0)
    threading.Thread(target=gui.serve, args=(port,), daemon=True).start()
    assert gui.wait_until_ready(port), "서버가 켜지지 않음"
    base = f"http://127.0.0.1:{port}"
    for path in ("/", "/static/app.js", "/api/state", "/api/devices"):
        httpx.get(base + path, timeout=30, trust_env=False).raise_for_status()
    cfg = httpx.get(base + "/api/settings", timeout=60, trust_env=False).json()
    assert cfg["platform"] == "darwin" and cfg["audio"]["source"] == "loopback", cfg["audio"]
    import subprocess

    from app.audio import mac_sound

    out = subprocess.run([str(mac_sound.HELPER), "--check"], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == "ok", ("컴퓨터 소리 도우미", out)
    r = httpx.post(base + "/api/whisper/install", timeout=30, trust_env=False)
    assert r.status_code == 400, r.status_code
    print(f"SELFTEST OK {version.VERSION}", flush=True)
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        import os
        import traceback

        try:
            code = selftest()
        except BaseException:  # noqa: BLE001
            traceback.print_exc()
            code = 1
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)          # 서버 스레드를 기다리지 않습니다
    from app.gui import main

    raise SystemExit(main())
