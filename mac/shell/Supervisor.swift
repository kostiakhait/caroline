// Starts backend-py/supervisor.py from the bundled runtime (Native/SupervisorClient.cs). The Python side watches its parent
// (app/parent_watch.py), so the backend goes away with this process however it ends.
import Foundation

final class Supervisor {
    private var process: Process?
    private var stopping = false

    func start() -> Bool {
        guard FileManager.default.isExecutableFile(atPath: Paths.python.path) else {
            Log.write("supervisor: bundled python not found at \(Paths.python.path) -- not falling back to a system python")
            return false
        }
        reapStaleListeners([Ports.supervisor, Ports.backend])
        let process = Process()
        process.executableURL = Paths.python
        process.arguments = [Paths.supervisor.path]
        process.currentDirectoryURL = Paths.supervisor.deletingLastPathComponent()
        var env = ProcessInfo.processInfo.environment
        env["CAROLINE_APP_ROOT"] = Paths.root.path
        env["CAROLINE_PORT"] = String(Ports.backend)
        env["CAROLINE_SUPERVISOR_PORT"] = String(Ports.supervisor)
        env["CAROLINE_MODELS_DIR"] = Paths.models.path
        env["PYTHONDONTWRITEBYTECODE"] = "1"   // the bundle is signed: nothing is written into it
        process.environment = env
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        var partial = Data()
        pipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil; return }
            partial.append(chunk)
            while let newline = partial.firstIndex(of: 10) {
                Log.write("[backend] " + String(decoding: partial[partial.startIndex..<newline], as: UTF8.self))
                partial.removeSubrange(partial.startIndex...newline)
            }
        }
        process.terminationHandler = { [weak self] finished in
            if self?.stopping == false { Log.write("supervisor: exited unexpectedly (status \(finished.terminationStatus))") }
        }
        do { try process.run() } catch {
            Log.write("supervisor: could not start: \(error)")
            return false
        }
        self.process = process
        Log.write("supervisor: started, pid=\(process.processIdentifier)")
        return true
    }

    /// A backend left by a copy that died keeps the port: processes of OUR runtime listening there are ended.
    private func reapStaleListeners(_ ports: [Int]) {
        for port in ports {
            for pid in run("/usr/sbin/lsof", ["-nP", "-tiTCP:\(port)", "-sTCP:LISTEN"]).split(separator: "\n").compactMap({ pid_t($0) }) {
                var buffer = [CChar](repeating: 0, count: 4096)
                guard proc_pidpath(pid, &buffer, UInt32(buffer.count)) > 0, String(cString: buffer).contains("/Contents/Resources/runtime/")
                        || String(cString: buffer).hasPrefix(Paths.root.path) else { continue }
                Log.write("supervisor: ending the stale listener pid=\(pid) on port \(port)")
                kill(pid, SIGKILL)
            }
        }
    }

    private func run(_ tool: String, _ arguments: [String]) -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        guard (try? process.run()) != nil else { return "" }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return String(decoding: data, as: UTF8.self)
    }

    func stop() {
        stopping = true
        guard let process, process.isRunning else { return }
        process.terminate()
        let deadline = Date().addingTimeInterval(5)
        while process.isRunning && Date() < deadline { usleep(50_000) }
        if process.isRunning { kill(process.processIdentifier, SIGKILL) }
    }
}
