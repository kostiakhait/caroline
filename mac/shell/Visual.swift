// Visual Mode (VisualModeManager.cs, VisualModeWindow.xaml.cs): the talking-head renderer runs as the XcfaBridge child
// process (vendor/XcfaRenderer/Bridge) and its clips, HEVC with an alpha channel, play in a borderless transparent window
// beside the chat. Model downloads: Native/VisualModelDownloader.cs.
import AppKit
import AVFoundation
import CryptoKit

private final class Clip {
    let id: String
    let audio: Data
    let audioURL: URL
    let outURL: URL
    var done = false
    var ok = false
    var waiting: [() -> Void] = []
    init(id: String, audio: Data, folder: URL) {
        self.id = id
        self.audio = audio
        let name = id.filter { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
        audioURL = folder.appendingPathComponent("\(name).mp3")
        outURL = folder.appendingPathComponent("\(name).mov")
    }
}

@MainActor
final class VisualMode {
    private var process: Process?
    private var input: FileHandle?
    private var ready = false
    private var rest: String?
    private var clips: [String: Clip] = [:]
    private var ahead: [String] = []
    private var activeRequest: String?
    private var persistent = false
    private var window: VisualWindow?
    private var generation = 0
    private var finishPlaying: ((Bool, Bool) -> Void)?
    private let folder: URL = {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("CarolineVisualMode")
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }()
    private let bridge = Paths.root.appendingPathComponent("runtime/xcfa/XcfaBridge")

    func configure(_ modelPath: String?) {
        guard let modelPath, !modelPath.isEmpty else { return }
        guard FileManager.default.isExecutableFile(atPath: bridge.path) else {
            Log.write("visual mode: the renderer is not at \(bridge.path)")
            return
        }
        if process?.isRunning != true { startBridge() }
        ready = false
        send(["cmd": "configure", "modelPath": modelPath, "ffmpeg": Paths.ffmpeg.path, "height": 480])
        Log.write("visual mode: warming \(modelPath)")
    }

