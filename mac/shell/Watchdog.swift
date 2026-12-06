// The watchdog (Native/Watchdog.cs) and the crash journal (Native/CrashJournal.cs). The same executable run with
// --watchdog holds the other end of a pipe: the app writes "beat" every 5 s while its UI answers and "bye" before a clean
// exit. A silent or vanished app is ended if need be and started again.
import Foundation

enum CrashJournal {
    static let journal = Paths.data.appendingPathComponent("crashes.jsonl")
    static let marker = Paths.data.appendingPathComponent("run-state.json")
    static let iso: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.timeZone = .current
        return f
    }()

    static func record(source: String, reason: String, pid: pid_t, startedAt: Date?, lastBeatAgo: Double?) {
        var entry: [String: Any] = ["Time": iso.string(from: Date()), "Source": source, "Reason": reason, "Pid": pid,
                                    "LogTail": Log.tail(lines: 25, bytes: 64_000)]
        if let startedAt {
            entry["StartedAt"] = iso.string(from: startedAt)
            entry["UptimeSec"] = Int(Date().timeIntervalSince(startedAt))
        }
        if let lastBeatAgo { entry["LastHeartbeatAgoSec"] = Int(lastBeatAgo) }
        guard let data = try? JSONSerialization.data(withJSONObject: entry) else { return }
        var lines = ((try? String(contentsOf: journal, encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
        lines.append(String(decoding: data, as: UTF8.self))
        try? (lines.suffix(200).joined(separator: "\n") + "\n").write(to: journal, atomically: true, encoding: .utf8)
    }

    private static func lastEntry() -> [String: Any]? {
        guard let line = (try? String(contentsOf: journal, encoding: .utf8))?.split(separator: "\n").last else { return nil }
        return (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any]
    }

    /// A marker left by the previous run means it did not end cleanly (the watchdog may have been gone too).
    static func started() {
        if let data = try? Data(contentsOf: marker), let old = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
           let pid = old["pid"] as? Int, let at = old["startedAt"] as? String, kill(pid_t(pid), 0) != 0,
           lastEntry()?["Pid"] as? Int != pid {
            record(source: "startup-marker", reason: "the previous run did not end cleanly", pid: pid_t(pid),
                   startedAt: iso.date(from: at), lastBeatAgo: nil)
        }
        let state: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier, "startedAt": iso.string(from: Date())]
        try? JSONSerialization.data(withJSONObject: state).write(to: marker, options: .atomic)
    }

    static func stopped() { try? FileManager.default.removeItem(at: marker) }

    /// What to tell the person after a restart.
    static func lastCrashNotice() -> String {
        var time = "?"
        if let at = (lastEntry()?["Time"] as? String).flatMap({ iso.date(from: $0) }) {
            let f = DateFormatter()
            f.dateFormat = "HH:mm"
            time = f.string(from: at)
        }
        return "Caroline stopped unexpectedly at \(time) and was restarted. Details: \(journal.path)"
    }
}

/// The app's side.
@MainActor
final class WatchdogLink {
    private var process: Process?
    private var pipe: FileHandle?
    private var timer: Timer?
    private let failures: Int
    private var ticks = 0

    init(failures: Int) { self.failures = failures }

    func start() {
        signal(SIGPIPE, SIG_IGN)
        ensure()
        // The timer runs on the main run loop: a hung UI sends nothing.
        let timer = Timer(timeInterval: 5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    private func tick() {
        ticks += 1
        if ticks % 6 == 0 || process?.isRunning != true { ensure() }
        send("beat")
    }

    private func ensure() {
        if process?.isRunning == true { return }
        let process = Process()
        process.executableURL = Bundle.main.executableURL
        process.arguments = ["--watchdog", String(ProcessInfo.processInfo.processIdentifier), String(failures)]
        let input = Pipe()
        // Our end must not be inherited by the backend or the renderer: the watchdog reads its end-of-file as our death.
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETFD, FD_CLOEXEC)
        process.standardInput = input
        do { try process.run() } catch { Log.write("watchdog: could not start: \(error)"); return }
        self.process = process
        pipe = input.fileHandleForWriting
    }

    private func send(_ line: String) { try? pipe?.write(contentsOf: Data((line + "\n").utf8)) }

    func cleanExit() {
        timer?.invalidate()
        send("bye")
        try? pipe?.close()
    }
}

/// The watchdog process itself.
func runWatchdog(pid: pid_t, failures: Int) -> Never {
    signal(SIGPIPE, SIG_IGN)
    let startedAt = Date()
    var buffer = Data()
    var lastBeat = Date()
    var cleanSince: Date?
    var graceUntil = Date.distantPast
    var suspected = false
    var closed = false
    var killedForSilence = false

    while true {
        let before = Date()
        if !closed {
            var descriptor = pollfd(fd: 0, events: Int16(POLLIN), revents: 0)
            if poll(&descriptor, 1, 5000) > 0 {
                var chunk = [UInt8](repeating: 0, count: 4096)
                let count = read(0, &chunk, chunk.count)
                if count <= 0 { closed = true } else { buffer.append(contentsOf: chunk[0..<count]) }
            }
        } else {
            sleep(1)
        }
        while let newline = buffer.firstIndex(of: 10) {
            let line = String(decoding: buffer[buffer.startIndex..<newline], as: UTF8.self)
            buffer = Data(buffer[buffer.index(after: newline)...])
            lastBeat = Date()
            suspected = false
            if line == "bye" { cleanSince = Date() }
        }
        // The wall clock jumped: the machine slept. The app gets a minute to answer again.
        if Date().timeIntervalSince(before) > 30 {
            graceUntil = Date().addingTimeInterval(60)
            lastBeat = Date()
        }
        let alive = kill(pid, 0) == 0
        if let cleanSince {
            if !alive { exit(0) }
            if Date().timeIntervalSince(cleanSince) > 60 {
                Log.write("watchdog: the app did not finish exiting in 60 s, ending it")
                kill(pid, SIGKILL)
                Log.flush()
                exit(0)
            }
            if closed { sleep(1) }
            continue
        }
        if !alive || closed { break }
        if Date() > graceUntil && Date().timeIntervalSince(lastBeat) > 90 {
            if !suspected {
                suspected = true
                sleep(15)
                continue
            }
            Log.write("watchdog: no heartbeat for \(Int(Date().timeIntervalSince(lastBeat))) s, ending the app")
            killedForSilence = true
            kill(pid, SIGKILL)
            break
        }
    }

    let fast = Date().timeIntervalSince(startedAt) < 10 ? failures + 1 : 0
    CrashJournal.record(source: "watchdog", reason: killedForSilence ? "no heartbeat" : "the process ended without a clean exit",
                        pid: pid, startedAt: startedAt, lastBeatAgo: Date().timeIntervalSince(lastBeat))
    if fast >= 3 {
        Log.write("watchdog: three quick failures, giving up")
        runTool("/usr/bin/osascript", ["-e", "display alert \"Caroline keeps stopping right after it starts.\" message \"Details: \(CrashJournal.journal.path)\""])
        Log.flush()
        exit(1)
    }
    sleep(3)
    while kill(pid, 0) == 0 { usleep(200_000) }
    Log.write("watchdog: starting Caroline again")
    runTool("/usr/bin/open", ["-n", Bundle.main.bundlePath, "--args", "--restarted", String(fast)])
    Log.flush()
    exit(0)
}
