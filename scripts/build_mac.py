"""맥(애플 칩)용 말결.app 과 설치 파일(.dmg) 만들기. 애플 칩 맥에서만 실행됩니다.

    uv venv --managed-python --python 3.13 venv      # Homebrew 파이썬은 만든 맥의 macOS 버전에서만 켜져서 쓰면 안 됩니다
    uv pip install -r requirements.txt pyinstaller pillow
    python -m scripts.download_models --aux
    python -m scripts.build_mac              # → 배포/Malgyeol-<버전>-Mac.dmg

애플 개발자 인증은 하지 않고 임시 서명만 합니다. 받는 사람은 처음 한 번 보안 설정에서 열기를 허용해야 합니다.
"""
from __future__ import annotations

import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import paths, version  # noqa: E402

ROOT = paths.ROOT
OUT = ROOT / "배포"
WORK = OUT / "_맥빌드"
NAME = "말결"
EXE = "Malgyeol"
BUNDLE_ID = "com.github.worlyung.malgyeol"
MIN_MACOS = "14.0"          # numpy·onnxruntime 의 애플 칩용 파일이 요구하는 버전


def run(*args: str, **kw) -> None:
    print("+", " ".join(map(str, args)), flush=True)
    subprocess.run([str(a) for a in args], check=True, **kw)


def build_app() -> Path:
    models = [paths.FACE_DETECT_MODEL, paths.FACE_RECOG_MODEL, paths.SPEAKER_EMBED_MODEL]
    missing = [m.name for m in models if not m.exists()]
    if missing:
        raise SystemExit(f"모델이 없습니다: {missing} (python -m scripts.download_models --aux)")
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
            "--target-architecture", "arm64", "--name", EXE, "--osx-bundle-identifier", BUNDLE_ID,
            "--icon", ROOT / "assets" / "icon.png", "--paths", ROOT,
            "--distpath", WORK / "dist", "--workpath", WORK / "build", "--specpath", WORK,
            "--add-data", f"{ROOT / 'web'}:web", "--add-data", f"{ROOT / 'assets'}:assets",
            "--add-data", f"{ROOT / 'LICENSE'}:.",
            "--collect-submodules", "app", "--collect-submodules", "uvicorn",
            "--collect-data", "faster_whisper", "--collect-data", "docx", "--collect-all", "sherpa_onnx",
            "--hidden-import", "webview.platforms.cocoa"]
    for m in models:                 # 사용자 폴더(data)는 통째로 넣지 않고 모델 파일만 골라 넣습니다
        args += ["--add-data", f"{m}:models"]
    run(*args, ROOT / "scripts" / "mac_main.py", cwd=ROOT)

    app = WORK / "dist" / f"{NAME}.app"
    shutil.rmtree(app, ignore_errors=True)
    (WORK / "dist" / f"{EXE}.app").rename(app)
    info = app / "Contents" / "Info.plist"
    data = plistlib.loads(info.read_bytes())
    data.update({
        "CFBundleName": NAME,
        "CFBundleDisplayName": NAME,
        "CFBundleShortVersionString": version.VERSION,
        "CFBundleVersion": version.VERSION,
        "LSMinimumSystemVersion": MIN_MACOS,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "회의 내용을 받아쓰고 녹음하려면 마이크가 필요합니다.",
        "NSDesktopFolderUsageDescription": "회의가 끝나면 회의록을 바탕화면에 저장합니다.",
        "NSDocumentsFolderUsageDescription": "공유할 회의록을 문서 폴더에 저장합니다.",
        # 앱 창이 같은 컴퓨터의 http 서버(127.0.0.1)만 열 수 있게 합니다
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    })
    info.write_bytes(plistlib.dumps(data))
    run("codesign", "--force", "--deep", "--sign", "-", app)      # Info.plist 를 바꿨으므로 다시 서명
    run("codesign", "--verify", "--deep", "--strict", app)
    return app


def check_min_macos(app: Path) -> None:
    """부품 하나라도 MIN_MACOS 보다 새 macOS 를 요구하면 멈춥니다."""
    files = [f for f in app.rglob("*") if f.is_file() and not f.is_symlink()
             and (f.suffix in {".so", ".dylib"} or os.access(f, os.X_OK))]
    too_new, checked = [], 0
    for f in files:
        out = subprocess.run(["otool", "-l", str(f)], capture_output=True, text=True, errors="replace").stdout
        if m := re.search(r"\bminos (\S+)|LC_VERSION_MIN_MACOSX\n\s*cmdsize \d+\n\s*version (\S+)", out):
            checked += 1
            need = m.group(1) or m.group(2)
            if version.parse(need) > version.parse(MIN_MACOS):
                too_new.append(f"{need} {f.relative_to(app)}")
    if not checked or too_new:
        raise SystemExit(f"macOS {MIN_MACOS} 에서 켜지지 않는 부품 {len(too_new)}개 (확인 {checked}개): {too_new[:5]}")
    print(f"최소 macOS 확인: 부품 {checked}개 모두 {MIN_MACOS} 이하")


def check_app(app: Path) -> None:
    """개인 자료가 들어가지 않았는지, 앱에 든 부품이 모두 작동하는지 확인합니다."""
    banned = {".env", "credentials.json", "token.json", "settings.json", "members.json", "glossary.json"}
    found = [str(f.relative_to(app)) for f in app.rglob("*") if f.name in banned or f.suffix == ".npy"]
    if found:
        raise SystemExit(f"앱에 들어가면 안 되는 파일: {found}")
    with tempfile.TemporaryDirectory() as tmp:
        run(app / "Contents" / "MacOS" / EXE, "--selftest", env={**os.environ, "LT_DATA_DIR": tmp}, timeout=300)


def build_dmg(app: Path) -> Path:
    dmg = OUT / f"Malgyeol-{version.VERSION}-Mac.dmg"
    stage = WORK / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    run("ditto", app, stage / app.name)
    (stage / "Applications").symlink_to("/Applications")
    run("hdiutil", "create", "-volname", NAME, "-srcfolder", stage, "-ov", "-format", "UDZO", dmg)
    return dmg


def main() -> int:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("애플 칩 맥에서만 만들 수 있습니다.")
    app = build_app()
    check_min_macos(app)
    check_app(app)
    dmg = build_dmg(app)
    print(f"완료: {dmg} ({dmg.stat().st_size / 1e6:.0f}MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