    private func startBridge() {
        let process = Process()
        process.executableURL = bridge
        let stdin = Pipe(), stdout = Pipe(), stderr = Pipe()
        process.standardInput = stdin
        process.standardOutput = stdout
        process.standardError = stderr
        stderr.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil } else { Log.write(String(decoding: data, as: UTF8.self)) }
        }
        var partial = Data()
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil; return }
            partial.append(chunk)
            while let newline = partial.firstIndex(of: 10) {
                let line = Data(partial[partial.startIndex..<newline])
                partial = Data(partial[partial.index(after: newline)...])
                if let event = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] {
                    DispatchQueue.main.async { MainActor.assumeIsolated { self?.on(event) } }
                }
            }
        }
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.bridgeGone() } }
        }
        do { try process.run() } catch {
            Log.write("visual mode: the renderer did not start: \(error)")
            return
        }
        self.process = process
        input = stdin.fileHandleForWriting
        _ = fcntl(stdin.fileHandleForWriting.fileDescriptor, F_SETFD, FD_CLOEXEC)
    }

    private func bridgeGone() {
        Log.write("visual mode: the renderer exited")
        ready = false
        process = nil
        input = nil
        for clip in clips.values where !clip.done { complete(clip, ok: false) }
    }

    private func send(_ command: [String: Any]) {
        guard let input, let data = try? JSONSerialization.data(withJSONObject: command) else { return }
        try? input.write(contentsOf: data + Data("\n".utf8))
    }

    private func on(_ event: [String: Any]) {
        switch event["event"] as? String {
        case "ready":
            rest = event["rest"] as? String
            ready = true
            Log.write("visual mode: model warm in \(event["prepMs"] ?? 0) ms")
        case "rendered":
            if let id = event["id"] as? String, let clip = clips[id] {
                if let error = event["error"] as? String { Log.write("visual mode: clip \(id) failed: \(error)") }
                complete(clip, ok: event["ok"] as? Bool ?? false)
            }
        case "error":
            Log.write("visual mode: \(event["message"] ?? "")")
        default:
            break
        }
    }

    private func complete(_ clip: Clip, ok: Bool) {
        clip.done = true
        clip.ok = ok
        let waiting = clip.waiting
        clip.waiting = []
        waiting.forEach { $0() }
    }

    private func render(_ id: String, _ audio: Data) -> Clip? {
        guard ready else { return nil }
        if let clip = clips[id] {
            if clip.audio == audio { return clip }
            discard(clip)
        }
        let clip = Clip(id: id, audio: audio, folder: folder)
        guard (try? audio.write(to: clip.audioURL)) != nil else { return nil }
        clips[id] = clip
        send(["cmd": "render", "id": id, "audio": clip.audioURL.path, "out": clip.outURL.path])
        return clip
    }

    private func discard(_ clip: Clip) {
        clips[clip.id] = nil
        ahead.removeAll { $0 == clip.id }
        if !clip.done { send(["cmd": "cancel", "id": clip.id]) }
        try? FileManager.default.removeItem(at: clip.audioURL)
        try? FileManager.default.removeItem(at: clip.outURL)
        // Whoever waits for this clip is told it will not come.
        let waiting = clip.waiting
        clip.waiting = []
        waiting.forEach { $0() }
    }

    func start(_ id: String) { activeRequest = id }

    func prepare(_ id: String, _ audio: Data) {
        while ahead.count >= 2 {
            if let stale = clips[ahead[0]] { discard(stale) } else { ahead.removeFirst() }
        }
        if render(id, audio) != nil && !ahead.contains(id) { ahead.append(id) }
    }

    func play(_ id: String, _ audio: Data, moreToCome: Bool, dialogue: Bool, persistent: Bool, beside: NSRect,
              done: @escaping (Bool, Bool) -> Void) {
        if persistent { self.persistent = true }
        if activeRequest != id { return done(true, false) }   // no longer wanted: nothing to fall back to
        guard let clip = render(id, audio) else { return done(false, false) }
        ahead.removeAll { $0 == id }
        let show = { [weak self] in
            guard let self else { return }
            if self.activeRequest != id { self.discard(clip); return done(true, false) }
            guard clip.ok, FileManager.default.fileExists(atPath: clip.outURL.path) else { self.discard(clip); return done(false, false) }
            let window = self.window ?? VisualWindow()
            self.window = window
            window.onStopButton = { [weak self] in self?.stopButton() }
            self.generation += 1
            let generation = self.generation
            self.finishPlaying = { [weak self] played, stopped in
                guard let self else { return }
                self.finishPlaying = nil
                self.discard(clip)
                if self.persistent || ((dialogue || moreToCome) && !stopped && played) {
                    window.showRest(self.rest)
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + (stopped || !played ? 0 : 1)) {
                        MainActor.assumeIsolated { if generation == self.generation { self.closeWindow() } }
                    }
                }
                done(played, stopped)
            }
            window.play(clip.outURL, beside: beside) { [weak self] ok in self?.finishPlaying?(ok, false) }
        }
        if clip.done { show() } else { clip.waiting.append(show) }
    }

    /// The Stop button on the talking-head window itself.
    private func stopButton() {
        if let finish = finishPlaying {
            window?.stopPlayback()
            finish(true, true)
        } else if !persistent {
            closeWindow()
        }
    }

    func stop(_ id: String) {
        if activeRequest == id { dismiss() }
    }

    func dismiss() {
        activeRequest = nil
        window?.stopPlayback()
        finishPlaying?(true, true)
        if !persistent { closeWindow() }
    }

    func cancel(_ id: String) {
        if activeRequest == id { dismiss() }
        if let clip = clips[id] { discard(clip) }
    }

    private func closeWindow() {
        window?.close()
        window = nil
    }

    func shutdown() {
        closeWindow()
        send(["cmd": "quit"])
        process?.terminate()
    }
}

