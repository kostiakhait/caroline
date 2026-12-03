// Paths, log, settings, small HTTP helpers. Ports of Services/Logger.cs, SettingsService.cs, Models/AppSettings.cs.
import AppKit
import Foundation

enum Paths {
    /// Contents/Resources of the bundle (runtime, backend-py, wwwroot ...); CAROLINE_APP_ROOT for a dev run.
    static let root: URL = ProcessInfo.processInfo.environment["CAROLINE_APP_ROOT"].map { URL(fileURLWithPath: $0) }
        ?? Bundle.main.resourceURL!
    /// What the app writes. Nothing is ever written inside the signed bundle.
    static let data: URL = {
        let url = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Caroline")
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }()
    static let wwwroot = root.appendingPathComponent("wwwroot")
    static let python = root.appendingPathComponent("runtime/python/bin/python3")
    static let supervisor = root.appendingPathComponent("backend-py/supervisor.py")
    static let ffmpeg = root.appendingPathComponent("runtime/ffmpeg/ffmpeg")
    static let models = data.appendingPathComponent("models")
    static let log = data.appendingPathComponent("caroline.log")
}

enum Ports {
    static let backend = Int(ProcessInfo.processInfo.environment["CAROLINE_PORT"] ?? "") ?? 48765
    static let supervisor = Int(ProcessInfo.processInfo.environment["CAROLINE_SUPERVISOR_PORT"] ?? "") ?? 48766
    static let page = 48767
    static let appControl = 8768
}

final class Log {
    private static let queue = DispatchQueue(label: "caroline.log")
    private static let formatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        return f
    }()

    static func write(_ line: String) {
        let now = Date()
        queue.async {
            let text = "[\(formatter.string(from: now))] \(line)\n"
            if let size = try? Paths.log.resourceValues(forKeys: [.fileSizeKey]).fileSize, size > 50_000_000 {
                let old = Paths.log.appendingPathExtension("1")
                try? FileManager.default.removeItem(at: old)
                try? FileManager.default.moveItem(at: Paths.log, to: old)
            }
            if !FileManager.default.fileExists(atPath: Paths.log.path) {
                FileManager.default.createFile(atPath: Paths.log.path, contents: nil)
            }
            guard let handle = try? FileHandle(forWritingTo: Paths.log) else { return }
            defer { try? handle.close() }
            _ = try? handle.seekToEnd()
            try? handle.write(contentsOf: Data(text.utf8))
        }
    }

    static func flush() { queue.sync {} }

    static func tail(lines: Int, bytes: Int) -> [String] {
        flush()
        guard let handle = try? FileHandle(forReadingFrom: Paths.log) else { return [] }
        defer { try? handle.close() }
        let end = (try? handle.seekToEnd()) ?? 0
        try? handle.seek(toOffset: end > UInt64(bytes) ? end - UInt64(bytes) : 0)
        let text = String(decoding: (try? handle.readToEnd()) ?? Data(), as: UTF8.self)
        return Array(text.split(separator: "\n").suffix(lines)).map(String.init)
    }
}

/// The same names as the Windows settings.json. Modifiers: 1 Option, 2 Control, 4 Shift, 8 Command.
struct AppSettings: Codable {
    var AutoStart = false
    var AlwaysOnTop = true
    var HotkeyModifiers: UInt32 = 2 | 1
    var HotkeyVirtualKey: UInt32 = 0x43
    var WindowLeft: Double?
    var WindowTop: Double?
    var WindowWidth: Double?
    var WindowHeight: Double?
    var OpenTabIds = ["1"]
    var TabNames: [String: String] = [:]
    var PendingTabCloses: [String: String] = [:]

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func read<T: Decodable>(_ key: CodingKeys, _ fallback: T) throws -> T { try c.decodeIfPresent(T.self, forKey: key) ?? fallback }
        AutoStart = try read(.AutoStart, false)
        AlwaysOnTop = try read(.AlwaysOnTop, true)
        HotkeyModifiers = try read(.HotkeyModifiers, 3)
        HotkeyVirtualKey = try read(.HotkeyVirtualKey, 0x43)
        WindowLeft = try c.decodeIfPresent(Double.self, forKey: .WindowLeft)
        WindowTop = try c.decodeIfPresent(Double.self, forKey: .WindowTop)
        WindowWidth = try c.decodeIfPresent(Double.self, forKey: .WindowWidth)
        WindowHeight = try c.decodeIfPresent(Double.self, forKey: .WindowHeight)
        OpenTabIds = try read(.OpenTabIds, ["1"])
        TabNames = try read(.TabNames, [:])
        PendingTabCloses = try read(.PendingTabCloses, [:])
    }
}

final class SettingsStore {
    private let path = Paths.data.appendingPathComponent("settings.json")
    private var loadFailed = false
    var value = AppSettings()

    init() {
        guard FileManager.default.fileExists(atPath: path.path) else { return }
        do {
            value = try JSONDecoder().decode(AppSettings.self, from: Data(contentsOf: path))
        } catch {
            loadFailed = true
            Log.write("settings: could not read \(path.path), using defaults and not overwriting it: \(error)")
        }
    }

    func save() {
        if loadFailed { return }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        guard let data = try? encoder.encode(value) else { return }
        if let previous = try? Data(contentsOf: path) { try? previous.write(to: path.appendingPathExtension("bak")) }
        do { try data.write(to: path, options: .atomic) } catch { Log.write("settings: save failed: \(error)") }
    }
}

enum Http {
    static func request(_ url: String, method: String = "GET", json: Any? = nil, timeout: TimeInterval = 10) async throws -> (Int, Data) {
        var request = URLRequest(url: URL(string: url)!, timeoutInterval: timeout)
        request.httpMethod = method
        if let json {
            request.httpBody = try JSONSerialization.data(withJSONObject: json)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        return ((response as? HTTPURLResponse)?.statusCode ?? 0, data)
    }

    static func object(_ url: String, method: String = "GET", json: Any? = nil, timeout: TimeInterval = 10) async -> [String: Any]? {
        guard let (status, data) = try? await request(url, method: method, json: json, timeout: timeout), (200..<300).contains(status) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    static func backend(_ path: String) -> String { "http://127.0.0.1:\(Ports.backend)\(path)" }
}

/// A value as a JavaScript literal.
func jsLiteral(_ value: Any) -> String {
    let data = (try? JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed])) ?? Data("null".utf8)
    return String(decoding: data, as: UTF8.self)
}

extension NSColor {
    convenience init(hex: UInt32) {
        self.init(srgbRed: CGFloat((hex >> 16) & 255) / 255, green: CGFloat((hex >> 8) & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: 1)
    }
}

@MainActor
func showAlert(_ title: String, _ detail: String) {
    let alert = NSAlert()
    alert.messageText = title
    alert.informativeText = detail
    NSApp.activate(ignoringOtherApps: true)
    alert.runModal()
}
