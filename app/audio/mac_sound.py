"""맥 '회의 소리': 컴퓨터 소리(줌·구글 미트 상대방) + 내 마이크를 섞어 받습니다.

컴퓨터 소리는 앱에 든 도우미(bin/malgyeol-audio, scripts/mac_audio.swift)가 ScreenCaptureKit 으로 받습니다.
마이크를 시계로 삼아, 마이크 한 덩어리마다 그만큼의 컴퓨터 소리를 더합니다.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from typing import Iterator

import numpy as np

from .. import paths
from .capture import TARGET_SR, AudioSource, AudioUnavailable, DeviceSource, _resample

log = logging.getLogger(__name__)

HELPER = paths.ROOT / "bin" / "malgyeol-audio"
HELPER_SR = 48000
MAX_LAG = TARGET_SR              # 컴퓨터 소리가 1초 넘게 쌓이면 오래된 것을 버려 마이크와 어긋나지 않게
NO_PERMISSION = ("컴퓨터 소리를 받으려면 권한이 필요합니다. 시스템 설정 → 개인정보 보호 및 보안 → "
                 "화면 및 시스템 오디오 녹음에서 말결을 켠 뒤, 말결을 완전히 닫았다가 다시 켜 주세요. "
                 "이미 켜져 있는데도 이 안내가 나오면(업데이트한 뒤) 목록에서 말결을 골라 '−'로 뺀 다음 다시 켜 주세요.")


class MacMeetingSource(AudioSource):
    def __init__(self, device_index: int | None = None) -> None:
        self.mic = DeviceSource(device_index=device_index, kind="microphone")
        self._proc: subprocess.Popen | None = None
        self._buf = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()

    def start(self) -> None:
        if not HELPER.exists():
            raise AudioUnavailable("컴퓨터 소리를 받는 부품이 없습니다. '마이크'나 '파일'을 골라 주세요.")
        self._proc = subprocess.Popen([str(HELPER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
        ready = threading.Event()
        errors: list[str] = []

        def watch_stderr() -> None:
            for raw in self._proc.stderr:
                line = raw.decode("utf-8", "replace").strip()
                if line == "READY":
                    ready.set()
                elif line:
                    errors.append(line)
                    log.warning("컴퓨터 소리 도우미: %s", line)

        threading.Thread(target=watch_stderr, name="mac-audio-err", daemon=True).start()
        deadline = time.monotonic() + 15
        while not ready.is_set() and self._proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if not ready.is_set():
            code = self._proc.poll()
            self._kill()
            if code == 2:
                raise AudioUnavailable(NO_PERMISSION)
            raise AudioUnavailable("컴퓨터 소리를 받지 못했습니다. " + (errors[-1] if errors else "응답 없음"))
        threading.Thread(target=self._read_helper, name="mac-audio", daemon=True).start()
        self.mic.start()

    def _read_helper(self) -> None:
        step = HELPER_SR // 10 * 4                    # 0.1초씩
        while self._proc and (raw := self._proc.stdout.read(step)):
            block = _resample(np.frombuffer(raw[: len(raw) // 4 * 4], dtype=np.float32), HELPER_SR)
            with self._lock:
                self._buf = np.concatenate([self._buf, block])[-MAX_LAG:]

    def chunks(self) -> Iterator[np.ndarray]:
        for mic in self.mic.chunks():
            with self._lock:
                take, self._buf = self._buf[: len(mic)], self._buf[len(mic):]
            mixed = mic.copy()
            mixed[: len(take)] += take
            yield np.clip(mixed, -1.0, 1.0, out=mixed)

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def stop(self) -> None:
        self.mic.stop()
        self._kill()