private final class StopOverlay: NSView {
    let button = NSButton(title: "Stop", target: nil, action: nil)
    override init(frame: NSRect) {
        super.init(frame: frame)
        button.bezelStyle = .rounded
        button.frame = NSRect(x: frame.width - 70, y: frame.height - 34, width: 64, height: 28)
        button.isHidden = true
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self))
    }
    required init?(coder: NSCoder) { fatalError() }
    override func mouseEntered(with event: NSEvent) { button.isHidden = false }
    override func mouseExited(with event: NSEvent) { button.isHidden = true }
}

@MainActor
final class VisualWindow: NSObject {
    private static let size = NSSize(width: 320, height: 480)
    private let window: NSPanel
    private let video = AVPlayerLayer()
    private let restLayer = CALayer()
    private let player = AVPlayer()
    private var ended: NSObjectProtocol?
    private var failed: NSObjectProtocol?
    var onStopButton: (() -> Void)?

    override init() {
        window = NSPanel(contentRect: NSRect(origin: .zero, size: Self.size), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.level = .floating
        window.isReleasedWhenClosed = false
        window.hidesOnDeactivate = false
        window.isMovableByWindowBackground = true
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let view = StopOverlay(frame: NSRect(origin: .zero, size: Self.size))
        view.wantsLayer = true
        for layer in [restLayer, video] {
            layer.frame = view.bounds
            view.layer?.addSublayer(layer)
        }
        restLayer.contentsGravity = .resizeAspect
        video.videoGravity = .resizeAspect
        video.pixelBufferAttributes = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]   // keeps the alpha
        video.player = player
        view.button.target = self
        view.button.action = #selector(stopClicked)
        view.addSubview(view.button)
        window.contentView = view
    }

    @objc private func stopClicked() { onStopButton?() }

    /// Beside the chat window, never over it: left of it when there is room, else right, else the bottom right corner.
    private func place(beside chat: NSRect) {
        let area = (NSScreen.screens.first { $0.frame.intersects(chat) } ?? NSScreen.main)?.visibleFrame ?? chat
        let size = Self.size, gap: CGFloat = 12
        var x = area.maxX - size.width - 24
        if chat.minX - gap - size.width >= area.minX { x = chat.minX - gap - size.width }
        else if chat.maxX + gap + size.width <= area.maxX { x = chat.maxX + gap }
        window.setFrameOrigin(NSPoint(x: x, y: min(max(chat.minY, area.minY), area.maxY - size.height)))
    }

    func play(_ url: URL, beside chat: NSRect, finished: @escaping (Bool) -> Void) {
        clearObservers()
        if !window.isVisible { place(beside: chat) }
        let item = AVPlayerItem(url: url)
        let report = { [weak self] (ok: Bool) in
            self?.clearObservers()
            finished(ok)
        }
        ended = NotificationCenter.default.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main) { _ in
            MainActor.assumeIsolated { report(true) }
        }
        failed = NotificationCenter.default.addObserver(forName: .AVPlayerItemFailedToPlayToEndTime, object: item, queue: .main) { _ in
            MainActor.assumeIsolated { report(false) }
        }
        player.replaceCurrentItem(with: item)
        video.isHidden = false
        restLayer.isHidden = true
        window.orderFrontRegardless()
        player.play()
        Task { @MainActor [weak self] in
            // A file that cannot be played posts no notification: its status says so.
            for _ in 0..<50 where item.status == .unknown { try? await Task.sleep(nanoseconds: 100_000_000) }
            if item.status != .readyToPlay, self?.player.currentItem === item, self?.ended != nil {
                Log.write("visual mode: cannot play \(url.lastPathComponent): \(item.error?.localizedDescription ?? "not ready")")
                report(false)
            }
        }
    }

    func showRest(_ png: String?) {
        guard let png, let image = NSImage(contentsOfFile: png) else { return }
        restLayer.contents = image
        restLayer.isHidden = false
        video.isHidden = true
    }

    func stopPlayback() {
        clearObservers()
        player.pause()
    }

    private func clearObservers() {
        for observer in [ended, failed].compactMap({ $0 }) { NotificationCenter.default.removeObserver(observer) }
        ended = nil
        failed = nil
    }

    func close() {
        stopPlayback()
        player.replaceCurrentItem(with: nil)
        window.orderOut(nil)
    }
}

