// 맥에서 '컴퓨터 소리'(줌·구글 미트 상대방 목소리 등)를 받아 표준출력으로 내보내는 작은 도우미.
// 말결(app/audio/mac_sound.py)이 실행합니다. 출력: 48kHz 모노 float32 PCM(리틀 엔디언).
// 표준오류에 "READY" 가 나오면 받기 시작한 것입니다. 표준입력이 닫히면(말결이 꺼지면) 끝납니다.
// 종료 코드: 2 = 화면 및 시스템 오디오 녹음 권한 없음, 1 = 그 밖의 오류.
//
//   swiftc -O -o malgyeol-audio scripts/mac_audio.swift
import CoreMedia
import Foundation
import ScreenCaptureKit

let malgyeolBundleID = "com.github.worlyung.malgyeol"
let stdoutHandle = FileHandle.standardOutput
let stderrHandle = FileHandle.standardError

func say(_ text: String) {
    stderrHandle.write((text + "\n").data(using: .utf8)!)
}

func fail(_ text: String, _ code: Int32) -> Never {
    say(text)
    exit(code)
}

final class AudioOut: NSObject, SCStreamOutput, SCStreamDelegate {
    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sampleBuffer.isValid else { return }   // 화면 그림은 버립니다
        var list = AudioBufferList()
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: nil, bufferListOut: &list,
            bufferListSize: MemoryLayout<AudioBufferList>.size, blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: &block)
        guard status == noErr, let data = list.mBuffers.mData else { return }
        let bytes = Data(bytes: data, count: Int(list.mBuffers.mDataByteSize))
        do {
            try stdoutHandle.write(contentsOf: bytes)
        } catch {
            exit(0)          // 말결이 읽기를 멈췄습니다
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail("컴퓨터 소리 받기가 멈췄습니다: \(error.localizedDescription)", 1)
    }
}

if CommandLine.arguments.contains("--check") {
    print("ok")
    exit(0)
}
signal(SIGPIPE, SIG_IGN)

let output = AudioOut()
var running: SCStream?

Task {
    do {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = content.displays.first else { fail("화면을 찾지 못했습니다.", 1) }
        // 말결이 재생하는 소리(녹음 다시 듣기)는 받지 않습니다
        let mine = content.applications.filter { $0.bundleIdentifier == malgyeolBundleID }
        let filter = SCContentFilter(display: display, excludingApplications: mine, exceptingWindows: [])
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = 48000
        config.channelCount = 1
        config.width = 2                                         // 화면은 쓰지 않으므로 가장 작게
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        let stream = SCStream(filter: filter, configuration: config, delegate: output)
        try stream.addStreamOutput(output, type: .audio, sampleHandlerQueue: DispatchQueue(label: "audio"))
        try stream.addStreamOutput(output, type: .screen, sampleHandlerQueue: DispatchQueue(label: "screen"))
        try await stream.startCapture()
        running = stream
        say("READY")
    } catch {
        let code = (error as NSError).code
        // -3801: 사용자가 권한을 주지 않음
        fail("컴퓨터 소리를 받지 못했습니다(\(code)): \(error.localizedDescription)", code == -3801 ? 2 : 1)
    }
}

// 말결이 꺼지면 표준입력이 닫힙니다 → 함께 끝냅니다
Thread.detachNewThread {
    while FileHandle.standardInput.availableData.count > 0 {}
    exit(0)
}
dispatchMain()
