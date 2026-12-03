// The page server (wwwroot on 127.0.0.1, like the Linux shell: a secure context for the microphone) and the app control
// port the installer and the tools talk to (Native/AppControlHost.cs).
import Foundation
import Network

final class HttpServer {
    typealias Handler = (_ method: String, _ path: String, _ headers: [String: String], _ reply: @escaping (Int, String, Data, [String: String]) -> Void) -> Void
    private var listener: NWListener?
    private let queue: DispatchQueue
    private let handler: Handler

    init(port: Int, name: String, handler: @escaping Handler) {
        queue = DispatchQueue(label: "caroline.http.\(name)", attributes: .concurrent)
        self.handler = handler
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: UInt16(port))!)
        parameters.allowLocalEndpointReuse = true
        do {
            let listener = try NWListener(using: parameters)
            listener.newConnectionHandler = { [weak self] connection in
                connection.start(queue: self?.queue ?? .global())
                self?.receive(connection, Data())
            }
            listener.stateUpdateHandler = { state in
                if case .failed(let error) = state { Log.write("\(name): listener failed on port \(port): \(error)") }
            }
            listener.start(queue: queue)
            self.listener = listener
        } catch {
            Log.write("\(name): could not listen on port \(port): \(error)")
        }
    }

    private func receive(_ connection: NWConnection, _ buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, done, error in
            guard let self else { return }
            var all = buffer
            if let data { all.append(data) }
            if let end = all.range(of: Data("\r\n\r\n".utf8)) {
                self.serve(connection, String(decoding: all[..<end.lowerBound], as: UTF8.self))
            } else if done || error != nil || all.count > 65536 {
                connection.cancel()
            } else {
                self.receive(connection, all)
            }
        }
    }

    private func serve(_ connection: NWConnection, _ head: String) {
        let lines = head.components(separatedBy: "\r\n")
        let parts = lines[0].split(separator: " ")
        guard parts.count >= 2 else { connection.cancel(); return }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            if let colon = line.firstIndex(of: ":") {
                headers[line[..<colon].lowercased()] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            }
        }
        let method = String(parts[0])
        let path = String(parts[1].split(separator: "?", maxSplits: 1).first ?? "/")
        handler(method, path, headers) { status, type, body, extra in
            var response = "HTTP/1.1 \(status) \(status < 300 ? "OK" : "Error")\r\nContent-Type: \(type)\r\nContent-Length: \(body.count)\r\nConnection: close\r\n"
            for (key, value) in extra { response += "\(key): \(value)\r\n" }
            response += "\r\n"
            var data = Data(response.utf8)
            if method != "HEAD" { data.append(body) }
            connection.send(content: data, completion: .contentProcessed { _ in connection.cancel() })
        }
    }

    /// A request is served only when it names this machine (a page elsewhere cannot reach us through DNS tricks).
    static func isLocalHost(_ headers: [String: String], port: Int) -> Bool {
        let host = headers["host"] ?? ""
        return host == "127.0.0.1:\(port)" || host == "localhost:\(port)"
    }
}

enum PageServer {
    private static let types = ["html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
        "json": "application/json", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "svg": "image/svg+xml", "gif": "image/gif",
        "webp": "image/webp", "woff2": "font/woff2", "woff": "font/woff", "ttf": "font/ttf", "mp3": "audio/mpeg", "mp4": "video/mp4",
        "mov": "video/quicktime", "webm": "video/webm", "wasm": "application/wasm"]

    static func start() -> HttpServer {
        HttpServer(port: Ports.page, name: "page") { method, path, headers, reply in
            let plain = "text/plain; charset=utf-8"
            guard method == "GET" || method == "HEAD", HttpServer.isLocalHost(headers, port: Ports.page) else {
                return reply(403, plain, Data("forbidden".utf8), [:])
            }
            let relative = (path.removingPercentEncoding ?? path).drop(while: { $0 == "/" })
            let base = Paths.wwwroot.standardizedFileURL
            let file = base.appendingPathComponent(String(relative)).standardizedFileURL
            guard file.path.hasPrefix(base.path + "/"), let body = try? Data(contentsOf: file) else {
                return reply(404, plain, Data("not found".utf8), [:])
            }
            reply(200, types[file.pathExtension.lowercased()] ?? "application/octet-stream", body, ["Cache-Control": "no-cache"])
        }
    }
}