enum ModelDownloader {
    struct Failure: LocalizedError {
        let text: String
        var errorDescription: String? { text }
    }

    static func download(name: String, url: String, shaUrl: String, progress: @escaping @Sendable (Int) -> Void) async throws {
        guard let source = URL(string: url), source.scheme == "https", !name.contains("/"), !name.contains("..") else {
            throw Failure(text: "bad model reference")
        }
        var expected: String?
        if let (status, data) = try? await Http.request(shaUrl), status == 200 {
            let head = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines).prefix(64).lowercased()
            if head.count == 64 && head.allSatisfy(\.isHexDigit) { expected = head }
        }
        try FileManager.default.createDirectory(at: Paths.models, withIntermediateDirectories: true)
        let destination = Paths.models.appendingPathComponent("\(name).xcfa")
        let partial = destination.appendingPathExtension("downloading")
        for attempt in 1...5 {
            do {
                try await once(source, partial, progress)
                if let expected, try sha256(partial) != expected {
                    try? FileManager.default.removeItem(at: partial)
                    throw Failure(text: "hash mismatch")
                }
                try? FileManager.default.removeItem(at: destination)
                try FileManager.default.moveItem(at: partial, to: destination)
                return
            } catch {
                Log.write("model download attempt \(attempt)/5 failed: \(error)")
                if attempt == 5 { throw error }
                try await Task.sleep(nanoseconds: UInt64(min(15, 1 << attempt)) * 1_000_000_000)
            }
        }
    }

    private static func once(_ url: URL, _ partial: URL, _ progress: @escaping @Sendable (Int) -> Void) async throws {
        let have = (try? partial.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0
        var request = URLRequest(url: url, timeoutInterval: 30)   // 30 s without data is a stall
        if have > 0 { request.setValue("bytes=\(have)-", forHTTPHeaderField: "Range") }
        let sink = Sink(partial: partial, have: have, progress: progress)
        let session = URLSession(configuration: .ephemeral, delegate: sink, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            sink.continuation = continuation
            session.dataTask(with: request).resume()
        }
        progress(100)
    }

    /// Writes the data as it arrives, in the chunks the network gives; its callbacks come one at a time.
    private final class Sink: NSObject, URLSessionDataDelegate, @unchecked Sendable {
        var continuation: CheckedContinuation<Void, Error>?
        private let partial: URL
        private var written: Int
        private var total = 0
        private var handle: FileHandle?
        private var problem: Error?
        private let progress: @Sendable (Int) -> Void

        init(partial: URL, have: Int, progress: @escaping @Sendable (Int) -> Void) {
            self.partial = partial
            self.written = have
            self.progress = progress
        }

        func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            do {
                guard status == 200 || status == 206 else { throw Failure(text: "HTTP \(status)") }
                if status == 200 { written = 0 }
                if written == 0 { FileManager.default.createFile(atPath: partial.path, contents: nil) }
                handle = try FileHandle(forWritingTo: partial)
                try handle?.seekToEnd()
                total = response.expectedContentLength > 0 ? Int(response.expectedContentLength) + written : 0
                completionHandler(.allow)
            } catch {
                problem = error
                completionHandler(.cancel)
            }
        }

        func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
            do {
                try handle?.write(contentsOf: data)
                written += data.count
                if total > 0 { progress(min(100, written * 100 / total)) }
            } catch {
                problem = error
                dataTask.cancel()
            }
        }

        func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
            try? handle?.close()
            if let failure = problem ?? error {
                continuation?.resume(throwing: failure)
            } else if total > 0 && written < total {
                continuation?.resume(throwing: Failure(text: "connection ended early"))
            } else {
                continuation?.resume()
            }
            continuation = nil
        }
    }

    private static func sha256(_ file: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: file)
        defer { try? handle.close() }
        var hash = SHA256()
        while let chunk = try handle.read(upToCount: 4 << 20), !chunk.isEmpty { hash.update(data: chunk) }
        return hash.finalize().map { String(format: "%02x", $0) }.joined()
    }
}
